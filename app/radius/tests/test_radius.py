import logging
from datetime import timedelta
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog
from customers.models import Service
from customers.tests.fixtures import SECRET, completed
from radius.models import Nas, RadAcct, RadCheck, RadReply
from radius.services import (
    change_rate,
    close_sessions_for_reboot,
    disconnect,
    ensure_selftest_user,
    render_mikrotik_script,
    selftest,
    sync_service,
)

_ids = iter(range(1, 10_000))


def session(username, nas_ip="10.0.0.1", start=None, update=None, stop=None, sid="81a00001"):
    return RadAcct.objects.create(
        acctsessionid=sid, acctuniqueid=f"u{next(_ids)}", username=username, nasipaddress=nas_ip,
        acctstarttime=start or timezone.now(), acctupdatetime=update, acctstoptime=stop,
        framedipaddress="100.64.0.10", callingstationid="AA:BB:CC:DD:EE:FF",
    )


def rows(model, username):
    return {(r.attribute, r.op, r.value) for r in model.objects.filter(username=username)}


# ---- radcheck / radreply ----


@pytest.mark.django_db
def test_sync_active_plain(make_customer):
    service = make_customer().service
    service.status = Service.STATUS_ACTIVE
    sync_service(service)
    sync_service(service)  # idempotent: rows are rewritten, not duplicated
    assert rows(RadCheck, service.pppoe_username) == {
        ("Cleartext-Password", ":=", "Abc23456"), ("Simultaneous-Use", ":=", "1")}
    assert rows(RadReply, service.pppoe_username) == {
        ("Mikrotik-Rate-Limit", "=", "5M/10M"), ("Acct-Interim-Interval", "=", "300")}


@pytest.mark.django_db
def test_sync_suspended_with_mac_and_static_ip(make_customer):
    service = make_customer(mac_binding="AA:BB:CC:DD:EE:FF", static_ip="100.64.1.5").service
    service.status = Service.STATUS_SUSPENDED
    sync_service(service)
    assert rows(RadCheck, service.pppoe_username) == {
        ("Cleartext-Password", ":=", "Abc23456"), ("Simultaneous-Use", ":=", "1"),
        ("Calling-Station-Id", "==", "AA:BB:CC:DD:EE:FF"), ("Auth-Type", ":=", "Reject")}
    assert ("Framed-IP-Address", "=", "100.64.1.5") in rows(RadReply, service.pppoe_username)


# ---- CoA / Disconnect ----


@pytest.mark.django_db
def test_disconnect_uses_session_nas_and_hides_secret(make_customer, run, caplog):
    service = make_customer().service
    other = Nas.objects.create(name="edge2", ip="10.0.0.2", radius_secret="edge2Secret")
    session(service.pppoe_username, nas_ip="10.0.0.2", sid="81a0beef")
    secrets_seen = []

    def fake_run(argv, **kwargs):
        secrets_seen.append(Path(argv[7]).read_text())  # the -S file exists only while radclient runs
        return completed("Expected Disconnect-ACK got Disconnect-NAK", returncode=1)

    run.side_effect = fake_run
    with caplog.at_level(logging.DEBUG, logger="radius.services"):
        assert disconnect(service) is False
    argv = run.call_args.args[0]
    assert argv[:7] == ["radclient", "-x", "-r", "1", "-t", "3", "-S"]
    assert argv[8:] == ["10.0.0.2:3799", "disconnect"]
    assert secrets_seen == [other.radius_secret] and other.radius_secret not in argv
    assert not Path(argv[7]).exists()
    assert run.call_args.kwargs["input"] == f'User-Name = "{service.pppoe_username}"\nAcct-Session-Id = "81a0beef"\n'
    assert run.call_args.kwargs["timeout"] and "shell" not in run.call_args.kwargs
    assert caplog.records and "edge2Secret" not in caplog.text


@pytest.mark.django_db
def test_disconnect_without_session_sends_user_name_to_service_nas(make_customer, run):
    service = make_customer().service
    session(service.pppoe_username, stop=timezone.now())  # closed rows are ignored
    assert disconnect(service) is True
    assert run.call_args.args[0][8:] == ["10.0.0.1:3799", "disconnect"] and SECRET not in run.call_args.args[0]
    assert run.call_args.kwargs["input"] == f'User-Name = "{service.pppoe_username}"\n'


@pytest.mark.django_db
def test_disconnect_broadcasts_when_no_fallback_nas(make_customer, run, nas):
    service = make_customer().service
    service.nas = None  # NAS-agnostic customer: no open session and no fallback
    service.save(update_fields=["nas"])
    assert disconnect(service) is True  # User-Name disconnect sent to every active NAS
    assert run.call_args.args[0][8:] == [f"{nas.ip}:3799", "disconnect"]


