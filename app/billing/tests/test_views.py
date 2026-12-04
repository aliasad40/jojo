from decimal import Decimal as D

import pytest
from django.contrib.auth.models import Group, User
from django.urls import reverse

from billing import services
from billing.models import Invoice, InvoiceItemType, Payment

from .conftest import T0

pytestmark = pytest.mark.urls("billing.tests.urls")


@pytest.fixture
def invoice(site, make_service, radius, operator):
    return services.activate_service(make_service(), operator, now=T0)


@pytest.fixture
def client_op(client, operator):
    client.force_login(operator)
    return client


def test_compliance_user_is_refused(client, invoice):
    user = User.objects.create_user("comp", password="x")
    user.groups.add(Group.objects.get_or_create(name="Compliance")[0])
    client.force_login(user)
    assert client.get(reverse("billing:invoices")).status_code == 403


def test_list_filters_and_detail(client_op, invoice):
    url = reverse("billing:invoices")
    assert invoice.number in client_op.get(url, {"q": "Customer 1"}).content.decode()
    assert invoice.number not in client_op.get(url, {"status": "paid"}).content.decode()
    assert invoice.number in client_op.get(url, {"customer": "fsd-0001", "date_from": "2026-01-01"}).content.decode()
    body = client_op.get(reverse("billing:invoice_detail", args=[invoice.pk])).content.decode()
    assert "194.81" in body and "Download PDF" in body
    assert "Tax Invoice" in client_op.get(reverse("billing:invoice_print", args=[invoice.pk])).content.decode()


def test_pay_and_void_flow(client_op, invoice):
    pay_url = reverse("billing:invoice_pay", args=[invoice.pk])
    client_op.post(pay_url, {"amount": "5000", "method": "cash"})  # overpayment refused
    assert not Payment.objects.exists()
    client_op.post(pay_url, {"amount": "1373", "method": "jazzcash", "reference": "J1"})
    invoice.refresh_from_db()
    assert invoice.status == "paid" and Payment.objects.get().received_by.username == "op1"
    client_op.post(reverse("billing:invoice_void", args=[invoice.pk]), {"reason": "x"})
    invoice.refresh_from_db()
    assert invoice.status == "paid"  # paid invoices cannot be voided
    assert "1,373.00" in client_op.get(reverse("billing:payments")).content.decode()
    cash = client_op.get(reverse("billing:cash_summary")).content.decode()  # today: payment was just recorded
    assert "JazzCash" in cash and "op1" in cash


def test_manual_invoice_create(client_op, invoice):
    pkg = InvoiceItemType.objects.get(code="INST")
    data = {"customer": "FSD-0001", "form-TOTAL_FORMS": "2", "form-INITIAL_FORMS": "0"}
    data.update({"form-0-item_type": pkg.pk, "form-0-qty": "1", "form-0-unit_price": "1000", "form-1-qty": "1"})
    resp = client_op.post(reverse("billing:invoice_create"), data)
    created = Invoice.objects.get(kind="manual")
    assert resp.status_code == 302 and created.total == D("1374") and created.lines.count() == 1
    assert client_op.get(reverse("billing:invoice_create")).status_code == 200


def test_detail_shows_line_tax_rates(client_op, invoice):
    body = client_op.get(reverse("billing:invoice_detail", args=[invoice.pk])).content.decode()
    assert "@ 19.5%" in body and "@ 15%" in body and "@ 0%" in body
