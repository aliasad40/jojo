from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from billing.models import Payment
from core.audit import audit
from core.roles import ADMIN, COMPLIANCE, OPERATOR, has_role, role_required
from customers.forms import CustomerForm, PackageForm, ServiceForm
from customers.models import Customer, Package, Service
from customers.services import create_customer, generate_password, same_cnic, state, update_customer
from radius.models import RadAcct
from radius.services import change_rate, disconnect, sync_service

TAB_LIMIT = 100


@role_required(OPERATOR, COMPLIANCE)
def customer_list(request):
    q = request.GET.get("q", "").strip()
    customers = Customer.objects.select_related("city", "area", "service", "service__package")
    if q:
        customers = customers.filter(
            Q(customer_id__icontains=q)
            | Q(name__icontains=q)
            | Q(cnic__icontains=q)
            | Q(mobile__icontains=q)
            | Q(service__pppoe_username__icontains=q)
        )
    page = Paginator(customers, 25).get_page(request.GET.get("page"))
    return render(request, "customers/list.html", {"page": page, "q": q, "can_edit": has_role(request.user, OPERATOR)})


def _duplicates(cform):
    """Customers sharing the submitted CNIC, listed when the duplicate check refused it."""
    if not cform.is_bound or "cnic" not in cform.errors:
        return []
    return list(same_cnic(cform.data.get(cform.add_prefix("cnic"), ""), cform.instance.pk))


def _save_form(cform, sform, save):
    """Validate both forms and run `save`; service-level ValidationErrors land on the customer form."""
    valid = cform.is_valid() & sform.is_valid()  # bitwise: validate both forms to show every error
    if not valid:
        return None
    try:
        return save(
            cform.save(commit=False),
            sform.save(commit=False),
            confirm_duplicate=cform.cleaned_data["confirm_second_connection"],
        )
    except ValidationError as exc:
        cform.add_error(None, exc)
        return None


@role_required(OPERATOR)
def customer_create(request):
    cform = CustomerForm(request.POST or None, prefix="c")
    sform = ServiceForm(request.POST or None, prefix="s", initial={"pppoe_password": generate_password()})
    if request.method == "POST":
        customer = _save_form(
            cform, sform, lambda c, s, **kw: create_customer(c, s, request.user, request=request, **kw)
        )
        if customer:
            messages.success(request, f"Customer {customer.customer_id} created ({customer.service.pppoe_username}).")
            return redirect("customers:profile", pk=customer.pk)
    ctx = {"cform": cform, "sform": sform, "duplicates": _duplicates(cform), "title": "Add customer"}
    return render(request, "customers/form.html", ctx)


@role_required(OPERATOR)
def customer_edit(request, pk):
    customer = get_object_or_404(Customer.objects.select_related("service"), pk=pk)
    service = customer.service
    before = state(customer, service)
    cform = CustomerForm(request.POST or None, instance=customer, prefix="c")
    sform = ServiceForm(request.POST or None, instance=service, prefix="s", editing=True)
    if request.method == "POST":
        saved = _save_form(
            cform, sform,
            lambda c, s, **kw: update_customer(c, s, request.user, before, request=request, **kw),
        )
        if saved:
            messages.success(request, f"Customer {customer.customer_id} saved.")
            return redirect("customers:profile", pk=customer.pk)
    ctx = {"cform": cform, "sform": sform, "duplicates": _duplicates(cform), "title": f"Edit {customer.customer_id}"}
    return render(request, "customers/form.html", ctx)


@role_required(OPERATOR, COMPLIANCE)
def customer_profile(request, pk):
    customer = get_object_or_404(Customer.objects.select_related("city", "area"), pk=pk)
    service = Service.objects.select_related("package", "nas").get(customer=customer)
    ctx = {
        "customer": customer,
        "service": service,
        "invoices": customer.invoices.all()[:TAB_LIMIT],
        "payments": Payment.objects.filter(invoice__customer=customer).select_related("invoice")[:TAB_LIMIT],
        "sessions": RadAcct.objects.filter(username=service.pppoe_username).order_by("-acctstarttime")[:TAB_LIMIT],
        "tickets": customer.tickets.all()[:TAB_LIMIT],
        "versions": customer.versions.select_related("changed_by"),
        "packages": Package.objects.filter(is_active=True).exclude(pk=service.package_id),
        "can_edit": has_role(request.user, OPERATOR),
    }
    return render(request, "customers/profile.html", ctx)


# ---- Actions (POST). Each returns (message level, text) or raises ValidationError. ----


def _amount(value):
    try:
        amount = Decimal(value or "0").quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValidationError("Amounts must be numbers.") from None
    if amount < 0:
        raise ValidationError("Amounts cannot be negative.")
    return amount


def _require(condition, message):
    if not condition:
        raise ValidationError(message)