@pytest.mark.django_db
def test_change_rate_falls_back_to_disconnect(make_customer, run):
    service = make_customer().service
    session(service.pppoe_username)
    run.side_effect = [completed("CoA-NAK", returncode=1), completed("Received Disconnect-ACK")]
    assert change_rate(service) is True
    coa, dis = run.call_args_list
    assert coa.args[0][9] == "coa" and 'Mikrotik-Rate-Limit = "5M/10M"' in coa.kwargs["input"]
    assert dis.args[0][9] == "disconnect"


@pytest.mark.django_db
def test_radclient_missing_is_not_a_crash(make_customer, run):
    run.side_effect = FileNotFoundError
    assert disconnect(make_customer().service) is False


# ---- Session hygiene ----


@pytest.mark.django_db
def test_stale_sessions_close_at_last_update(nas):
    now = timezone.now()
    stale = session("a", start=now - timedelta(hours=2), update=now - timedelta(minutes=20))
    never_updated = session("b", start=now - timedelta(minutes=30))
    fresh = session("c", start=now - timedelta(hours=1), update=now - timedelta(minutes=5))
    out = StringIO()
    call_command("radius_hygiene", stdout=out)
    assert "Closed 2" in out.getvalue()
    stale.refresh_from_db(), never_updated.refresh_from_db(), fresh.refresh_from_db()
    assert stale.acctstoptime == stale.acctupdatetime and stale.acctterminatecause == "Stale-Session"
    assert never_updated.acctstoptime == never_updated.acctstarttime
    assert fresh.acctstoptime is None


@pytest.mark.django_db
def test_reboot_closes_only_sessions_started_before_boot(nas):
    boot = timezone.now() - timedelta(minutes=10)
    old = session("a", start=boot - timedelta(hours=3))
    new = session("b", start=boot + timedelta(minutes=2))
    other_router = session("c", nas_ip="10.0.0.9", start=boot - timedelta(hours=1))
    assert close_sessions_for_reboot(nas, boot) == 1
    old.refresh_from_db(), new.refresh_from_db(), other_router.refresh_from_db()
    assert old.acctstoptime == boot and old.acctterminatecause == "NAS-Reboot"
    assert new.acctstoptime is None and other_router.acctstoptime is None


# ---- Self-test ----


@pytest.mark.django_db
def test_selftest(monkeypatch, run):
    monkeypatch.setenv("ICPANEL_SELFTEST_PASSWORD", "selfPass9")
    monkeypatch.delenv("ICPANEL_LOCAL_RADIUS_SECRET", raising=False)
    ensure_selftest_user()
    ensure_selftest_user()
    assert rows(RadCheck, "icpanel-selftest") == {
        ("Cleartext-Password", ":=", "selfPass9"), ("NAS-IP-Address", "==", "127.0.0.1")}
    run.return_value = completed("Received Access-Accept Id 7")
    assert selftest() is True
    argv = run.call_args.args[0]
    assert argv[0] == "radclient" and argv[8:] == ["127.0.0.1:1812", "auth"]
    assert "selfPass9" not in argv and "testing123" not in argv
    assert run.call_args.kwargs["input"] == (
        'User-Name = "icpanel-selftest"\nUser-Password = "selfPass9"\nNAS-IP-Address = "127.0.0.1"\n')
    run.return_value = completed("Received Access-Reject", returncode=1)
    assert selftest() is False


# ---- MikroTik script ----


@pytest.mark.django_db
def test_script_v6_vs_v7(nas):
    v7 = render_mikrotik_script(nas)
    assert "servers=192.168.88.10" in v7 and "primary-ntp" not in v7
    assert f'secret="{SECRET}" src-address=10.0.0.1' in v7 and 'password="apiPass123"' in v7
    assert "action add name=icpanel-alog target=remote remote=192.168.88.10 remote-port=514 src-address=10.0.0.1" in v7
    assert "do={/system logging add topics=firewall action=icpanel-alog}" in v7
    # Only Alog: nothing goes to 5140 or 2055 any more, and an older import's entries are removed.
    assert "remote-port=5140" not in v7 and "traffic-flow target add" not in v7 and "topics=system" not in v7
    assert "/system logging remove [find where action=icpanel]" in v7
    assert "/system logging action remove [find where name=icpanel]" in v7
    assert "/ip traffic-flow target remove [find where dst-address=192.168.88.10 and port=2055]" in v7
    assert "icnat" in v7  # the two forward-chain PPP log rules (Annex-A)

    v6 = Nas.objects.create(name="old1", ip="10.0.0.6", routeros_version=6, radius_secret="x")
    text = render_mikrotik_script(v6)
    assert "primary-ntp=192.168.88.10" in text and "servers=" not in text
    assert "/ip firewall nat" not in text  # NAT rules are never touched
    for proto in ("tcp", "udp"):
        assert (f"/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat "
                f"in-interface=all-ppp protocol={proto} log-prefix=icnat") in text


