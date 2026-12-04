"""RADIUS side of a service: radcheck/radreply sync, CoA/Disconnect, session hygiene, self-test, NAS helper.

radclient is called with argv lists and timeouts; shared secrets go through a 0600 temp file (-S), never argv or logs.
"""

import logging
import os
import subprocess
import tempfile
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Coalesce
from django.template.loader import render_to_string
from django.utils import timezone

from radius.models import Nas, RadAcct, RadCheck, RadReply

log = logging.getLogger(__name__)

COA_PORT = 3799
INTERIM_SECONDS = 300
STALE_AFTER = timedelta(minutes=15)
SELFTEST_USER = "icpanel-selftest"


def sync_service(service):
    """Rewrite radcheck/radreply for one service. Joins the caller's transaction when there is one."""
    user = service.pppoe_username
    checks = [("Cleartext-Password", ":=", service.pppoe_password), ("Simultaneous-Use", ":=", "1")]
    if service.mac_binding:
        checks.append(("Calling-Station-Id", "==", service.mac_binding))
    if service.status != service.STATUS_ACTIVE:
        checks.append(("Auth-Type", ":=", "Reject"))
    replies = [("Mikrotik-Rate-Limit", "=", service.package.rate_limit)]
    if service.static_ip:
        replies.append(("Framed-IP-Address", "=", str(service.static_ip)))
    replies.append(("Acct-Interim-Interval", "=", str(INTERIM_SECONDS)))
    with transaction.atomic():
        RadCheck.objects.filter(username=user).delete()
        RadReply.objects.filter(username=user).delete()
        RadCheck.objects.bulk_create(RadCheck(username=user, attribute=a, op=o, value=v) for a, o, v in checks)
        RadReply.objects.bulk_create(RadReply(username=user, attribute=a, op=o, value=v) for a, o, v in replies)


