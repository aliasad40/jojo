"""Billing cycle (design v2, "Billing cycle (30 days)"). Every change is audit-logged.

Business-rule violations raise django.core.exceptions.ValidationError; views show its message.
"""

import importlib
import logging
import re
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, Max, OuterRef
from django.utils import timezone

from billing import tax
from billing.models import Invoice, InvoiceItemType, InvoiceLine, Payment
from core.audit import audit
from core.counters import next_number
from core.models import SiteSettings
from customers.models import Service

log = logging.getLogger(__name__)

PERIOD = timedelta(days=30)
PACKAGE_KINDS = (Invoice.KIND_ACTIVATION, Invoice.KIND_RENEWAL)
GST_CODES = ("HWSALE", "CABLE")  # 18% sales tax: needs an STRN
FINE_TEXT = "Late payment fine ({})"
FINE_RE = re.compile(r"Late payment fine \((.+)\)")


def _radius():
    # Imported lazily: radius.services talks to routers. Tests replace this function.
    return importlib.import_module("radius.services")


def _iso(value):
    return value.isoformat() if value else None


def _inv_state(inv):
    return {"number": inv.number, "status": inv.status, "total": str(inv.total)}


def _svc_state(service):
    return {"status": service.status, "expires_at": _iso(service.expires_at)}


def _package_line(service):
    p = service.package
    return ("PKG", f"Internet package {p.name} ({p.download_mbps} Mbps), 30 days", p.price)


def create_invoice(customer, lines, kind, service=None, period=None, user=None, now=None, request=None):
    """Issue an invoice. `lines`: (item_code, description, unit_price[, qty]); `period`: (from, to) datetimes."""
    now = now or timezone.now()
    site = SiteSettings.load()
    types = {t.code: t for t in InvoiceItemType.objects.all()}
    built, amounts, listed = [], [], Decimal("0")
    for code, description, price, *rest in lines:
        t = types.get(code)
        if t is None:
            raise ValidationError(f"Unknown item type {code}.")
        if code in GST_CODES and not site.strn.strip():
            raise ValidationError(f"{t.name} needs the company STRN in Settings first.")
        price, qty = Decimal(price), Decimal(rest[0] if rest else 1)
        if price < 0 or qty <= 0:
            raise ValidationError("Price cannot be negative and quantity must be positive.")
        gross = tax.q2(price * qty)
        rates = (t.prov_tax_rate, t.fbr_gst_rate, t.adv_tax_rate, t.adv_tax_on_prov)
        if site.prices_include_tax:
            listed += gross
            gross = tax.base_from_inclusive(gross, *rates)
        line = tax.compute_line(gross, *rates)
        amounts.append(line)
        built.append(
            InvoiceLine(
                item_type=t,
                description=(description or t.name)[:200],
                qty=qty,
                unit_price=price,
                prov_tax_rate=t.prov_tax_rate,
                fbr_gst_rate=t.fbr_gst_rate,
                adv_tax_rate=t.adv_tax_rate,
                adv_tax_on_prov=t.adv_tax_on_prov,
                **line,
            )
        )
    if not built:
        raise ValidationError("An invoice needs at least one line.")
    built.sort(key=lambda line: line.item_type.sort_order)  # stable: ids follow the print order
    totals = tax.invoice_totals(amounts, listed if site.prices_include_tax else None)

    issue_date = timezone.localdate(now)
    due_date = issue_date
    if kind == Invoice.KIND_RENEWAL:
        due_date = timezone.localdate(period[0]) + timedelta(days=site.grace_days)
    with transaction.atomic():
        seq = next_number(f"invoice-{issue_date.year}")
        inv = Invoice.objects.create(
            number=f"{site.invoice_prefix}-{issue_date.year}-{seq:05d}",
            customer=customer,
            service=service,
            kind=kind,
            issue_date=issue_date,
            due_date=due_date,
            period_from=period[0] if period else None,
            period_to=period[1] if period else None,
            created_by=user,
            **totals,
        )
        for line in built:
            line.invoice = inv
        InvoiceLine.objects.bulk_create(built)
        audit(request, "invoice.create", obj=inv, after=_inv_state(inv), user=user)
    return inv