@pytest.mark.django_db
def test_script_is_idempotent_and_safe_on_empty_filter_list(nas):
    text = render_mikrotik_script(nas)
    commands = [line for line in text.splitlines() if line.startswith("/")]
    # every "add" is guarded by a find, so a second /import adds nothing
    assert not [c for c in commands if " add " in c], commands
    assert text.count("{") == text.count("}")
    assert "place-before=0" not in text
    assert ':if ([:len [/radius find comment=icpanel]] = 0) do={/radius add ' in text
    assert "else={/radius set [/radius find comment=icpanel] " in text
    assert ":if ([:len [/user group find name=icpanel-ro]] = 0) do={/user group add name=icpanel-ro" in text
    assert f":if ([:len [/user find name={nas.api_user}]] = 0) do={{/user add " in text
    assert "[:len [/system logging action find name=icpanel-alog]] = 0" in text
    for proto in ("tcp", "udp"):
        guard = f'find where comment="icpanel: Annex-A log" and protocol={proto}]] = 0'
        assert guard in text
        rule = next(line for line in text.splitlines() if guard in line)
        # non-empty list: before the first static rule; empty list: plain add (place-before would fail)
        assert ":if ([:len [/ip firewall filter find where dynamic=no]] > 0) do={" in rule
        assert "place-before=[:pick [/ip firewall filter find where dynamic=no] 0]} else={" in rule
        assert rule.endswith('log-prefix=icnat comment="icpanel: Annex-A log"}}')


@pytest.mark.django_db
def test_render_command(nas):
    out = StringIO()
    call_command("render_mikrotik_script", "core1", stdout=out)
    assert out.getvalue().startswith("# icpanel MikroTik script for router core1")
    assert AuditLog.objects.filter(action="nas.script_render").exists()


# ---- Screens ----


@pytest.mark.django_db
def test_online_users_and_disconnect(login, make_customer, run, caplog):
    customer = make_customer()
    row = session(customer.service.pppoe_username, sid="sess-9")
    session("icpanel-selftest", nas_ip="127.0.0.1")
    client = login("Operator")
    page = client.get(reverse("radius:online"))
    assert page.status_code == 200 and b"FSD-0001" in page.content and b'X-Icpanel-Poll' in page.content
    assert b"icpanel-selftest" not in page.content
    partial = client.get(reverse("radius:online"), HTTP_HX_REQUEST="true")
    assert b"<html" not in partial.content and b"FSD-0001" in partial.content

    with caplog.at_level(logging.DEBUG, logger="radius.services"):
        response = client.post(reverse("radius:online_disconnect", args=[row.pk]))
    assert response.status_code == 302
    assert run.call_args.args[0][8:] == ["10.0.0.1:3799", "disconnect"]
    assert 'Acct-Session-Id = "sess-9"' in run.call_args.kwargs["input"]
    assert SECRET not in caplog.text
    assert AuditLog.objects.filter(action="session.disconnect").exists()
    assert login("Compliance").get(reverse("radius:online")).status_code == 403


