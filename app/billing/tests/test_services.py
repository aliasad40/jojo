from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command

from billing import services
from billing.models import Invoice
from billing.pdf import invoice_context, render_invoice_html
from core.models import AuditLog
from customers.models import Service

from .conftest import T0

DAY = timedelta(days=1)


def renewal_of(svc):
    svc.refresh_from_db()
    return Invoice.objects.get(service=svc, kind="renewal", period_from=svc.expires_at)


def test_activation_invoice_and_inclusive_pricing(site, make_service, radius, operator):
    svc = make_service("2000.00")
    inv = services.activate_service(svc, operator, extra_lines=[("DEP", "Security deposit", D("1000"))], now=T0)
    svc.refresh_from_db()
    assert svc.status == "active" and svc.expires_at == T0 + 30 * DAY and svc.activated_at == T0
    assert (inv.period_from, inv.period_to, inv.due_date) == (T0, T0 + 30 * DAY, inv.issue_date)
    assert inv.total == D("3749") and inv.rounding == D("0.50") and inv.lines.count() == 2
    radius.sync_service.assert_called_once()
    assert AuditLog.objects.filter(action="service.activate").exists()
    with pytest.raises(ValidationError):
        services.activate_service(svc, operator, now=T0)

    site.prices_include_tax = True
    site.save()
    for price in ("999.00", "1500.00", "2000.00", "3000.00", "5000.00"):
        inv = services.activate_service(make_service(price), operator, now=T0)
        assert inv.total == D(price) and inv.subtotal < D(price)


def test_activation_payment_does_not_extend(site, make_service, radius, operator):
    svc = make_service()
    inv = services.activate_service(svc, operator, now=T0)
    services.record_payment(inv, inv.total, "cash", "", operator, now=T0)
    svc.refresh_from_db()
    assert inv.status == "paid" and svc.expires_at == T0 + 30 * DAY


def test_renewal_payment_extends_and_generation_is_idempotent(site, make_service, radius, operator):
    svc = make_service()
    services.activate_service(svc, operator, now=T0)
    assert services.generate_renewals(now=T0 + 24 * DAY) == []  # 6 days before expiry: too early
    created = services.generate_renewals(now=T0 + 26 * DAY)
    assert len(created) == 1 and services.generate_renewals(now=T0 + 27 * DAY) == []
    call_command("billing_renewals")
    svc.refresh_from_db()
    ren = renewal_of(svc)
    assert Invoice.objects.filter(service=svc, kind="renewal").count() == 1
    assert (ren.period_from, ren.period_to) == (T0 + 30 * DAY, T0 + 60 * DAY)
    assert ren.due_date == datetime(2026, 2, 9).date()  # period_from date (PKT) + grace 0
    services.record_payment(ren, ren.total, "bank", "TRX1", operator, now=T0 + 27 * DAY)
    svc.refresh_from_db()
    assert svc.expires_at == T0 + 60 * DAY and svc.status == "active"


def test_partial_payment_and_overpayment(site, make_service, radius, operator):
    svc = make_service()
    inv = services.activate_service(svc, operator, now=T0)
    services.record_payment(inv, D("373"), "cash", "", operator, now=T0)
    assert inv.status == "partial" and inv.balance == D("1000")
    with pytest.raises(ValidationError):
        services.record_payment(inv, D("1000.01"), "cash", "", operator, now=T0)
    with pytest.raises(ValidationError):
        services.record_payment(inv, D("-5"), "cash", "", operator, now=T0)
    with pytest.raises(ValidationError):
        services.void_invoice(inv, "mistake", operator)
    inv.refresh_from_db()
    assert inv.status == "partial" and inv.payments.count() == 1


def test_void_requires_reason_and_no_payment(site, make_service, radius, operator):
    inv = services.activate_service(make_service(), operator, now=T0)
    with pytest.raises(ValidationError):
        services.void_invoice(inv, "  ", operator)
    services.void_invoice(inv, "Wrong package", operator)
    assert inv.status == "void" and inv.void_reason == "Wrong package"
    with pytest.raises(ValidationError):
        services.record_payment(inv, D("1"), "cash", "", operator)


