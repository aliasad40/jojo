import sys
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import AuditLog
from customers.models import Customer, Package, Service
from radius.models import RadCheck, RadReply

FORM = {
    "c-name": "Sara Ahmed",
    "c-mobile": "0321-7654321",
    "c-cnic": "33100-7654321-2",
    "c-address": "Street 5",
    "c-type": "Residential",
    "c-ntn": "",
    "c-coordinates": "31.41817110, 73.07910730",
    "s-pppoe_password": "Kq7mZp2x",
    "s-mac_binding": "aa-bb-cc-dd-ee-ff",
    "s-static_ip": "",
}


def _rate(customer):
    return RadReply.objects.get(username=customer.service.pppoe_username, attribute="Mikrotik-Rate-Limit").value


def _form(city, area, package, nas, **extra):
    return {**FORM, "c-city": city.pk, "c-area": area.pk, "s-package": package.pk, "s-nas": nas.pk, **extra}


@pytest.fixture
def billing(monkeypatch):
    fake = SimpleNamespace(
        activate_service=mock.Mock(return_value=SimpleNamespace(number="INV-2026-000001")),
        reactivate_service=mock.Mock(return_value=SimpleNamespace(number="INV-2026-000002")),
    )
    monkeypatch.setitem(sys.modules, "billing.services", fake)
    return fake


@pytest.mark.django_db
def test_compliance_is_read_only(login, make_customer):
    customer = make_customer()
    client = login("Compliance")
    assert client.get(reverse("customers:list"), {"q": "FSD-0001"}).status_code == 200
    assert client.get(reverse("customers:profile", args=[customer.pk])).status_code == 200
    assert client.get(reverse("customers:create")).status_code == 403
    assert client.get(reverse("customers:edit", args=[customer.pk])).status_code == 403
    assert client.post(reverse("customers:action", args=[customer.pk, "suspend"])).status_code == 403
    assert client.get(reverse("customers:packages")).status_code == 403


@pytest.mark.django_db
def test_list_search(login, make_customer):
    make_customer()
    client = login("Operator")
    for q in ("FSD-0001", "ali", "35202-1234567", "3520212345671", "0300-123", "03001234567", "xyz.fsd"):
        assert b"FSD-0001" in client.get(reverse("customers:list"), {"q": q}).content, q
    assert b"FSD-0001" not in client.get(reverse("customers:list"), {"q": "nobody"}).content


@pytest.mark.django_db
def test_edit_keeps_password_when_blank(login, make_customer, city, area, nas):
    customer = make_customer()
    client = login("Operator")
    assert client.get(reverse("customers:edit", args=[customer.pk])).status_code == 200
    data = {**_form(city, area, customer.service.package, nas), "c-cnic": "3520212345671", "s-pppoe_password": ""}
    del data["s-package"]
    response = client.post(reverse("customers:edit", args=[customer.pk]), data)
    assert response.status_code == 302
    service = Service.objects.get()
    assert service.pppoe_password == "Abc23456" and service.customer.name == "Sara Ahmed"
    assert service.customer.versions.count() == 2
    # Typed with dashes / without dashes, stored in one form; 8 decimals kept.
    assert service.customer.mobile == "03217654321" and service.customer.cnic == "35202-1234567-1"
    assert service.customer.latitude == Decimal("31.41817110")


