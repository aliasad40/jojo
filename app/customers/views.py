import os
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from billing.models import Payment
from core.audit import audit
from core.models import SiteSettings
from core.roles import ADMIN, COMPLIANCE, OPERATOR, has_role, role_required
from customers.forms import AddressForm, BasicForm, CustomerForm, KycForm, PackageForm, ServiceForm
from customers.models import Area, City, Customer, Package, Service
from customers.services import create_from_draft, generate_password, same_cnic, state, update_customer
from customers.validators import validate_cnic
from radius.models import RadAcct
from radius.services import change_rate, disconnect, sync_service

TAB_LIMIT = 100
KYC_FIELDS = ("cnic_front", "cnic_back")
KYC_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".pdf": "application/pdf"}
LIST_STATUSES = {"active": "Active", "closed": "Closed"}


@role_required(OPERATOR, COMPLIANCE)
def customer_list(request):
    """Registered customers by default; drafts only on the Incomplete tab (status=draft)."""
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    city = request.GET.get("city", "")
    drafts = status == Customer.STATUS_DRAFT
    if drafts:
        customers = Customer.objects.filter(status=Customer.STATUS_DRAFT).select_related("city", "created_by")
        customers = customers.order_by("-pk")
    else:
        customers = Customer.registered.select_related("city", "area", "service", "service__package")
        if status in LIST_STATUSES:
            customers = customers.filter(status=status)
    if city.isdigit():
        customers = customers.filter(city_id=city)
    if q:
        try:
            cnic = validate_cnic(q)  # 13 digits typed without dashes still find the stored CNIC
        except ValidationError:
            cnic = q
        customers = customers.filter(
            Q(customer_id__icontains=q)
            | Q(name__icontains=q)
            | Q(cnic__icontains=cnic)
            | Q(mobile__icontains=q.replace("-", "").replace(" ", ""))
            | Q(service__pppoe_username__icontains=q)
        )
    page = Paginator(customers, 25).get_page(request.GET.get("page"))
    if q and not has_role(request.user, OPERATOR) and not request.GET.get("page"):
        # Compliance staff answer PTA/LEA requests: their look-ups are audited like Annex-A searches.
        audit(request, "compliance.customer_search", after={"q": q, "rows": page.paginator.count})
    params = request.GET.copy()
    params.pop("page", None)
    ctx = {
        "page": page, "q": q, "status": status, "city": city, "drafts": drafts,
        "cities": City.objects.all(), "statuses": LIST_STATUSES, "query": params.urlencode(),
        "total": Customer.registered.count(),
        "draft_count": Customer.objects.filter(status=Customer.STATUS_DRAFT).count(),
        "can_edit": has_role(request.user, OPERATOR),
    }
    return render(request, "customers/list.html", ctx)


@require_GET
@role_required(OPERATOR)
def area_options(request):
    """htmx: <option>s of the chosen city's areas (wizard step 2 and edit form)."""
    city = request.GET.get("city") or request.GET.get("c-city") or ""
    areas = Area.objects.filter(city_id=city) if city.isdigit() else Area.objects.none()
    return render(request, "customers/_area_options.html", {"areas": areas})


@role_required(OPERATOR, COMPLIANCE)
def kyc_file(request, pk, side):
    """CNIC picture, private: stored outside /media/branding/ and served only here. Every view is audited."""
    if side not in ("front", "back"):
        raise Http404
    customer = get_object_or_404(Customer, pk=pk)
    stored = getattr(customer, f"cnic_{side}")
    if not stored:
        raise Http404
    ext = os.path.splitext(stored.name)[1].lower()
    try:
        handle = stored.storage.open(stored.name, "rb")
    except FileNotFoundError:
        raise Http404 from None
    audit(request, "customer.kyc_view", obj=customer, after={"side": side})
    # Pictures open inline; a PDF is only checked by its header, so it is downloaded, never rendered in the panel.
    response = FileResponse(handle, content_type=KYC_TYPES.get(ext, "application/octet-stream"),
                            as_attachment=ext == ".pdf", filename=f"cnic-{side}-{customer.pk}{ext}")
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