def test_expiry_late_payment_keeps_anniversary(site, make_service, radius, operator):
    svc = make_service()
    services.activate_service(svc, operator, now=T0)
    services.generate_renewals(now=T0 + 26 * DAY)
    assert services.expire_due(now=T0 + 30 * DAY - timedelta(minutes=1)) == []
    call_command("expire_services")  # real clock: far past expiry
    svc.refresh_from_db()
    assert svc.status == "expired"
    radius.disconnect.assert_called_once()
    ren = renewal_of(svc)
    services.record_payment(ren, ren.total, "cash", "", operator, now=T0 + 34 * DAY)  # 4 days late
    svc.refresh_from_db()
    assert svc.status == "active" and svc.expires_at == T0 + 60 * DAY  # not paid-time + 30


def test_grace_days_delay_expiry(site, make_service, radius, operator):
    site.grace_days = 2
    site.save()
    svc = make_service()
    services.activate_service(svc, operator, now=T0)
    assert services.expire_due(now=T0 + 31 * DAY) == []
    assert len(services.expire_due(now=T0 + 32 * DAY)) == 1


def test_suspended_stays_suspended_after_payment(site, make_service, radius, operator):
    svc = make_service()
    services.activate_service(svc, operator, now=T0)
    services.generate_renewals(now=T0 + 26 * DAY)
    Service.objects.filter(pk=svc.pk).update(status="suspended")
    radius.reset_mock()
    ren = renewal_of(svc)
    services.record_payment(ren, ren.total, "cash", "", operator, now=T0 + 27 * DAY)
    svc.refresh_from_db()
    assert svc.status == "suspended" and svc.expires_at == T0 + 60 * DAY
    radius.sync_service.assert_not_called()


def test_late_fine_applied_once(site, make_service, radius, operator):
    site.late_fine_amount = D("100")
    site.save()
    svc = make_service()
    act = services.activate_service(svc, operator, now=T0)
    services.record_payment(act, act.total, "cash", "", operator, now=T0 + 3 * DAY)  # due on issue date
    ren = services.generate_renewals(now=T0 + 26 * DAY)[0]
    fines = ren.lines.filter(item_type__code="FINE")
    assert fines.count() == 1 and fines[0].line_total == D("100.00") and ren.total == D("1473")
    act.refresh_from_db()
    assert act.fine_applied
    services.record_payment(ren, ren.total, "cash", "", operator, now=T0 + 27 * DAY)  # on time
    nxt = services.generate_renewals(now=T0 + 56 * DAY)[0]
    assert not nxt.lines.filter(item_type__code="FINE").exists()


def test_void_of_fined_invoice_reopens_fine(site, make_service, radius, operator):
    site.late_fine_amount = D("100")
    site.save()
    svc = make_service()
    act = services.activate_service(svc, operator, now=T0)
    services.record_payment(act, act.total, "cash", "", operator, now=T0 + 3 * DAY)  # paid late
    ren = services.generate_renewals(now=T0 + 26 * DAY)[0]
    services.void_invoice(ren, "Wrong amount", operator)
    act.refresh_from_db()
    assert not act.fine_applied
    assert AuditLog.objects.get(action="invoice.void").after["fines_reopened"] == [act.number]
    again = services.generate_renewals(now=T0 + 27 * DAY)[0]  # re-billed period carries the fine once
    assert again.lines.filter(item_type__code="FINE").count() == 1
    act.refresh_from_db()
    assert act.fine_applied


def test_reactivation_charges_fine_of_voided_renewal(site, make_service, radius, operator):
    site.late_fine_amount = D("100")
    site.save()
    svc = make_service()
    act = services.activate_service(svc, operator, now=T0)
    services.record_payment(act, act.total, "cash", "", operator, now=T0 + 3 * DAY)  # paid late
    ren = services.generate_renewals(now=T0 + 26 * DAY)[0]
    assert ren.lines.filter(item_type__code="FINE").count() == 1
    services.expire_due(now=T0 + 31 * DAY)
    inv = services.reactivate_service(svc, operator, now=T0 + 70 * DAY)
    ren.refresh_from_db()
    act.refresh_from_db()
    assert ren.status == "void" and act.fine_applied
    fines = inv.lines.filter(item_type__code="FINE")
    assert fines.count() == 1 and fines[0].description == f"Late payment fine ({act.number})"


