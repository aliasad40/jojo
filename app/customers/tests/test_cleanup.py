"""cleanup_data management command (A1): FK-safe, category-scoped go-live reset."""

from datetime import date
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from billing.models import Invoice, Payment
from customers.models import Customer, Package, Service
from helpdesk.models import Ticket
from nms.models import Alert, DeviceMetric
from radius.models import Nas


def run(*args):
    out = StringIO()
    call_command("cleanup_data", *args, stdout=out)
    return out.getvalue()


def _alert():
    return Alert.objects.create(kind="down", severity="warning", message="m", started_at=timezone.now())


def _invoice(customer, service):
    inv = Invoice.objects.create(number="INV-1", customer=customer, service=service,
                                 issue_date=date.today(), due_date=date.today(), total=Decimal("100"))
    Payment.objects.create(invoice=inv, amount=Decimal("100"), received_on=timezone.now())
    return inv


@pytest.mark.django_db
def test_dry_run_deletes_nothing(make_customer, nas):
    make_customer()
    _alert()
    out = run("--categories", "nms,customers", "--dry-run")
    assert "would delete" in out
    assert Alert.objects.count() == 1 and Customer.objects.count() == 1  # untouched


@pytest.mark.django_db
def test_nms_only(make_customer, nas):
    make_customer()
    _alert()
    DeviceMetric.objects.create(nas=nas, reachable=True, checked_at=timezone.now(), interfaces={})
    run("--categories", "nms", "--yes")
    assert Alert.objects.count() == 0 and DeviceMetric.objects.count() == 0
    assert Customer.objects.count() == 1  # customers kept


@pytest.mark.django_db
def test_customers_cascade_pulls_in_invoices_and_tickets(make_customer, nas):
    c = make_customer()
    Ticket.objects.create(number="TKT-000001", customer=c, category="other", subject="x")
    _invoice(c, c.service)
    run("--categories", "customers", "--yes")  # billing + helpdesk auto-added (Invoice/Ticket PROTECT customer)
    assert Customer.objects.count() == 0
    assert Service.objects.count() == 0
    assert Ticket.objects.count() == 0
    assert Invoice.objects.count() == 0 and Payment.objects.count() == 0
    assert Nas.objects.exists() and Package.objects.exists()  # config kept


@pytest.mark.django_db
def test_requires_yes(make_customer, nas):
    _alert()
    with pytest.raises(CommandError, match="--yes"):
        run("--categories", "nms")
    assert Alert.objects.count() == 1


@pytest.mark.django_db
def test_unknown_category(db):
    with pytest.raises(CommandError, match="unknown categories"):
        run("--categories", "bogus", "--yes")


@pytest.mark.django_db
def test_customers_keep_radius_selftest_user(make_customer, nas):
    from radius.models import RadCheck
    from radius.services import SELFTEST_USER

    make_customer()
    RadCheck.objects.create(username=SELFTEST_USER, attribute="Cleartext-Password", op=":=", value="x")
    run("--categories", "customers", "--yes")
    assert list(RadCheck.objects.values_list("username", flat=True)) == [SELFTEST_USER]