def _quote(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def _run_radclient(target, packet, secret, attributes):
    """radclient with the shared secret in a 0600 temp file (-S), so it never shows in `ps` output."""
    body = "".join(f"{name} = {_quote(value)}\n" for name, value in attributes)
    with tempfile.NamedTemporaryFile("w", prefix="icpanel-rad-", delete_on_close=False) as secret_file:
        secret_file.write(secret)
        secret_file.close()
        argv = ["radclient", "-x", "-r", "1", "-t", "3", "-S", secret_file.name, target, packet]
        return subprocess.run(argv, input=body, capture_output=True, text=True, timeout=15, check=False)


def _radclient(nas, packet, attributes):
    """Send one CoA/Disconnect packet. True only when the router answers with an ACK."""
    if nas is None:  # online session on a NAS we do not know, and no fallback: nothing to send to
        return False
    try:
        result = _run_radclient(f"{nas.ip}:{COA_PORT}", packet, nas.radius_secret, attributes)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("radclient %s to %s failed: %s", packet, nas.ip, type(exc).__name__)
        return False
    acked = result.returncode == 0 and "-ACK" in result.stdout
    log.info("radclient %s to %s rc=%s acked=%s", packet, nas.ip, result.returncode, acked)
    if not acked:
        log.warning("radclient %s to %s output: %s %s", packet, nas.ip, result.stdout[-500:], result.stderr[-500:])
    return acked


def _targets(service):
    """(nas, attributes) per open session. With no open row we cannot know the NAS, so we send a User-Name
    disconnect to the service's fallback NAS if set, else to every active NAS (customers are NAS-agnostic)."""
    rows = list(RadAcct.objects.filter(username=service.pppoe_username, acctstoptime__isnull=True))
    if not rows:
        fallbacks = [service.nas] if service.nas else list(Nas.objects.filter(is_active=True))
        return [(nas, [("User-Name", service.pppoe_username)]) for nas in fallbacks]
    return [(_nas_for(row, service.nas), _session_attrs(row)) for row in rows]


def _nas_for(row, fallback=None):
    return Nas.objects.filter(ip=row.nasipaddress).first() or fallback


def _session_attrs(row):
    attrs = [("User-Name", row.username)]
    if row.acctsessionid:
        attrs.append(("Acct-Session-Id", row.acctsessionid))
    return attrs


PROBE_USER = "icpanel-secret-check"  # never a real PPPoE user, so the probe disconnects nobody


def secret_matches(nas):
    """Probe the NAS's RADIUS secret with a Disconnect-Request for a session that does not exist.

    True: the NAS answered (NAK, or ACK), so it accepted our secret. False: no answer (wrong secret, /radius incoming
    off, or UDP 3799 blocked; RouterOS drops packets with a bad authenticator). None: radclient could not run.
    """
    attrs = [("User-Name", PROBE_USER), ("Acct-Session-Id", "icpanel-secret-check")]
    try:
        result = _run_radclient(f"{nas.ip}:{COA_PORT}", "disconnect", nas.radius_secret, attrs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("secret probe to %s failed: %s", nas.ip, type(exc).__name__)
        return None
    return "Received Disconnect-" in result.stdout


def disconnect_session(row, fallback_nas=None):
    """Disconnect one radacct session (Online Users)."""
    nas = _nas_for(row, fallback_nas)
    return bool(nas) and _radclient(nas, "disconnect", _session_attrs(row))


def disconnect(service):
    """Disconnect-Request for the user's open sessions. True if every request was acknowledged."""
    results = [_radclient(nas, "disconnect", attrs) for nas, attrs in _targets(service)]
    return all(results)


def change_rate(service):
    """CoA with the package rate for each open session; Disconnect when CoA fails. No session -> True."""
    rows = RadAcct.objects.filter(username=service.pppoe_username, acctstoptime__isnull=True)
    ok = True
    for row in rows:
        nas = _nas_for(row, service.nas)
        attrs = _session_attrs(row) + [("Mikrotik-Rate-Limit", service.package.rate_limit)]
        if not _radclient(nas, "coa", attrs):
            ok = _radclient(nas, "disconnect", _session_attrs(row)) and ok
    return ok


def close_sessions_for_reboot(nas, boot_time):
    """Close open rows of a rebooted router that started before the reboot (stop = boot time)."""
    return RadAcct.objects.filter(
        nasipaddress=nas.ip, acctstoptime__isnull=True, acctstarttime__lt=boot_time
    ).update(acctstoptime=boot_time, acctterminatecause="NAS-Reboot")


def close_stale_sessions(now=None):
    """Close open rows with no interim update for 15 minutes; stop = last update (never now)."""
    cutoff = (now or timezone.now()) - STALE_AFTER
    stale = Q(acctupdatetime__lt=cutoff) | Q(acctupdatetime__isnull=True, acctstarttime__lt=cutoff)
    return RadAcct.objects.filter(stale, acctstoptime__isnull=True).update(
        acctstoptime=Coalesce(F("acctupdatetime"), F("acctstarttime")), acctterminatecause="Stale-Session"
    )


def _selftest_password():
    password = os.environ.get("ICPANEL_SELFTEST_PASSWORD", "")
    if not password:
        raise ImproperlyConfigured("ICPANEL_SELFTEST_PASSWORD is not set")
    return password


def ensure_selftest_user():
    """RADIUS self-test user that can only log in from the server itself."""
    checks = [("Cleartext-Password", ":=", _selftest_password()), ("NAS-IP-Address", "==", "127.0.0.1")]
    with transaction.atomic():
        RadCheck.objects.filter(username=SELFTEST_USER).delete()
        RadCheck.objects.bulk_create(RadCheck(username=SELFTEST_USER, attribute=a, op=o, value=v) for a, o, v in checks)


def selftest():
    """Test login against the local FreeRADIUS. True on Access-Accept.

    radclient instead of radtest: radtest puts the password and secret on argv and sends the host's
    NAS-IP-Address (127.0.1.1 on Ubuntu), which the self-test user's `NAS-IP-Address == 127.0.0.1` check rejects.
    """
    secret = os.environ.get("ICPANEL_LOCAL_RADIUS_SECRET", "testing123")
    attrs = [("User-Name", SELFTEST_USER), ("User-Password", _selftest_password()), ("NAS-IP-Address", "127.0.0.1")]
    try:
        result = _run_radclient("127.0.0.1:1812", "auth", secret, attrs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("radius self-test failed: %s", type(exc).__name__)
        return False
    if result.returncode == 0 and "Access-Accept" in result.stdout:
        return True
    log.warning("radius self-test failed rc=%s: %s %s", result.returncode, result.stdout[-300:], result.stderr[-300:])
    return False


def render_mikrotik_script(nas):
    from core.models import SiteSettings

    return render_to_string(
        f"radius/mikrotik/v{nas.routeros_version}.rsc",
        {"nas": nas, "server_ip": settings.ICPANEL_SERVER_IP, "api_password": nas.api_password,
         "timezone": SiteSettings.load().timezone},
    )

