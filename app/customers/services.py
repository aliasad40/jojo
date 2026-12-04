"""Customer and service changes. Each one saves, snapshots (Annex-B) and syncs RADIUS in one transaction."""

import secrets

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.audit import audit
from core.counters import next_number
from core.models import SiteSettings
from customers.models import NTN_NOT_APPLICABLE, Customer, CustomerVersion, Service
from radius.services import sync_service

# Service fields the edit form (ServiceForm, editing=True) changes. status/expires_at/package belong to
# billing and the actions; a full save would write back values read before a concurrent change.
SERVICE_EDIT_FIELDS = ["pppoe_password", "mac_binding", "static_ip"]

# No look-alike characters: 0/O/o, 1/l/I/i.
SAFE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"


def generate_password(length=8):
    return "".join(secrets.choice(SAFE_CHARS) for _ in range(length))


def same_cnic(cnic, exclude_pk=None):
    return Customer.registered.filter(cnic=cnic).exclude(pk=exclude_pk)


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


def _static_ip_clash(exc, service):
    """Turn a concurrent duplicate static IP (unique index) into a form error; re-raise anything else.
    Called after the atomic block rolled back, so the connection is usable for the check."""
    if service.static_ip and Service.objects.filter(static_ip=service.static_ip).exclude(pk=service.pk).exists():
        raise ValidationError({"static_ip": "This static IP is already assigned to another service."}) from exc
    raise exc


def _apply_type_rules(customer):
    if customer.type == Customer.TYPE_RESIDENTIAL:
        customer.ntn = NTN_NOT_APPLICABLE
    elif not customer.ntn or customer.ntn == NTN_NOT_APPLICABLE:
        raise ValidationError({"ntn": "NTN is required for Corporate customers."})


def create_customer(customer, service, user, *, request=None, confirm_duplicate=False):
    """Save a new customer and its (disabled) service. `customer` is unsaved or a draft; `service` is unsaved.

    The Customer ID and PPPoE username are taken here, inside the transaction, so abandoned drafts and
    refused creates leave no gap in the per-city counter.
    """
    _apply_type_rules(customer)
    try:
        with transaction.atomic():
            _check_cnic(customer, confirm_duplicate, user, request)
            number = next_number(f"customer-{customer.city.code}")
            customer.customer_id = f"{customer.city.code}-{number:04d}"
            customer.status = Customer.STATUS_ACTIVE
            customer.draft_data = {}
            customer.created_at = timezone.now()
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
    except IntegrityError as exc:
        _static_ip_clash(exc, service)
    return customer


def create_from_draft(draft, service, user, *, request=None):
    """Turn a wizard draft into a customer. Locks the draft so a double submit cannot create it twice."""
    with transaction.atomic():
        if not Customer.objects.select_for_update().filter(pk=draft.pk, status=Customer.STATUS_DRAFT).exists():
            raise ValidationError("This draft was already created.")
        return create_customer(draft, service, user, request=request,
                               confirm_duplicate=bool(draft.draft_data.get("confirm_duplicate")))


def state(customer, service):
    """Audit view of a customer and its service (the password key is masked by audit())."""
    return {
        **customer.annex_b_snapshot(),
        "pppoe_password": service.pppoe_password,
        "mac_binding": service.mac_binding,
        "static_ip": service.static_ip and str(service.static_ip),
        "nas": service.nas_id,
        "cnic_front": customer.cnic_front.name,
        "cnic_back": customer.cnic_back.name,
    }


def update_customer(customer, service, user, before, *, request=None, confirm_duplicate=False):
    """Save edits. `before` = state() read before the form touched the instances.

    A new Annex-B version is written when any Annex-B field changed.
    """
    _apply_type_rules(customer)
    try:
        with transaction.atomic():
            if before["cnic"] != customer.cnic:
                _check_cnic(customer, confirm_duplicate, user, request)
            customer.save()
            service.save(update_fields=SERVICE_EDIT_FIELDS)
            service.refresh_from_db(fields=["status", "expires_at", "package"])  # RADIUS gets the current state
            current = customer.versions.filter(valid_to__isnull=True).first()
            if current is None or current.snapshot != customer.annex_b_snapshot():
                CustomerVersion.record(customer, user)
            sync_service(service)
            audit(request, "customer.update", obj=customer, user=user, before=before, after=state(customer, service))
    except IntegrityError as exc:
        _static_ip_clash(exc, service)
    return customer


def fill_district(district, user, *, request=None):
    """Give customers that have no district yet (made before districts existed) this one. Returns the count."""
    count = 0
    with transaction.atomic():
        for customer in Customer.objects.filter(district__isnull=True).select_related("area", "city"):
            customer.district = district
            customer.save(update_fields=["district"])
            if customer.status != Customer.STATUS_DRAFT:
                CustomerVersion.record(customer, user)
            count += 1
        if count:
            audit(request, "customer.fill_district", user=user, after={"district": district.name, "customers": count})
    return count