def activate_service(service, user, extra_lines=(), now=None):
    """First activation: active now, 30-day period, activation invoice (package + extras). Rule 1."""
    now = now or timezone.now()
    with transaction.atomic():
        service = Service.objects.select_for_update().select_related("customer", "package").get(pk=service.pk)
        if service.activated_at:
            raise ValidationError("Service is already activated; use Reactivate.")
        before = _svc_state(service)
        end = now + PERIOD
        inv = create_invoice(
            service.customer,
            [_package_line(service), *extra_lines],
            Invoice.KIND_ACTIVATION,
            service,
            (now, end),
            user,
            now,
        )
        service.activated_at, service.expires_at, service.status = now, end, Service.STATUS_ACTIVE
        service.save(update_fields=["activated_at", "expires_at", "status"])
        _radius().sync_service(service)
        audit(None, "service.activate", obj=service, before=before, after=_svc_state(service), user=user)
    return inv


def _package_invoice(service, period, user, now):
    """Package invoice plus one FINE line per invoice paid after its due date and not fined yet. Rule 5."""
    site = SiteSettings.load()
    lines = [_package_line(service)]
    fined = []
    if site.late_fine_amount > 0:
        # Lock first (PostgreSQL refuses FOR UPDATE with the GROUP BY of annotate): a concurrent
        # renewal/reactivation waits here and then no longer sees the rows we mark fine_applied.
        unfined = Invoice.objects.select_for_update().filter(
            customer=service.customer, status="paid", fine_applied=False
        )
        paid = Invoice.objects.filter(pk__in=list(unfined.values_list("pk", flat=True))).annotate(
            paid_on=Max("payments__received_on")
        )
        for old in paid:
            if old.paid_on and timezone.localdate(old.paid_on) > old.due_date:
                lines.append(("FINE", FINE_TEXT.format(old.number), site.late_fine_amount))
                fined.append(old.pk)
    inv = create_invoice(service.customer, lines, Invoice.KIND_RENEWAL, service, period, user, now)
    Invoice.objects.filter(pk__in=fined).update(fine_applied=True)
    return inv


def _renew(service, now):
    return _package_invoice(service, (service.expires_at, service.expires_at + PERIOD), None, now)


def reprice_renewal(service, user, now=None, request=None):
    """After a package change: void the unpaid, payment-less renewal for a coming period and bill it again
    at the current package price. Call inside the caller's transaction. Returns the new invoice or None."""
    now = now or timezone.now()
    old = Invoice.objects.filter(
        service=service, kind=Invoice.KIND_RENEWAL, status="unpaid", period_from__gte=now
    ).first()
    if old is None:
        return None
    void_invoice(old, f"Package changed to {service.package.name}; re-issued", user, now, request)
    return _package_invoice(service, (old.period_from, old.period_to), user, now)  # also re-takes reopened fines


def generate_renewals(now=None):
    """Renewal invoice `invoice_days_before_expiry` days before expiry; one per (service, period_from). Rules 2, 8."""
    now = now or timezone.now()
    site = SiteSettings.load()
    horizon = now + timedelta(days=site.invoice_days_before_expiry)
    created = []
    services = Service.objects.filter(
        status__in=[Service.STATUS_ACTIVE, Service.STATUS_EXPIRED], expires_at__lte=horizon
    ).select_related("customer", "package")
    for service in services:
        billed = Invoice.objects.filter(service=service, kind__in=PACKAGE_KINDS, period_from=service.expires_at)
        if billed.exclude(status="void").exists():
            continue
        try:
            with transaction.atomic():
                created.append(_renew(service, now))
        except IntegrityError:
            continue  # a concurrent run billed this period first (unique constraint)
    return created


def record_payment(invoice, amount, method, reference, user, now=None, request=None):
    """Manual payment, never above the balance. Full payment of a package invoice extends the service. Rule 4."""
    now = now or timezone.now()
    amount = Decimal(amount)
    if amount <= 0 or amount != tax.q2(amount):
        raise ValidationError("Amount must be positive with at most 2 decimals.")
    if method not in dict(Payment.METHODS):
        raise ValidationError("Unknown payment method.")
    with transaction.atomic():
        inv = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if inv.status == "void":
            raise ValidationError("A void invoice cannot be paid.")
        if amount > inv.balance:
            raise ValidationError(f"Amount is more than the balance ({inv.balance}).")
        before = _inv_state(inv)
        pay = Payment.objects.create(
            invoice=inv, amount=amount, method=method, reference=reference, received_on=now, received_by=user
        )
        inv.status = "paid" if inv.balance == 0 else "partial"
        inv.save(update_fields=["status"])
        audit(
            request,
            "payment.create",
            obj=pay,
            before=before,
            after={**_inv_state(inv), "amount": str(amount), "method": method, "reference": reference},
            user=user,
        )
        if inv.status == "paid" and inv.kind in PACKAGE_KINDS and inv.service_id:
            _extend(inv, user, now)
    invoice.refresh_from_db()
    return pay