@pytest.mark.django_db
def test_router_screens(login, run, make_customer, nas):
    assert login("Operator").get(reverse("radius:routers")).status_code == 403
    client = login("Admin")
    data = {"name": "edge3", "ip": "10.0.0.3", "routeros_version": "6", "api_user": "icpanel",
            "api_port": "8728", "monitored_interfaces": "ether1, sfp1", "location": "POP-2", "is_active": "on"}
    run.return_value = completed("", returncode=1)  # helper fails: warning, no crash
    response = client.post(reverse("radius:router_create"), data, follow=True)
    edge = Nas.objects.get(name="edge3")
    assert len(edge.radius_secret) == 24 and len(edge.api_password) == 24
    assert run.call_args.args[0] == ["sudo", "-n", "/usr/local/sbin/icpanel-nas-sync"]
    assert run.call_args.kwargs["timeout"] == 60
    assert any("icpanel-nas-sync failed" in str(m) for m in response.context["messages"])
    assert AuditLog.objects.get(action="nas.create").after.get("radius_secret") is None

    bad = client.post(reverse("radius:router_create"), {**data, "name": "bad name;", "ip": "10.0.0.4"})
    assert bad.status_code == 200 and "name" in bad.context["form"].errors

    script = client.get(reverse("radius:router_script", args=[edge.pk]))
    assert script["Content-Disposition"] == 'attachment; filename="icpanel-edge3.rsc"'
    assert b"primary-ntp=" in script.content
    assert b"time-zone-name=Asia/Karachi" in script.content  # C2: timezone pushed via the NAS script
    assert AuditLog.objects.filter(action="nas.script_download").exists()

    c = make_customer()  # its service's fallback NAS is `nas`
    client.post(reverse("radius:router_delete", args=[nas.pk]))
    assert not Nas.objects.filter(pk=nas.pk).exists()  # SET_NULL: deletable even with services
    c.service.refresh_from_db()
    assert c.service.nas_id is None  # customer kept, only the fallback NAS cleared
    client.post(reverse("radius:router_delete", args=[edge.pk]))
    assert not Nas.objects.filter(pk=edge.pk).exists()
    assert AuditLog.objects.filter(action="nas.delete").count() == 2


@pytest.mark.django_db
def test_nas_page_in_settings_and_old_url(login, nas, settings):
    settings.ROOT_URLCONF = "icpanel.urls"  # the real Settings page, not the stub
    client = login("Admin")
    html = client.get(reverse("core:settings") + "?tab=nas").content.decode()
    assert "core1" in html and 'name="next" value="settings"' in html
    assert client.get("/radius/routers/")["Location"] == reverse("radius:routers")
    assert login("Operator").get(reverse("core:settings") + "?tab=nas").status_code == 403


@pytest.mark.django_db
def test_nas_connection_test(login, run, nas, monkeypatch, settings):
    settings.ROOT_URLCONF = "icpanel.urls"
    from unittest import mock

    from nms import collector

    api = mock.Mock()
    api.path.side_effect = lambda *p: iter([{"name": "R1"}] if p == ("system", "identity") else [{"version": "7.16"}])
    monkeypatch.setattr(collector, "connect_api", lambda n: api)
    run.return_value = completed("Received Disconnect-NAK Id 7")  # ping and radclient both "succeed"
    client = login("Admin")
    response = client.post(reverse("radius:nas_test", args=[nas.pk]), {"next": "settings"}, follow=True)
    assert response.redirect_chain[0][0] == reverse("core:settings") + "?tab=nas"
    text = [str(m) for m in response.context["messages"]]
    assert "core1 API: logged in as icpanel: R1, RouterOS 7.16" in text
    assert any("RADIUS secret: matches" in m for m in text)
    probe = run.call_args  # last call is the secret probe; the secret goes through a file, never argv
    assert probe.args[0][-2:] == ["10.0.0.1:3799", "disconnect"] and SECRET not in " ".join(probe.args[0])
    assert 'User-Name = "icpanel-secret-check"' in probe.kwargs["input"]
    assert AuditLog.objects.get(action="nas.test").after == {"ping": True, "api": True, "radius": True}

    run.return_value = completed("(0) No reply from server for ID 7", returncode=1)
    monkeypatch.setattr(collector, "connect_api", mock.Mock(side_effect=OSError("timed out")))
    text = [str(m) for m in client.post(reverse("radius:nas_test", args=[nas.pk]), follow=True).context["messages"]]
    assert "core1 API: OSError: timed out" in text and any("RADIUS secret: no answer" in m for m in text)
    assert login("Operator").post(reverse("radius:nas_test", args=[nas.pk])).status_code == 403


@pytest.mark.django_db
def test_nas_secret_change(login, run, nas):
    client = login("Admin")
    assert b"Generate new secret" in client.get(reverse("radius:nas_secret", args=[nas.pk])).content
    response = client.post(reverse("radius:nas_secret", args=[nas.pk]))
    nas.refresh_from_db()
    assert nas.radius_secret != SECRET and len(nas.radius_secret) == 24
    assert response.context["command"] == f'/radius set [find comment=icpanel] secret="{nas.radius_secret}"'
    assert nas.radius_secret in response.content.decode()
    assert response["Cache-Control"] == "no-store"
    assert run.call_args.args[0] == ["sudo", "-n", "/usr/local/sbin/icpanel-nas-sync"]
    log = AuditLog.objects.get(action="nas.secret_change")
    assert nas.radius_secret not in str(log.before) + str(log.after)
    assert login("Operator").post(reverse("radius:nas_secret", args=[nas.pk])).status_code == 403