def _drop_replaced(customer, old):
    """Delete KYC files that a new upload replaced, so no orphaned CNIC copies stay on disk."""
    for name, path in old.items():
        if path and getattr(customer, name).name != path:
            getattr(customer, name).storage.delete(path)


# ---- New-customer wizard. Every step saves the draft; the ID is assigned only on Create. ----

STEPS = ["Basic", "Address", "KYC and service", "Review"]


def _resume_step(draft):
    """First step that still needs input (steps cannot be skipped)."""
    if draft.pk is None:
        return 1
    if draft.city_id is None:
        return 2
    if not draft.draft_data.get("service") or not (draft.cnic_front and draft.cnic_back):
        return 3
    return 4


def _wizard(request, draft, step, ctx):
    ctx.update({
        "draft": draft, "step": step, "steps": STEPS, "reached": _resume_step(draft),
        "progress": step * 100 // len(STEPS), "step_template": f"customers/wizard_step{step}.html",
    })
    return render(request, "customers/wizard.html", ctx)


def _next(request, draft, step):
    audit(request, "customer.draft_save", obj=draft, after={"step": step, "draft": draft.reference})
    return redirect("customers:draft_step", pk=draft.pk, step=step + 1)


def _step_basic(request, draft):
    form = BasicForm(request.POST or None, instance=draft,
                     initial={"confirm_second_connection": draft.draft_data.get("confirm_duplicate", False)})
    valid = request.method == "POST" and form.is_valid()
    cnic = getattr(form, "cleaned_data", {}).get("cnic")
    duplicates = list(same_cnic(cnic, draft.pk)) if cnic else []
    if valid:
        confirmed = form.cleaned_data["confirm_second_connection"]
        if duplicates and not confirmed:
            others = ", ".join(d.customer_id for d in duplicates)
            form.add_error("cnic", f"CNIC already used by {others}. Confirm 'Same person, second connection'.")
        else:
            draft = form.save(commit=False)
            draft.status = Customer.STATUS_DRAFT
            draft.created_by = draft.created_by or request.user
            draft.draft_data = {**draft.draft_data, "confirm_duplicate": bool(duplicates and confirmed)}
            draft.save()
            return _next(request, draft, 1)
    return _wizard(request, draft, 1, {"form": form, "duplicates": duplicates})


def _step_address(request, draft):
    form = AddressForm(request.POST or None, instance=draft)
    if request.method == "POST" and form.is_valid():
        return _next(request, form.save(), 2)
    return _wizard(request, draft, 2, {"form": form})


def _step_service(request, draft):
    saved = draft.draft_data.get("service")
    sform = ServiceForm(request.POST or None, initial=saved or {"pppoe_password": generate_password()})
    old = {name: getattr(draft, name).name for name in KYC_FIELDS}
    kform = KycForm(request.POST or None, request.FILES or None, instance=draft)
    if request.method == "POST" and sform.is_valid() & kform.is_valid():  # bitwise: show every error
        draft = kform.save(commit=False)
        draft.draft_data = {**draft.draft_data, "service": sform.draft_data()}
        draft.save()
        _drop_replaced(draft, old)
        return _next(request, draft, 3)
    return _wizard(request, draft, 3, {"sform": sform, "kform": kform})


def _step_review(request, draft):
    # Re-validated on every visit: the package, router or static IP may have changed since step 3.
    sform = ServiceForm(data=draft.draft_data["service"])
    errors = [] if sform.is_valid() else [f"{sform[f].label}: {' '.join(e)}" for f, e in sform.errors.items()]
    if request.method == "POST" and not errors:
        activate = request.POST.get("action") == "activate"
        try:
            if activate:  # check the amounts before anything is created
                _amount(request.POST.get("installation_fee"))
                _amount(request.POST.get("security_deposit"))
            customer = create_from_draft(draft, sform.save(commit=False), request.user, request=request)
        except ValidationError as exc:
            errors = exc.messages
        else:
            service = customer.service
            messages.success(request, f"Customer {customer.customer_id} created ({service.pppoe_username}).")
            if activate:
                try:
                    level, text = _activate(request, service)
                except ValidationError as exc:
                    messages.error(request, "Not activated: " + " ".join(exc.messages))
                else:
                    messages.add_message(request, level, text)
            return redirect("customers:profile", pk=customer.pk)
    service = getattr(sform, "cleaned_data", {}) if not sform.errors else {}
    return _wizard(request, draft, 4, {"errors": errors, "service": service})