def _extend(inv, user, now):
    service = Service.objects.select_for_update().get(pk=inv.service_id)
    before = _svc_state(service)
    # max(), never "+30 days": paying the activation invoice gives no free period; late payment keeps the anniversary.
    if service.expires_at is None or inv.period_to > service.expires_at:
        service.expires_at = inv.period_to
    resume = service.status == Service.STATUS_EXPIRED and service.expires_at > now  # suspended stays suspended
    if resume:
        service.status = Service.STATUS_ACTIVE
    service.save(update_fields=["expires_at", "status"])
    if resume:
        _radius().sync_service(service)
    audit(None, "service.extend", obj=service, before=before, after=_svc_state(service), user=user)


def void_invoice(invoice, reason, user, now=None, request=None):
    """Void instead of delete. Refused once any payment exists. Rule 9."""
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required to void an invoice.")
    with transaction.atomic():
        inv = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if inv.status == "void":
            raise ValidationError("Invoice is already void.")
        if inv.payments.exists():
            raise ValidationError("An invoice with a payment cannot be voided.")
        before = _inv_state(inv)
        inv.status, inv.voided_at, inv.void_reason = "void", now or timezone.now(), reason[:200]
        inv.save(update_fields=["status", "voided_at", "void_reason"])
        # Fines carried by this invoice were never collected: charge them again on the next package invoice.
        fines = [m[1] for d in inv.lines.filter(item_type__code="FINE").values_list("description", flat=True)
                 if (m := FINE_RE.fullmatch(d))]
        Invoice.objects.filter(customer_id=inv.customer_id, number__in=fines).update(fine_applied=False)
        after = {**_inv_state(inv), "reason": reason, **({"fines_reopened": fines} if fines else {})}
        audit(request, "invoice.void", obj=inv, before=before, after=after, user=user)
    invoice.refresh_from_db()
    return inv


def expire_due(now=None):
    """Active services past expires_at + grace_days whose covering invoice is unpaid become Expired. Rule 7."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=SiteSettings.load().grace_days)
    covered = Invoice.objects.filter(
        service=OuterRef("pk"), kind__in=PACKAGE_KINDS, status="paid", period_from=OuterRef("expires_at")
    )
    expired = []
    for service in Service.objects.filter(status=Service.STATUS_ACTIVE, expires_at__lte=cutoff).exclude(
        Exists(covered)
    ):
        with transaction.atomic():
            service = Service.objects.select_for_update().get(pk=service.pk)
            if service.status != Service.STATUS_ACTIVE or service.expires_at > cutoff:
                continue  # paid meanwhile
            service.status = Service.STATUS_EXPIRED
            service.save(update_fields=["status"])
            _radius().sync_service(service)
            audit(None, "service.expire", obj=service, before={"status": "active"}, after=_svc_state(service))
        try:
            _radius().disconnect(service)
        except Exception:
            log.exception("Disconnect failed for %s", service)  # RADIUS already rejects the next login
        expired.append(service)
    return expired


def reactivate_service(service, user, now=None):
    """Coming back after a lapsed period: void the lapsed unpaid package invoice, bill now -> +30 days. Rule 6."""
    now = now or timezone.now()
    with transaction.atomic():
        service = Service.objects.select_for_update().select_related("customer", "package").get(pk=service.pk)
        if service.status != Service.STATUS_EXPIRED:
            raise ValidationError("Only an expired service can be reactivated.")
        unpaid = Invoice.objects.filter(service=service, kind__in=PACKAGE_KINDS, status__in=["unpaid", "partial"])
        current = unpaid.filter(period_to__gt=now).first()
        if current:
            raise ValidationError(f"Invoice {current.number} still covers today; record its payment instead.")
        for old in unpaid.filter(status="unpaid"):
            void_invoice(old, "Lapsed period; service reactivated", user, now)
        before = _svc_state(service)
        end = now + PERIOD
        inv = _package_invoice(service, (now, end), user, now)  # includes fines reopened by the voids above
        service.expires_at, service.status = end, Service.STATUS_ACTIVE
        service.save(update_fields=["expires_at", "status"])
        _radius().sync_service(service)
        audit(None, "service.reactivate", obj=service, before=before, after=_svc_state(service), user=user)
    return inv
