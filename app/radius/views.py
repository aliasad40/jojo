import re
import secrets
import string
from datetime import timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count
from django.db.models.functions import Lower, Trim
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST

from core.audit import audit
from core.roles import ADMIN, OPERATOR, role_required
from core.utils import run_nas_sync
from customers.models import Service
from nms import collector
from radius.forms import NasForm
from radius.models import Nas, RadAcct, RadCheck, RadPostAuth
from radius.services import SELFTEST_USER, disconnect_session, render_mikrotik_script, secret_matches


def _random(length=24):
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(length))


def _nas_state(nas):
    return {"name": nas.name, "ip": nas.ip, "routeros_version": nas.routeros_version,
            "api_user": nas.api_user, "api_port": nas.api_port,
            "api_tls": nas.api_tls, "is_active": nas.is_active}


def _nas_sync(request):
    ok, msg = run_nas_sync()
    if not ok:
        messages.warning(request, f"Saved, but FreeRADIUS/firewall were not refreshed. {msg}")


# ---- Online Users ----


@role_required(OPERATOR)
def online(request):
    rows = list(
        RadAcct.objects.filter(acctstoptime__isnull=True).exclude(username=SELFTEST_USER).order_by("username")
    )
    services = {
        s.pppoe_username: s
        for s in Service.objects.filter(pppoe_username__in=[r.username for r in rows]).select_related("customer")
    }
    routers = dict(Nas.objects.values_list("ip", "name"))
    now = timezone.now()
    for row in rows:
        row.service = services.get(row.username)
        row.router = routers.get(row.nasipaddress, row.nasipaddress)
        row.uptime = now - row.acctstarttime if row.acctstarttime else None
        row.total_bytes = (row.acctinputoctets or 0) + (row.acctoutputoctets or 0)
    template = "radius/_online_rows.html" if request.headers.get("HX-Request") else "radius/online.html"
    return render(request, template, {"rows": rows})


@require_POST
@role_required(OPERATOR)
def online_disconnect(request, pk):
    row = get_object_or_404(RadAcct, pk=pk, acctstoptime__isnull=True)
    service = Service.objects.filter(pppoe_username=row.username).select_related("nas").first()
    ok = disconnect_session(row, service.nas if service else None)
    audit(request, "session.disconnect", object_type="radius.RadAcct", object_id=row.pk,
          after={"username": row.username, "nas": row.nasipaddress, "acked": ok})
    if ok:
        messages.success(request, f"Disconnected {row.username}.")
    else:
        messages.warning(request, f"Disconnect sent for {row.username}, but the router did not confirm it.")
    return redirect("radius:online")


# ---- Login attempts ----

ATTEMPT_DAYS = {"1": "Last 24 hours", "7": "Last 7 days", "30": "Last 30 days", "90": "Last 90 days"}
_SQL_ESCAPE = re.compile(rb"=([0-9A-F]{2})")


def _unescape(value):
    """rlm_sql stores unsafe characters as =XX (one per UTF-8 byte); turn them back for display."""
    raw = _SQL_ESCAPE.sub(lambda m: bytes([int(m.group(1), 16)]), value.encode())
    return raw.decode("utf-8", "replace")


def _norm(username):
    return _unescape(username).strip().lower()


def _unknown_reason(row, service, similar):
    """Why a username with no radcheck rows was rejected; similar = {normalised name: pppoe_username}."""
    if service:
        return "Customer exists but is not synced to RADIUS"
    if match := similar.get(_norm(row.username)):
        return f"Username typed differently (did you mean {match})"
    return "Unknown username (not a customer on this panel)"


def _attempt_reason(row, service, known, similar=None):
    if row.reply == "Access-Accept":
        return ""
    reason = row.reason.lower()
    if not known:
        return _unknown_reason(row, service, similar or {})
    if row.auth_type == "Reject":
        return "Account not active (suspended, expired or closed)"
    # Simultaneous-Use reject: FreeRADIUS denied_msg "You are already logged in - access denied" (Reply-Message).
    if "already logged in" in reason or "multiple logins" in reason or "simultaneous" in reason:
        return "Already connected (one session allowed)"
    if service and service.mac_binding:
        if not row.mac:
            return "MAC binding set but router sent no Calling-Station-Id"
        if row.mac.upper() != service.mac_binding.upper():
            return "MAC does not match the binding"
    if re.search(r"incorrect|does not match|comparison failed|wrong", reason):
        return "Wrong password"
    return row.reason or "Rejected"


@role_required(OPERATOR)
def login_attempts(request):
    g = request.GET
    days = g.get("days") if g.get("days") in ATTEMPT_DAYS else "1"
    rows = RadPostAuth.objects.exclude(username=SELFTEST_USER).filter(
        authdate__gte=timezone.now() - timedelta(days=int(days))).order_by("-authdate", "-id")
    if user := g.get("user", "").strip():
        rows = rows.filter(username__icontains=user)
    if g.get("result") in ("accept", "reject"):
        rows = rows.filter(reply="Access-Accept" if g["result"] == "accept" else "Access-Reject")
    page = Paginator(rows, 100).get_page(g.get("page"))
    names = {r.username for r in page}
    services = {s.pppoe_username: s for s in
                Service.objects.filter(pppoe_username__in=names).select_related("customer")}
    known = set(RadCheck.objects.filter(username__in=names).values_list("username", flat=True))
    # One query for every unknown name on the page: a customer whose username differs only in case/spaces.
    unknown = {_norm(n) for n in names - known - services.keys()}
    similar = dict(Service.objects.annotate(norm=Lower(Trim("pppoe_username"))).filter(norm__in=unknown)
                   .values_list("norm", "pppoe_username")) if unknown else {}
    routers = dict(Nas.objects.values_list("ip", "name"))
    for row in page:
        row.reason, row.mac = _unescape(row.reason), _unescape(row.mac)
        row.password = _unescape(row.passwd)
        row.service = services.get(row.username)
        row.why = _attempt_reason(row, row.service, row.username in known, similar)
        row.router = routers.get(row.nas_ip, row.nas_ip)
    query = g.copy()
    query.pop("page", None)
    return render(request, "radius/attempts.html", {"page": page, "f": g, "days": days,
                                                    "day_choices": ATTEMPT_DAYS, "query": query.urlencode()})


