"""Customer and service changes. Each one saves, snapshots (Annex-B) and syncs RADIUS in one transaction."""

import secrets

from django.core.exceptions import ValidationError
from django.db import transaction

from core.audit import audit
from core.counters import next_number
from core.models import SiteSettings
from customers.models import NTN_NOT_APPLICABLE, Customer, CustomerVersion
from radius.services import sync_service

# No look-alike characters: 0/O/o, 1/l/I/i.
SAFE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"


def generate_password(length=8):
    return "".join(secrets.choice(SAFE_CHARS) for _ in range(length))


def same_cnic(cnic, exclude_pk=None):
    return Customer.objects.filter(cnic=cnic).exclude(pk=exclude_pk)


def _check_cnic(customer, confirmed, user, request):
    others = list(same_cnic(customer.cnic, customer.pk).values_list("customer_id", flat=True))
    if not others:
        return
    if not confirmed:
        raise ValidationError(
            {"cnic": f"CNIC already used by {', '.join(others)}. Confirm 'Same person, second connection'."}
        )
    audit(request, "customer.second_connection_confirmed", user=user, object_type="customers.Customer",
          object_id=customer.customer_id or "", after={"cnic": customer.cnic, "existing": others})


def _apply_type_rules(customer):
    if customer.type == Customer.TYPE_RESIDENTIAL:
        customer.ntn = NTN_NOT_APPLICABLE
    elif not customer.ntn or customer.ntn == NTN_NOT_APPLICABLE:
        raise ValidationError({"ntn": "NTN is required for Corporate customers."})


def create_customer(customer, service, user, *, request=None, confirm_duplicate=False):
    """Save a new customer and its (disabled) service. `customer`/`service` are unsaved instances."""
    _apply_type_rules(customer)
    with transaction.atomic():
        _check_cnic(customer, confirm_duplicate, user, request)
        number = next_number(f"customer-{customer.city.code}")
        customer.customer_id = f"{customer.city.code}-{number:04d}"
        customer.created_by = user
        customer.save()
        service.customer = customer
        service.pppoe_username = f"{SiteSettings.load().short_code}.{customer.city.code.lower()}.{number:04d}"
        service.status = service.STATUS_DISABLED
        service.save()
        CustomerVersion.record(customer, user)
        sync_service(service)
        audit(request, "customer.create", obj=customer, user=user,
              after={**customer.annex_b_snapshot(), "username": service.pppoe_username})
    return customer


def state(customer, service):
    """Audit view of a customer and its service (the password key is masked by audit())."""
    return {
        **customer.annex_b_snapshot(),
        "pppoe_password": service.pppoe_password,
        "mac_binding": service.mac_binding,
        "static_ip": service.static_ip and str(service.static_ip),
        "nas": service.nas_id,
    }


def update_customer(customer, service, user, before, *, request=None, confirm_duplicate=False):
    """Save edits. `before` = state() read before the form touched the instances.

    A new Annex-B version is written when any Annex-B field changed.
    """
    _apply_type_rules(customer)
    with transaction.atomic():
        if before["cnic"] != customer.cnic:
            _check_cnic(customer, confirm_duplicate, user, request)
        customer.save()
        service.save()
        current = customer.versions.filter(valid_to__isnull=True).first()
        if current is None or current.snapshot != customer.annex_b_snapshot():
            CustomerVersion.record(customer, user)
        sync_service(service)
        audit(request, "customer.update", obj=customer, user=user, before=before, after=state(customer, service))
    return customer