def _set_status(service, status):
    with transaction.atomic():
        # Lock and re-check: expire_service may have changed the status since the page loaded.
        current = Service.objects.select_for_update().only("status").get(pk=service.pk).status
        _require(current == service.status, "The service changed meanwhile. Reload the page and try again.")
        service.status = status
        service.save(update_fields=["status"])
        sync_service(service)


def _pushed(ok, done):
    return (messages.SUCCESS, done) if ok else (messages.WARNING, f"{done} The router did not confirm the change.")


def _activate(request, service):
    from billing.services import activate_service

    _require(service.activated_at is None, "Service is already activated.")
    extra = []
    for field, code, description in (("installation_fee", "INST", "Installation fee"),
                                     ("security_deposit", "DEP", "Security deposit")):
        amount = _amount(request.POST.get(field))
        if amount:
            extra.append((code, description, amount))
    with transaction.atomic():
        invoice = activate_service(service, request.user, extra_lines=extra)
        service.refresh_from_db()
        sync_service(service)
    return messages.SUCCESS, f"Service activated. Invoice {invoice.number}."


def _suspend(request, service):
    _require(service.status == Service.STATUS_ACTIVE, "Only an active service can be suspended.")
    _set_status(service, Service.STATUS_SUSPENDED)
    return _pushed(disconnect(service), "Service suspended.")


def _resume(request, service):
    _require(service.status == Service.STATUS_SUSPENDED, "Only a suspended service can be resumed.")
    _set_status(service, Service.STATUS_ACTIVE)
    return messages.SUCCESS, "Service resumed."


def _reactivate(request, service):
    from billing.services import reactivate_service

    _require(service.status == Service.STATUS_EXPIRED, "Only an expired service can be reactivated.")
    with transaction.atomic():
        invoice = reactivate_service(service, request.user)
        service.refresh_from_db()
        sync_service(service)
    return messages.SUCCESS, f"Service reactivated. Invoice {invoice.number}."


def _change_package(request, service):
    package = Package.objects.filter(pk=request.POST.get("package"), is_active=True).first()
    _require(package is not None, "Choose an active package.")
    _require(package.pk != service.package_id, "That is already the current package.")
    with transaction.atomic():
        service.package = package
        service.save(update_fields=["package"])
        sync_service(service)
    return _pushed(change_rate(service), f"Package changed to {package.name}.")


def _reset_mac(request, service):
    _require(service.mac_binding, "No MAC binding to reset.")
    with transaction.atomic():
        service.mac_binding = ""
        service.save(update_fields=["mac_binding"])
        sync_service(service)
    return _pushed(disconnect(service), "MAC binding cleared.")


def _disconnect(request, service):
    return _pushed(disconnect(service), "Disconnect sent.")


def _close(request, service):
    with transaction.atomic():
        service.customer.status = "closed"
        service.customer.save(update_fields=["status"])
        _set_status(service, Service.STATUS_DISABLED)
    return _pushed(disconnect(service), "Account closed.")


ACTIONS = {
    "activate": _activate,
    "suspend": _suspend,
    "resume": _resume,
    "reactivate": _reactivate,
    "change-package": _change_package,
    "reset-mac": _reset_mac,
    "disconnect": _disconnect,
    "close": _close,
}


def _service_state(service):
    return {"status": service.status, "package": service.package_id, "mac_binding": service.mac_binding,
            "expires_at": service.expires_at and service.expires_at.isoformat()}


@require_POST
@role_required(OPERATOR)
def customer_action(request, pk, action):
    handler = ACTIONS.get(action)
    if handler is None:
        raise Http404
    service = get_object_or_404(Service.objects.select_related("customer", "package", "nas"), customer_id=pk)
    if service.customer.status == "closed":
        messages.error(request, "This account is closed.")
        return redirect("customers:profile", pk=pk)
    before = _service_state(service)
    try:
        level, text = handler(request, service)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        audit(request, f"service.{action}", obj=service, before=before, after=_service_state(service))
        messages.add_message(request, level, text)
    return redirect("customers:profile", pk=pk)


# ---- Packages (Admin) ----


@role_required(ADMIN)
def package_list(request):
    return render(request, "customers/packages.html", {"packages": Package.objects.all()})


@role_required(ADMIN)
def package_edit(request, pk=None):
    package = get_object_or_404(Package, pk=pk) if pk else Package()
    before = {"name": package.name, "rate_limit": package.rate_limit, "price": str(package.price)} if pk else None
    form = PackageForm(request.POST or None, instance=package)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            package = form.save()
            # New speed reaches RADIUS now and live sessions at their next login.
            for service in Service.objects.filter(package=package).select_related("package"):
                sync_service(service)
            audit(request, "package.update" if pk else "package.create", obj=package, before=before,
                  after={"name": package.name, "rate_limit": package.rate_limit, "price": str(package.price)})
        messages.success(request, f"Package {package.name} saved.")
        return redirect("customers:packages")
    return render(request, "customers/package_form.html", {"form": form, "package": package})