# ---- NAS (Admin; also shown in Settings > NAS) ----


def nas_rows():
    """Every NAS with .services (count of services whose fallback is this NAS); for radius/_nas_table.html."""
    counts = dict(Service.objects.values_list("nas_id").annotate(n=Count("nas_id")))
    routers = list(Nas.objects.all())
    for nas in routers:
        nas.services = counts.get(nas.pk, 0)
    return routers


@role_required(ADMIN)
def router_list(request):
    return render(request, "radius/routers.html", {"routers": nas_rows()})


@role_required(ADMIN)
def router_edit(request, pk=None):
    nas = get_object_or_404(Nas, pk=pk) if pk else Nas()
    before = _nas_state(nas) if pk else None
    form = NasForm(request.POST or None, instance=nas)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            nas = form.save(commit=False)
            if not pk:
                nas.radius_secret = _random()
                nas.api_password = _random()
            nas.save()
            audit(request, "nas.update" if pk else "nas.create", obj=nas, before=before, after=_nas_state(nas))
        _nas_sync(request)
        messages.success(request, f"NAS {nas.name} saved.")
        return redirect("radius:routers")
    return render(request, "radius/router_form.html", {"form": form, "nas": nas})


@role_required(ADMIN)
def router_delete(request, pk):
    nas = get_object_or_404(Nas, pk=pk)
    # Service.nas is SET_NULL, so deleting a NAS never removes customers; it only clears their fallback NAS.
    services = Service.objects.filter(nas=nas).count()
    if request.method == "POST":
        with transaction.atomic():
            audit(request, "nas.delete", obj=nas, before=_nas_state(nas))
            nas.delete()
        _nas_sync(request)
        messages.success(request, f"NAS {nas.name} deleted.")
        return redirect("radius:routers")
    return render(request, "radius/router_delete.html", {"nas": nas, "services": services})


@role_required(ADMIN)
def router_script(request, pk):
    nas = get_object_or_404(Nas, pk=pk)
    audit(request, "nas.script_download", obj=nas)
    response = HttpResponse(render_mikrotik_script(nas), content_type="text/plain; charset=utf-8")
    response["Content-Disposition"] = content_disposition_header(True, f"icpanel-{nas.name}.rsc")
    response["Cache-Control"] = "no-store"
    return response


def _back(request):
    """Where a NAS action returns: Settings > NAS when started there, else the NAS page."""
    if request.POST.get("next") == "settings":
        return f"{reverse('core:settings')}?tab=nas"
    return reverse("radius:routers")


def _api_check(nas):
    try:
        api = collector.connect_api(nas)
        try:
            identity = next(iter(api.path("system", "identity")), {}).get("name", "?")
            version = next(iter(api.path("system", "resource")), {}).get("version", "?")
        finally:
            api.close()
    except Exception as exc:  # refused, timeout, login failure, TLS error
        return False, f"{type(exc).__name__}: {str(exc)[:120]}".rstrip(": ")
    return True, f"logged in as {nas.api_user}: {identity}, RouterOS {version}"


@require_POST
@role_required(ADMIN)
def nas_test(request, pk):
    """Connection test: ping, RouterOS API login and the RADIUS secret. Changes nothing on the router."""
    nas = get_object_or_404(Nas, pk=pk)
    reachable = collector.ping(nas.ip)
    api_ok, api_detail = _api_check(nas)
    secret = secret_matches(nas)
    checks = [
        ("Ping", reachable, "replies" if reachable else "no reply"),
        ("API", api_ok, api_detail),
        ("RADIUS secret", secret, {True: "matches (the NAS answered a test Disconnect-Request)",
                                   False: "no answer on UDP 3799: wrong secret, or /radius incoming off or blocked",
                                   None: "could not run radclient on this server"}[secret]),
    ]
    # Plain keys: the audit masks any key containing "secret".
    audit(request, "nas.test", obj=nas, after={"ping": reachable, "api": api_ok, "radius": secret})
    for name, ok, detail in checks:
        (messages.success if ok else messages.error)(request, f"{nas.name} {name}: {detail}")
    return redirect(_back(request))


@role_required(ADMIN)
def nas_secret(request, pk):
    """New random RADIUS secret for one NAS. FreeRADIUS takes it at once; the router needs the shown command."""
    nas = get_object_or_404(Nas, pk=pk)
    if request.method != "POST":
        return render(request, "radius/nas_secret.html", {"nas": nas})
    with transaction.atomic():
        nas.radius_secret = _random()
        nas.save(update_fields=["radius_secret"])
        audit(request, "nas.secret_change", obj=nas)  # the secret itself is never logged
    _nas_sync(request)
    response = render(request, "radius/nas_secret.html", {
        "nas": nas, "command": f'/radius set [find comment=icpanel] secret="{nas.radius_secret}"'})
    response["Cache-Control"] = "no-store"
    return response
