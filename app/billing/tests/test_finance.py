from datetime import date, datetime, timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import Group, User
from django.urls import reverse
from django.utils import timezone

from billing import reports, services
from billing.models import Invoice

from .conftest import T0

PKT = ZoneInfo("Asia/Karachi")
TODAY = date(2026, 6, 30)
DAY = timedelta(days=1)


def at(d, hour=10, minute=0):
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=PKT)


@pytest.fixture
def bill(make_service, operator):
    customer = make_service().customer

    def make(issued, amount="100", due=None):
        inv = services.create_invoice(customer, [("DEP", "", D(amount))], "manual", user=operator, now=at(issued))
        if due:
            Invoice.objects.filter(pk=inv.pk).update(due_date=due)
            inv.refresh_from_db()
        return inv

    return make


def test_aging_boundaries_and_kpis(bill, operator):
    may = date(2026, 5, 1)
    by_due = {d: bill(may, due=TODAY - d * DAY) for d in (-1, 0, 30, 31, 60, 61, 90, 91)}
    services.record_payment(by_due[30], D("40"), "jazzcash", "", operator, now=at(date(2026, 6, 5)))

    paid_may = bill(may)
    services.record_payment(paid_may, D("100"), "cash", "", operator, now=at(date(2026, 5, 31), 23, 30))
    june_a, june_b, june_void = bill(date(2026, 6, 2)), bill(date(2026, 6, 10)), bill(date(2026, 6, 10))
    services.record_payment(june_a, D("100"), "bank", "", operator, now=at(date(2026, 6, 5)))
    services.record_payment(june_b, D("100"), "cash", "", operator, now=at(TODAY, 0, 5))
    services.void_invoice(june_void, "test", operator)

    buckets = {b["key"]: (b["count"], b["amount"]) for b in reports.aging(TODAY)}
    assert buckets == {
        "current": (1, D("100.00")),
        "0-30": (2, D("160.00")),
        "31-60": (2, D("200.00")),
        "61-90": (2, D("200.00")),
        "90+": (1, D("100.00")),
    }
    kpi = reports.finance_summary(TODAY)
    assert kpi == {
        "collected_today": D("100.00"),
        "collected_month": D("240.00"),  # 31 May 23:30 PKT is last month
        "billed_month": D("200.00"),  # void excluded
        "outstanding": D("760.00"),
    }
    assert all(isinstance(v, D) for v in kpi.values())
    assert sum(a for _, a in buckets.values()) == kpi["outstanding"]
    assert {r["method"]: r["total"] for r in reports.collections_by_method(TODAY)} == {
        "cash": D("100"),
        "bank": D("100"),
        "jazzcash": D("40"),
    }
    assert set(Invoice.objects.filter(reports.aging_q("31-60", TODAY))) == {by_due[31], by_due[60]}


def test_finance_summary_empty_is_zero(db):
    assert reports.finance_summary(TODAY) == dict.fromkeys(
        ("collected_today", "collected_month", "billed_month", "outstanding"), D("0.00")
    )


def test_expiring_services_with_renewal_status(make_service, radius, operator):
    soon, later = make_service(), make_service()
    services.activate_service(soon, operator, now=T0)
    services.activate_service(later, operator, now=T0 + 3 * DAY)
    now = T0 + 27 * DAY  # soon expires in 3 days, later in 6
    services.generate_renewals(now=now)
    rows = list(reports.expiring_services(now))
    assert [s.pk for s in rows] == [soon.pk]
    renewal = Invoice.objects.get(service=soon, kind="renewal")
    row = rows[0]
    assert (row.renewal_pk, row.renewal_number, row.renewal_status) == (renewal.pk, renewal.number, "unpaid")


pytestmark_urls = pytest.mark.urls("billing.tests.urls")


@pytestmark_urls
def test_finance_page_numbers_and_aging_link(client, bill, operator):
    today = timezone.localdate()
    inv = bill(today)
    services.record_payment(inv, D("40"), "cash", "", operator)
    client.force_login(operator)
    body = client.get(reverse("billing:finance")).content.decode()
    assert 'id="kpi-collected-today">Rs 40.00' in body
    assert 'id="kpi-outstanding">Rs 60.00' in body
    assert 'id="kpi-billed-month">Rs 100.00' in body
    assert "?aging=0-30" in body and "Cash" in body and inv.number in body

    url = reverse("billing:invoices")
    assert inv.number in client.get(url, {"aging": "0-30"}).content.decode()
    assert inv.number not in client.get(url, {"aging": "90+"}).content.decode()
    assert inv.number not in client.get(url, {"overdue": "on"}).content.decode()  # due today, not overdue
    Invoice.objects.filter(pk=inv.pk).update(due_date=today - DAY)
    assert inv.number in client.get(url, {"overdue": "on", "kind": "manual"}).content.decode()
    assert inv.number not in client.get(url, {"kind": "renewal"}).content.decode()


@pytestmark_urls
@pytest.mark.parametrize("role, status", [("Operator", 200), ("Admin", 200), ("Compliance", 403)])
def test_finance_role_access(client, db, role, status):
    user = User.objects.create_user(f"u-{role}", password="x")
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    client.force_login(user)
    assert client.get(reverse("billing:finance")).status_code == status
    assert client.get(reverse("billing:cash_summary")).status_code == status


@pytestmark_urls
def test_finance_requires_login(client, db):
    assert client.get(reverse("billing:finance")).status_code == 302