WIZARD_STEPS = {1: _step_basic, 2: _step_address, 3: _step_service, 4: _step_review}


@role_required(OPERATOR)
def customer_create(request):
    """Step 1 of a new customer; the draft row is created when step 1 is saved."""
    return _step_basic(request, Customer(status=Customer.STATUS_DRAFT))


@role_required(OPERATOR)
def draft_step(request, pk, step):
    customer = get_object_or_404(Customer, pk=pk)
    if not customer.is_draft:
        return redirect("customers:profile", pk=pk)
    if step not in WIZARD_STEPS:
        raise Http404
    reached = _resume_step(customer)
    if step > reached:
        return redirect("customers:draft_step", pk=pk, step=reached)
    return WIZARD_STEPS[step](request, customer)


@role_required(OPERATOR)
def draft_resume(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    if not customer.is_draft:
        return redirect("customers:profile", pk=pk)
    return redirect("customers:draft_step", pk=pk, step=_resume_step(customer))


@require_POST
@role_required(OPERATOR)
def draft_discard(request, pk):
    """Delete an unfinished draft and its CNIC pictures (no Customer ID was given, so no counter gap)."""
    customer = get_object_or_404(Customer, pk=pk, status=Customer.STATUS_DRAFT)
    files = [getattr(customer, f) for f in KYC_FIELDS if getattr(customer, f)]
    reference = customer.reference
    with transaction.atomic():
        audit(request, "customer.draft_discard", obj=customer, before={"name": customer.name, "cnic": customer.cnic})
        customer.delete()
        transaction.on_commit(lambda: [f.storage.delete(f.name) for f in files])
    messages.success(request, f"{reference} discarded.")
    return redirect(f"{reverse('customers:list')}?status=draft")


@role_required(OPERATOR)
def customer_edit(request, pk):
    customer = get_object_or_404(Customer.objects.select_related("service"), pk=pk)
    if customer.is_draft:
        return redirect("customers:draft_resume", pk=pk)
    service = customer.service
    before = state(customer, service)
    old = {name: getattr(customer, name).name for name in KYC_FIELDS}
    cform = CustomerForm(request.POST or None, instance=customer, prefix="c")
    sform = ServiceForm(request.POST or None, instance=service, prefix="s", editing=True)
    kform = KycForm(request.POST or None, request.FILES or None, instance=customer, prefix="k", required=False)
    if request.method == "POST" and cform.is_valid() & sform.is_valid() & kform.is_valid():
        try:
            update_customer(cform.save(commit=False), sform.save(commit=False), request.user, before,
                            request=request, confirm_duplicate=cform.cleaned_data["confirm_second_connection"])
        except ValidationError as exc:
            (sform if "static_ip" in getattr(exc, "error_dict", {}) else cform).add_error(None, exc)
        else:
            _drop_replaced(customer, old)
            messages.success(request, f"Customer {customer.customer_id} saved.")
            return redirect("customers:profile", pk=customer.pk)
    cnic = getattr(cform, "cleaned_data", {}).get("cnic")
    duplicates = list(same_cnic(cnic, customer.pk)) if cnic and "cnic" in cform.errors else []
    ctx = {"cform": cform, "sform": sform, "kform": kform, "duplicates": duplicates, "customer": customer}
    return render(request, "customers/form.html", ctx)


@role_required(OPERATOR, COMPLIANCE)
def customer_profile(request, pk):
    customer = get_object_or_404(Customer.objects.select_related("city", "area"), pk=pk)
    if customer.is_draft:
        return redirect("customers:draft_resume", pk=pk)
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
        "can_compliance": has_role(request.user, COMPLIANCE),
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
    if service.expires_at and service.expires_at <= timezone.now():
        _set_status(service, Service.STATUS_EXPIRED)
        return messages.WARNING, "The period ran out during the suspension: service is now expired. Use Reactivate."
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
    from billing.services import reprice_renewal

    with transaction.atomic():
        service.package = package
        service.save(update_fields=["package"])
        invoice = reprice_renewal(service, request.user, request=request)  # next period at the new price
        sync_service(service)
    done = f"Package changed to {package.name}." + (f" Renewal re-issued as {invoice.number}." if invoice else "")
    return _pushed(change_rate(service), done)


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
    from billing.services import PACKAGE_KINDS, void_invoice

    with transaction.atomic():
        service.customer.status = "closed"
        service.customer.save(update_fields=["status"])
        _set_status(service, Service.STATUS_DISABLED)
        # A period that has not started is never delivered: drop its bill so it leaves outstanding/aging.
        future = service.invoices.filter(kind__in=PACKAGE_KINDS, status="unpaid", period_from__gte=timezone.now())
        for invoice in future:
            void_invoice(invoice, "Account closed before the period started", request.user, request=request)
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


@require_POST
@role_required(ADMIN)
def customer_reopen(request, pk):
    """Undo Close. The service gets back only what was paid for: a period still running, else Expired/Activate."""
    service = get_object_or_404(Service.objects.select_related("customer", "package", "nas"), customer_id=pk)
    before = _service_state(service)
    with transaction.atomic():
        service = Service.objects.select_for_update().select_related("customer", "package", "nas").get(pk=service.pk)
        if service.customer.status != "closed":
            messages.error(request, "This account is not closed.")
            return redirect("customers:profile", pk=pk)
        service.customer.status = Customer.STATUS_ACTIVE
        service.customer.save(update_fields=["status"])
        if service.activated_at is None:
            status = Service.STATUS_DISABLED  # never activated: the normal Activate button (and invoice) follows
        elif service.expires_at and service.expires_at > timezone.now():
            status = Service.STATUS_ACTIVE  # that period was billed already
        else:
            status = Service.STATUS_EXPIRED  # Reactivate bills a new period
        service.status = status
        service.save(update_fields=["status"])
        sync_service(service)
        audit(request, "customer.reopen", obj=service, before=before, after=_service_state(service))
    messages.success(request, f"Account reopened. Service is {service.get_status_display().lower()}.")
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


# ---- PTA standard contract (print and PDF) ----


def _contract(request, pk, for_pdf=False):
    customer = get_object_or_404(Customer.objects.select_related("city"), pk=pk)
    if customer.is_draft:  # only registered customers sign a contract
        raise Http404
    site = SiteSettings.load()
    city = customer.city or site.city
    html = render_to_string("customers/contract.html", {
        "customer": customer, "site": site, "place": city.name if city else "", "date": timezone.localdate(),
        "term": site.contract_term_months, "for_pdf": for_pdf})
    return customer, html


@role_required(OPERATOR)
def contract_print(request, pk):
    customer, html = _contract(request, pk)
    audit(request, "customer.contract_print", obj=customer)
    return HttpResponse(html)


@role_required(OPERATOR)
def contract_pdf(request, pk):
    customer, html = _contract(request, pk, for_pdf=True)
    try:
        from weasyprint import HTML  # lazy: needs Pango, which only the Linux server has

        data = HTML(string=html).write_pdf()
    except (ImportError, OSError):
        messages.error(request, "PDF engine (WeasyPrint/Pango) is not available on this server; use Print.")
        return redirect("customers:profile", pk=pk)
    audit(request, "customer.contract_pdf", obj=customer)
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="contract-{customer.customer_id}.pdf"'
    return response