def test_reactivation_after_lapsed_period(site, make_service, radius, operator):
    svc = make_service()
    services.activate_service(svc, operator, now=T0)
    services.generate_renewals(now=T0 + 26 * DAY)
    services.expire_due(now=T0 + 31 * DAY)
    with pytest.raises(ValidationError):  # renewal still covers today: pay it instead
        services.reactivate_service(svc, operator, now=T0 + 40 * DAY)
    now = T0 + 70 * DAY
    inv = services.reactivate_service(svc, operator, now=now)
    svc.refresh_from_db()
    old = Invoice.objects.get(service=svc, period_from=T0 + 30 * DAY)
    assert old.status == "void" and inv.status == "unpaid"
    assert (inv.period_from, inv.period_to) == (now, now + 30 * DAY)
    assert svc.status == "active" and svc.expires_at == now + 30 * DAY
    with pytest.raises(ValidationError):
        services.reactivate_service(svc, operator, now=now)


def test_gapless_numbering_and_strn_block(site, make_service, radius, operator):
    svc = make_service()
    a = services.activate_service(svc, operator, now=T0)
    with pytest.raises(ValidationError):
        services.create_invoice(svc.customer, [("HWSALE", "ONT", D("5000"))], "manual", now=T0)
    with pytest.raises(ValidationError):
        services.create_invoice(svc.customer, [], "manual", now=T0)
    b = services.create_invoice(svc.customer, [("SHIFT", "", D("500"))], "manual", now=T0)
    assert (a.number, b.number) == ("INV-2026-00001", "INV-2026-00002")
    site.strn = "3277876123456"
    site.save()
    c = services.create_invoice(svc.customer, [("HWSALE", "ONT", D("5000"))], "manual", now=T0)
    assert c.number == "INV-2026-00003" and c.gst == D("900.00") and c.total == D("5900")
    # 31 Dec 20:00 UTC is already 1 Jan in Asia/Karachi: new yearly sequence.
    d = services.create_invoice(
        svc.customer, [("DEP", "", D("1"))], "manual", now=datetime(2026, 12, 31, 20, tzinfo=UTC)
    )
    assert d.number == "INV-2027-00001" and d.issue_date.year == 2027


def test_invoice_html_context(site, make_service, radius, operator):
    svc = make_service()
    inv = services.activate_service(svc, operator, now=T0)
    ctx = invoice_context(inv)
    assert ctx["customer"] == svc.customer and list(ctx["lines"]) == list(inv.lines.all())
    html = render_invoice_html(inv, for_pdf=True)
    for text in ("Tax Invoice", inv.number, "xyz.fsd.0001", "194.81", "179.07", "1,373.00", "computer-generated"):
        assert text in html
    try:
        from billing.pdf import render_invoice_pdf

        assert render_invoice_pdf(inv).startswith(b"%PDF")
    except (ImportError, OSError):
        pytest.skip("WeasyPrint/Pango not available on this machine")


def test_fine_pickup_locks_paid_invoices(site, make_service, radius, operator, monkeypatch):
    from django.db.models import QuerySet

    site.late_fine_amount = D("100")
    site.save()
    svc = make_service()
    act = services.activate_service(svc, operator, now=T0)
    services.record_payment(act, act.total, "cash", "", operator, now=T0 + 3 * DAY)  # paid late
    locked, original = [], QuerySet.select_for_update

    def spy(self, *args, **kwargs):
        locked.append(self.model)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", spy)
    ren = services.generate_renewals(now=T0 + 26 * DAY)[0]
    assert Invoice in locked  # SQLite ignores FOR UPDATE, so check the lock is requested
    assert ren.lines.filter(item_type__code="FINE").count() == 1


def test_reprice_renewal_after_package_change(site, make_service, radius, operator):
    svc = make_service("1000.00")
    services.activate_service(svc, operator, now=T0)
    ren = services.generate_renewals(now=T0 + 26 * DAY)[0]
    assert services.reprice_renewal(svc, operator, now=T0 + 40 * DAY) is None  # period already started
    svc.package.price = D("2000.00")
    svc.package.save()
    svc.refresh_from_db()
    new = services.reprice_renewal(svc, operator, now=T0 + 27 * DAY)
    ren.refresh_from_db()
    assert ren.status == "void" and new.status == "unpaid" and new.total > ren.total
    assert (new.period_from, new.period_to) == (ren.period_from, ren.period_to)


def test_invoice_shows_rates_copied_at_issue(site, make_service, radius, operator):
    from billing.models import InvoiceItemType

    inv = services.activate_service(make_service(), operator, now=T0)
    InvoiceItemType.objects.filter(code="PKG").update(prov_tax_rate=D("0.16"), adv_tax_rate=D("0.10"))
    html = render_invoice_html(inv, for_pdf=True)
    assert "@ 19.5%" in html and "@ 15%" in html and "@ 16%" not in html
