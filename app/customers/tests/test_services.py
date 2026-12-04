from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import AuditLog
from customers.models import NTN_NOT_APPLICABLE, Area, City, Customer, CustomerVersion
from customers.services import SAFE_CHARS, generate_password, state, update_customer
from radius.models import RadCheck


def test_generated_password_has_no_look_alikes():
    for _ in range(200):
        password = generate_password()
        assert len(password) == 8 and set(password) <= set(SAFE_CHARS)
    assert not set("0Oo1lIi") & set(SAFE_CHARS)


@pytest.mark.django_db
def test_ids_and_usernames_are_per_city(make_customer):
    lhr = City.objects.create(code="LHR", name="Lahore")
    lhr_area = Area.objects.create(city=lhr, name="Gulberg")
    a = make_customer()
    b = make_customer(cnic="35202-7654321-1")
    c = make_customer(cnic="35202-1111111-1", city_=lhr, area_=lhr_area)
    assert [a.customer_id, b.customer_id, c.customer_id] == ["FSD-0001", "FSD-0002", "LHR-0001"]
    assert [a.service.pppoe_username, c.service.pppoe_username] == ["xyz.fsd.0001", "xyz.lhr.0001"]
    assert a.service.status == "disabled"
    # Disabled until activation: RADIUS rejects the login.
    assert RadCheck.objects.filter(username="xyz.fsd.0001", attribute="Auth-Type", value="Reject").exists()


@pytest.mark.django_db
def test_numbers_stay_gapless_when_create_fails(make_customer):
    make_customer(static_ip="100.64.0.5")
    with pytest.raises(ValidationError):  # concurrent-save IntegrityError becomes a form error
        make_customer(cnic="35202-7654321-1", static_ip="100.64.0.5")  # duplicate static IP
    assert make_customer(cnic="35202-2222222-1").customer_id == "FSD-0002"


@pytest.mark.django_db
def test_type_rules(make_customer, city, area, package, nas):
    customer = make_customer()
    assert customer.ntn == NTN_NOT_APPLICABLE
    customer.type, customer.ntn = Customer.TYPE_CORPORATE, NTN_NOT_APPLICABLE
    with pytest.raises(ValidationError):
        update_customer(customer, customer.service, None, state(customer, customer.service))


@pytest.mark.django_db
def test_duplicate_cnic_needs_confirmation(make_customer):
    first = make_customer()
    with pytest.raises(ValidationError) as err:
        make_customer()
    assert first.customer_id in str(err.value)
    assert Customer.objects.count() == 1
    second = make_customer(confirm=True)
    assert second.customer_id == "FSD-0002"  # the refused attempt used no number
    row = AuditLog.objects.get(action="customer.second_connection_confirmed")
    assert row.after["existing"] == ["FSD-0001"]


@pytest.mark.django_db
def test_versions_on_create_and_edit(make_customer, make_user):
    user = make_user("Operator")
    customer = make_customer(user=user)
    assert customer.versions.count() == 1
    before = state(customer, customer.service)
    customer.name = "Ali Raza"
    update_customer(customer, customer.service, user, before)
    versions = list(customer.versions.order_by("valid_from", "pk"))
    assert len(versions) == 2
    assert versions[0].valid_to is not None and versions[1].valid_to is None
    assert versions[1].snapshot["name"] == "Ali Raza" and versions[1].changed_by == user
    assert AuditLog.objects.filter(action="customer.update", object_id=str(customer.pk)).exists()


@pytest.mark.django_db
def test_service_only_edit_writes_no_version_but_syncs(make_customer):
    customer = make_customer()
    service = customer.service
    before = state(customer, service)
    service.mac_binding = "AA:BB:CC:DD:EE:FF"
    update_customer(customer, service, None, before)
    assert customer.versions.count() == 1
    assert RadCheck.objects.filter(username=service.pppoe_username, attribute="Calling-Station-Id").exists()
    assert AuditLog.objects.get(action="customer.update").before["pppoe_password"] == "***"


@pytest.mark.django_db
def test_version_at_is_half_open(make_customer):
    customer = make_customer()
    t0 = timezone.now() + timedelta(days=1)
    t1 = t0 + timedelta(hours=1)
    CustomerVersion.objects.filter(customer=customer).delete()
    v0 = CustomerVersion.record(customer, at=t0)
    customer.name = "New Name"
    v1 = CustomerVersion.record(customer, at=t1)
    assert CustomerVersion.at(customer.pk, t0 - timedelta(microseconds=1)) is None
    assert CustomerVersion.at(customer.pk, t0) == v0
    assert CustomerVersion.at(customer.pk, t1 - timedelta(microseconds=1)) == v0
    assert CustomerVersion.at(customer.pk, t1) == v1


@pytest.mark.django_db
def test_edit_does_not_write_back_stale_status(make_customer):
    from customers.models import Service

    customer = make_customer()
    service = customer.service  # loaded "at request start": disabled, no expiry
    before = state(customer, service)
    later = timezone.now() + timedelta(days=30)
    Service.objects.filter(pk=service.pk).update(status="active", expires_at=later)  # payment meanwhile
    service.mac_binding = "AA:BB:CC:DD:EE:FF"
    update_customer(customer, service, None, before)
    fresh = Service.objects.get(pk=service.pk)
    assert (fresh.status, fresh.expires_at, fresh.mac_binding) == ("active", later, "AA:BB:CC:DD:EE:FF")
    assert not RadCheck.objects.filter(username=service.pppoe_username, attribute="Auth-Type").exists()


@pytest.mark.django_db
def test_duplicate_static_ip_race_is_a_form_error(make_customer):
    # The form's unique check is skipped here, as when two saves pass it at the same time.
    make_customer(static_ip="10.20.0.5")
    with pytest.raises(ValidationError) as err:
        make_customer(cnic="35202-2222222-1", static_ip="10.20.0.5")
    assert "static_ip" in err.value.error_dict
    other = make_customer(cnic="35202-3333333-1")
    other.service.static_ip = "10.20.0.5"
    with pytest.raises(ValidationError) as err:
        update_customer(other, other.service, None, state(other, other.service))
    assert "static_ip" in err.value.error_dict
    assert Customer.objects.count() == 2
