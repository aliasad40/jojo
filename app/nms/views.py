from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from billing.models import Invoice, Payment
from core.audit import audit
from core.models import SiteSettings
from core.roles import ADMIN, OPERATOR, role_required
from customers.models import Customer, Service
from helpdesk.models import Ticket
from nms.models import Alert, DeviceMetric
from nms.notify import send_telegram
from radius.models import Nas, RadAcct

UNPAID = ["unpaid", "partial"]


OPEN_TICKETS = ["open", "in_progress"]


def _money(value):
    return f"Rs {value or 0:,.0f}"


@login_required
def dashboard(request):
    now = timezone.now()
    today = timezone.localdate()
    billed = Invoice.objects.filter(status__in=UNPAID).aggregate(s=Sum("total"))["s"] or Decimal(0)
    paid = Payment.objects.filter(invoice__status__in=UNPAID).aggregate(s=Sum("amount"))["s"] or Decimal(0)
    collected = Payment.objects.filter(received_on__date=today).aggregate(s=Sum("amount"))["s"]
    open_tickets = Ticket.objects.filter(status__in=OPEN_TICKETS)
    # (label, value, icon, colour, url name or "") — the URL is only used when the viewer may open it.
    tiles = [
        ("Active customers", Customer.objects.filter(status="active").count(), "people", "primary", "customers:list"),
        ("Online now", RadAcct.objects.filter(acctstoptime__isnull=True).count(), "wifi", "success", "radius:online"),
        ("Expiring in 3 days", Service.objects.filter(
            status=Service.STATUS_ACTIVE, expires_at__gte=now, expires_at__lte=now + timedelta(days=3)).count(),
         "hourglass-split", "warning", ""),
        ("Collected today", _money(collected), "cash-coin", "success", "billing:cash_summary"),
        ("Outstanding", _money(billed - paid), "receipt", "danger", "billing:invoices"),
        ("Open tickets", open_tickets.count(), "headset", "info", "helpdesk:tickets"),
        ("Routers down", Alert.objects.filter(kind="router_down", resolved_at__isnull=True).count(),
         "hdd-network", "danger", "nms:status"),
    ]
    tickets = (open_tickets.select_related("customer", "assigned_to")
               .order_by("priority", "created_at")[:10])  # "high" sorts before "normal": high first, oldest first
    ticket_counts = {
        "open": Ticket.objects.filter(status="open").count(),
        "in_progress": Ticket.objects.filter(status="in_progress").count(),
        "resolved_today": Ticket.objects.filter(resolved_at__date=today).count(),
    }
    alerts = Alert.objects.select_related("nas")[:8]
    return render(request, "nms/dashboard.html", {
        "tiles": tiles, "alerts": alerts, "tickets": tickets, "ticket_counts": ticket_counts,
    })


@role_required(OPERATOR)
def status(request):
    routers = []
    for nas in Nas.objects.filter(is_active=True):  # shortcut: one query per router; fine for tens of routers
        routers.append((nas, nas.metrics.first()))
    open_alerts = Alert.objects.filter(resolved_at__isnull=True).select_related("nas", "acknowledged_by")
    history = Paginator(Alert.objects.filter(resolved_at__isnull=False).select_related("nas"), 25)
    return render(request, "nms/status.html", {
        "routers": routers,
        "open_alerts": open_alerts,
        "history": history.get_page(request.GET.get("page")),
    })


@require_POST
@role_required(OPERATOR)
def acknowledge(request, pk):
    alert = get_object_or_404(Alert, pk=pk, resolved_at__isnull=True)
    if alert.acknowledged_at is None:
        alert.acknowledged_by, alert.acknowledged_at = request.user, timezone.now()
        alert.save(update_fields=["acknowledged_by", "acknowledged_at"])
        audit(request, "alert.acknowledge", obj=alert, after={"kind": alert.kind, "message": alert.message})
    return redirect("nms:status")


def sparkline(values, width=600, height=60):
    """SVG polyline points for a 0-100-ish series; None values are skipped."""
    pts = [(i, v) for i, v in enumerate(values) if v is not None]
    if not pts:
        return {"points": "", "last": None, "max": None}
    top = max(max(v for _, v in pts), 1)
    step = width / max(len(values) - 1, 1)
    points = " ".join(f"{i * step:.1f},{height - v * height / top:.1f}" for i, v in pts)
    return {"points": points, "last": pts[-1][1], "max": top}


@role_required(OPERATOR)
def router_detail(request, pk):
    nas = get_object_or_404(Nas, pk=pk)
    since = timezone.now() - timedelta(days=7)
    rows = list(DeviceMetric.objects.filter(nas=nas, checked_at__gte=since).order_by("checked_at")
                .values_list("cpu", "memory", "ppp_active"))
    rows = rows[:: max(len(rows) // 300, 1)]  # about 300 points per graph
    graphs = [(label, sparkline([r[i] for r in rows])) for i, label in enumerate(["CPU %", "Memory %", "PPP active"])]
    return render(request, "nms/router_detail.html", {
        "nas": nas,
        "latest": nas.metrics.first(),
        "graphs": graphs,
        "alerts": nas.alerts.all()[:20],
    })


@require_POST
@role_required(ADMIN)
def telegram_test(request):
    site = SiteSettings.load()
    if send_telegram(site, f"Test message from {site.company_name} panel"):
        messages.success(request, "Telegram test message sent.")
    else:
        messages.error(request, "Telegram test failed. Check the bot token, chat ID and server internet access.")
    audit(request, "telegram.test")
    back = request.META.get("HTTP_REFERER", "")
    if url_has_allowed_host_and_scheme(back, {request.get_host()}, require_https=request.is_secure()):
        return redirect(back)
    return redirect("nms:status")