@pytest.mark.django_db
def test_edit_replaces_kyc_file(login, make_customer, city, area, nas, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    customer = make_customer()
    customer.cnic_back.save("x.pdf", SimpleUploadedFile("x.pdf", b"%PDF-1.4 old"), save=True)
    old = tmp_path / customer.cnic_back.name
    data = {**_form(city, area, customer.service.package, nas), "c-cnic": customer.cnic, "s-pppoe_password": "",
            "k-cnic_back": SimpleUploadedFile("new.pdf", b"%PDF-1.4 new")}
    del data["s-package"]
    assert login("Operator").post(reverse("customers:edit", args=[customer.pk]), data).status_code == 302
    customer.refresh_from_db()
    assert not old.exists() and (tmp_path / customer.cnic_back.name).read_bytes() == b"%PDF-1.4 new"


@pytest.mark.django_db
def test_password_visible_to_admin_only(login, make_customer):
    customer = make_customer()
    url = reverse("customers:profile", args=[customer.pk])
    assert b"Abc23456" not in login("Operator").get(url).content
    assert b"Abc23456" in login("Admin").get(url).content


@pytest.mark.django_db
def test_activate_passes_extra_lines(login, make_customer, billing):
    customer = make_customer()
    client = login("Operator")
    response = client.post(reverse("customers:action", args=[customer.pk, "activate"]),
                           {"installation_fee": "1000", "security_deposit": ""})
    assert response.status_code == 302
    args, kwargs = billing.activate_service.call_args
    assert args[0].pk == customer.service.pk
    assert kwargs["extra_lines"] == [("INST", "Installation fee", Decimal("1000.00"))]
    assert AuditLog.objects.filter(action="service.activate").exists()


@pytest.mark.django_db
def test_suspend_resume_and_close(login, make_customer, run):
    customer = make_customer()
    Service.objects.filter(pk=customer.service.pk).update(status="active")
    client = login("Operator")
    url = lambda action: reverse("customers:action", args=[customer.pk, action])  # noqa: E731
    username = customer.service.pppoe_username

    client.post(url("suspend"))
    assert Service.objects.get().status == "suspended"
    assert RadCheck.objects.filter(username=username, attribute="Auth-Type").exists()
    assert run.call_args.args[0][9] == "disconnect"

    client.post(url("resume"))
    assert Service.objects.get().status == "active"
    assert not RadCheck.objects.filter(username=username, attribute="Auth-Type").exists()

    client.post(url("resume"))  # not suspended: refused, nothing logged
    assert AuditLog.objects.filter(action="service.resume").count() == 1

    client.post(url("close"))
    assert Customer.objects.get().status == "closed" and Service.objects.get().status == "disabled"
    assert client.post(url("suspend")).status_code == 302
    assert not AuditLog.objects.filter(action="service.suspend").count() > 1


@pytest.mark.django_db
def test_change_package_and_reset_mac(login, make_customer, run):
    customer = make_customer(mac_binding="AA:BB:CC:DD:EE:FF")
    fast = Package.objects.create(name="20 Mbps", download_mbps=20, upload_mbps=10, price=Decimal("3000"))
    client = login("Operator")
    client.post(reverse("customers:action", args=[customer.pk, "change-package"]), {"package": fast.pk})
    assert _rate(customer) == "10M/20M"
    client.post(reverse("customers:action", args=[customer.pk, "reset-mac"]))
    assert Service.objects.get().mac_binding == ""
    assert not RadCheck.objects.filter(attribute="Calling-Station-Id").exists()
    assert AuditLog.objects.filter(action__in=["service.change-package", "service.reset-mac"]).count() == 2


@pytest.mark.django_db
def test_packages_admin_only_and_resync(login, make_customer, package):
    customer = make_customer()
    assert login("Operator").get(reverse("customers:packages")).status_code == 403
    client = login("Admin")
    assert client.get(reverse("customers:packages")).status_code == 200
    assert client.get(reverse("customers:package_create")).status_code == 200
    response = client.post(reverse("customers:package_edit", args=[package.pk]),
                           {"name": package.name, "download_mbps": 15, "upload_mbps": 15, "price": "2500",
                            "is_active": "on"})
    assert response.status_code == 302
    assert _rate(customer) == "15M/15M"
    assert AuditLog.objects.filter(action="package.update").exists()


@pytest.mark.django_db
def test_contract_print_and_pdf(login, make_customer, site, monkeypatch):
    site.company_name, site.address, site.contract_term_months = "KK Networks", "Office 4, Kohinoor Plaza", 24
    site.save()
    customer = make_customer()
    client = login("Operator")
    html = client.get(reverse("customers:contract", args=[customer.pk])).content.decode()
    assert "Standard Contract of Service- Internet Service Provider" in html
    assert '<span class="fill">KK Networks</span> having its registered office at' in html
    assert "Office 4, Kohinoor Plaza" in html and ">Ali Khan<" in html and ">35202-1234567-1<" in html
    assert html.count('<span class="fill">24 months</span>') == 2  # clauses 1.9 and 6.1
    assert f"Customer ID: {customer.customer_id}" in html and "&lt;Service provider Name&gt;" not in html
    assert AuditLog.objects.filter(action="customer.contract_print", object_id=str(customer.pk)).exists()

    fake = SimpleNamespace(HTML=lambda string: SimpleNamespace(write_pdf=lambda: b"%PDF-fake"))
    monkeypatch.setitem(sys.modules, "weasyprint", fake)
    pdf = client.get(reverse("customers:contract_pdf", args=[customer.pk]))
    assert pdf.content == b"%PDF-fake" and pdf["Content-Type"] == "application/pdf"
    assert pdf["Content-Disposition"] == f'attachment; filename="contract-{customer.customer_id}.pdf"'

    draft = Customer.objects.create(name="D", mobile="03001234567", cnic="35202-1111111-1", address="x",
                                    status="draft")
    assert client.get(reverse("customers:contract", args=[draft.pk])).status_code == 404
    assert login("Compliance").get(reverse("customers:contract", args=[customer.pk])).status_code == 403


@pytest.mark.django_db
def test_resume_after_period_ran_out_expires(login, make_customer, run):
    from datetime import timedelta

    from django.utils import timezone

    customer = make_customer()
    Service.objects.filter(pk=customer.service.pk).update(status="suspended",
                                                          expires_at=timezone.now() - timedelta(days=1))
    login("Operator").post(reverse("customers:action", args=[customer.pk, "resume"]))
    assert Service.objects.get().status == "expired"


@pytest.mark.django_db
@pytest.mark.parametrize("activated, days_left, expected", [
    (False, None, "disabled"), (True, 5, "active"), (True, -1, "expired")])
def test_reopen_closed_account(login, make_customer, run, activated, days_left, expected):
    from datetime import timedelta

    from django.utils import timezone

    customer = make_customer()
    now = timezone.now()
    Service.objects.filter(pk=customer.service.pk).update(
        status="disabled", activated_at=now - timedelta(days=40) if activated else None,
        expires_at=now + timedelta(days=days_left) if days_left is not None else None)
    Customer.objects.filter(pk=customer.pk).update(status="closed")
    url = reverse("customers:reopen", args=[customer.pk])
    assert login("Operator").post(url).status_code == 403
    login("Admin").post(url)
    assert Customer.objects.get().status == "active" and Service.objects.get().status == expected
    blocked = RadCheck.objects.filter(username=customer.service.pppoe_username, attribute="Auth-Type").exists()
    assert blocked == (expected != "active")
    assert AuditLog.objects.filter(action="customer.reopen").count() == 1
    login("Admin").post(url)  # not closed any more: refused
    assert AuditLog.objects.filter(action="customer.reopen").count() == 1


def _billed(customer, user):
    """Activated 26 days ago with its renewal (next period, starts in 4 days) already issued."""
    from datetime import timedelta

    from django.utils import timezone

    from billing import services
    from billing.seed import seed_item_types

    seed_item_types()
    now = timezone.now()
    services.activate_service(customer.service, user, now=now - timedelta(days=26))
    return services.generate_renewals(now=now)[0]


@pytest.mark.django_db
def test_close_voids_unstarted_renewal(login, make_customer, make_user, run):
    customer = make_customer()
    renewal = _billed(customer, make_user())
    login("Operator").post(reverse("customers:action", args=[customer.pk, "close"]))
    renewal.refresh_from_db()
    activation = customer.invoices.get(kind="activation")
    assert renewal.status == "void" and activation.status == "unpaid"  # the running period stays billed
    assert AuditLog.objects.filter(action="invoice.void").count() == 1


@pytest.mark.django_db
def test_change_package_reissues_unpaid_renewal(login, make_customer, make_user, run):
    customer = make_customer()
    renewal = _billed(customer, make_user())
    fast = Package.objects.create(name="20 Mbps", download_mbps=20, upload_mbps=10, price=Decimal("3000"))
    login("Operator").post(reverse("customers:action", args=[customer.pk, "change-package"]), {"package": fast.pk})
    renewal.refresh_from_db()
    new = customer.invoices.get(kind="renewal", status="unpaid")
    assert renewal.status == "void" and new.period_from == renewal.period_from
    assert new.lines.get(item_type__code="PKG").unit_price == Decimal("3000.00")
