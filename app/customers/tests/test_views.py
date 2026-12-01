import sys
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import pytest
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
    "c-maps_link": "https://maps.google.com/?q=31.4181,73.0791",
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
    for q in ("FSD-0001", "ali", "35202-1234567", "0300-123", "xyz.fsd"):
        assert b"FSD-0001" in client.get(reverse("customers:list"), {"q": q}).content, q
    assert b"FSD-0001" not in client.get(reverse("customers:list"), {"q": "nobody"}).content


@pytest.mark.django_db
def test_operator_creates_customer(login, site, city, area, package, nas):
    client = login("Operator")
    assert client.get(reverse("customers:create")).status_code == 200
    response = client.post(reverse("customers:create"), _form(city, area, package, nas))
    customer = Customer.objects.get()
    assert response.status_code == 302 and response.url == reverse("customers:profile", args=[customer.pk])
    assert customer.customer_id == "FSD-0001" and customer.ntn == "Not Applicable"
    assert str(customer.latitude) == "31.418100" and str(customer.longitude) == "73.079100"
    assert customer.service.mac_binding == "AA:BB:CC:DD:EE:FF"
    assert customer.created_by is not None and AuditLog.objects.filter(action="customer.create").exists()


@pytest.mark.django_db
def test_form_errors(login, site, city, area, package, nas, make_customer):
    make_customer(static_ip="100.64.0.9")
    client = login("Operator")
    bad = _form(city, area, package, nas, **{"c-type": "Corporate", "c-maps_link": "", "c-cnic": "123",
                                             "s-static_ip": "100.64.0.9"})
    response = client.post(reverse("customers:create"), bad)
    assert response.status_code == 200
    for field in ("ntn", "latitude", "cnic"):
        assert field in response.context["cform"].errors
    assert "static_ip" in response.context["sform"].errors
    assert Customer.objects.count() == 1


@pytest.mark.django_db
def test_duplicate_cnic_form_requires_confirmation(login, site, city, area, package, nas, make_customer):
    make_customer(cnic="33100-7654321-2")
    client = login("Operator")
    response = client.post(reverse("customers:create"), _form(city, area, package, nas))
    assert response.status_code == 200 and response.context["duplicates"]
    assert b"Same person, second connection" in response.content
    confirmed = _form(city, area, package, nas, **{"c-confirm_second_connection": "on"})
    response = client.post(reverse("customers:create"), confirmed)
    assert response.status_code == 302 and Customer.objects.count() == 2


@pytest.mark.django_db
def test_edit_keeps_password_when_blank(login, make_customer, city, area, nas):
    customer = make_customer()
    client = login("Operator")
    data = {**_form(city, area, customer.service.package, nas), "c-cnic": customer.cnic, "s-pppoe_password": ""}
    del data["s-package"]
    response = client.post(reverse("customers:edit", args=[customer.pk]), data)
    assert response.status_code == 302
    service = Service.objects.get()
    assert service.pppoe_password == "Abc23456" and service.customer.name == "Sara Ahmed"
    assert service.customer.versions.count() == 2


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
    response = client.post(reverse("customers:package_edit", args=[package.pk]),
                           {"name": package.name, "download_mbps": 15, "upload_mbps": 15, "price": "2500",
                            "is_active": "on"})
    assert response.status_code == 302
    assert _rate(customer) == "15M/15M"
    assert AuditLog.objects.filter(action="package.update").exists()
