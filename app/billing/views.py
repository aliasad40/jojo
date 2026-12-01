from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from billing import pdf, reports, services
from billing.forms import (
    CustomerPickForm,
    InvoiceFilterForm,
    LineFormSet,
    PaymentFilterForm,
    PaymentForm,
)
from billing.models import ZERO, Invoice, Payment
from core.audit import audit
from core.roles import OPERATOR, role_required
from customers.models import Service

PAGE_SIZE = 50


def _error(request, exc):
    messages.error(request, " ".join(exc.messages))


@role_required(OPERATOR)
def invoices(request):
    form = InvoiceFilterForm(request.GET or None)
    qs = Invoice.objects.select_related("customer", "service")
    if form.is_valid():
        f = form.cleaned_data
        if f["q"]:
            qs = qs.filter(
                Q(number__icontains=f["q"])
                | Q(customer__name__icontains=f["q"])
                | Q(customer__customer_id__icontains=f["q"])
                | Q(service__pppoe_username__icontains=f["q"])
            )
        if f["status"]:
            qs = qs.filter(status=f["status"])
        if f["customer"]:
            qs = qs.filter(customer__customer_id__iexact=f["customer"].strip())
        if f["date_from"]:
            qs = qs.filter(issue_date__gte=f["date_from"])
        if f["date_to"]:
            qs = qs.filter(issue_date__lte=f["date_to"])
        if f["kind"]:
            qs = qs.filter(kind=f["kind"])
        today = timezone.localdate()
        if f["overdue"]:
            qs = qs.filter(status__in=reports.OPEN, due_date__lt=today)
        if f["aging"]:
            qs = qs.filter(reports.aging_q(f["aging"], today))
    page = Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "billing/invoices.html", {"form": form, "page": page, "filtered": bool(request.GET)})


@role_required(OPERATOR)
def finance(request):
    today = timezone.localdate()
    return render(
        request,
        "billing/finance.html",
        {
            "today": today,
            "kpi": reports.finance_summary(today),
            "aging": reports.aging(today),
            "by_method": reports.collections_by_method(today),
            "expiring": reports.expiring_services(),
            "recent": Payment.objects.select_related("invoice__customer", "received_by")[:10],
        },
    )


@role_required(OPERATOR)
def invoice_detail(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related("customer", "service"), pk=pk)
    return render(
        request,
        "billing/invoice_detail.html",
        {
            "invoice": invoice,
            "lines": invoice.lines.select_related("item_type"),
            "payments": invoice.payments.select_related("received_by"),
            "pay_form": PaymentForm(initial={"amount": invoice.balance}),
        },
    )


@role_required(OPERATOR)
def invoice_create(request):
    pick = CustomerPickForm(request.POST or None, initial={"customer": request.GET.get("customer", "")})
    lines = LineFormSet(request.POST or None)
    if request.method == "POST" and pick.is_valid() and lines.is_valid():
        customer = pick.cleaned_data["customer"]
        rows = [
            (f["item_type"].code, f["description"], f["unit_price"], f["qty"])
            for f in (form.cleaned_data for form in lines)
            if f
        ]
        try:
            invoice = services.create_invoice(
                customer,
                rows,
                Invoice.KIND_MANUAL,
                service=Service.objects.filter(customer=customer).first(),
                user=request.user,
                request=request,
            )
        except ValidationError as exc:
            _error(request, exc)
        else:
            messages.success(request, f"Invoice {invoice.number} created.")
            return redirect("billing:invoice_detail", pk=invoice.pk)
    return render(request, "billing/invoice_form.html", {"pick": pick, "lines": lines})


@require_POST
@role_required(OPERATOR)
def invoice_pay(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    form = PaymentForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Check the payment amount and method.")
        return redirect("billing:invoice_detail", pk=pk)
    f = form.cleaned_data
    try:
        services.record_payment(invoice, f["amount"], f["method"], f["reference"], request.user, request=request)
    except ValidationError as exc:
        _error(request, exc)
    else:
        messages.success(request, f"Payment of {f['amount']} recorded.")
    return redirect("billing:invoice_detail", pk=pk)


@require_POST
@role_required(OPERATOR)
def invoice_void(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    try:
        services.void_invoice(invoice, request.POST.get("reason", ""), request.user, request=request)
    except ValidationError as exc:
        _error(request, exc)
    else:
        messages.success(request, f"Invoice {invoice.number} voided.")
    return redirect("billing:invoice_detail", pk=pk)


@role_required(OPERATOR)
def invoice_print(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related("customer", "service"), pk=pk)
    return HttpResponse(pdf.render_invoice_html(invoice))


@role_required(OPERATOR)
def invoice_pdf(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related("customer", "service"), pk=pk)
    try:
        data = pdf.render_invoice_pdf(invoice)
    except (ImportError, OSError):
        messages.error(request, "PDF engine (WeasyPrint/Pango) is not available on this server; use Print.")
        return redirect("billing:invoice_detail", pk=pk)
    audit(request, "invoice.pdf", obj=invoice)
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{invoice.number}.pdf"'
    return response


@role_required(OPERATOR)
def payments(request):
    form = PaymentFilterForm(request.GET or None)
    qs = Payment.objects.select_related("invoice__customer", "received_by")
    if form.is_valid():
        f = form.cleaned_data
        if f["method"]:
            qs = qs.filter(method=f["method"])
        if f["date_from"]:
            qs = qs.filter(received_on__date__gte=f["date_from"])
        if f["date_to"]:
            qs = qs.filter(received_on__date__lte=f["date_to"])
    page = Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "billing/payments.html", {"form": form, "page": page})


@role_required(OPERATOR)
def cash_summary(request):
    try:
        day = parse_date(request.GET.get("date") or "") or timezone.localdate()
    except ValueError:
        day = timezone.localdate()
    qs = Payment.objects.filter(received_on__date=day)  # __date uses Asia/Karachi
    labels = dict(Payment.METHODS)
    by_method = qs.values("method").annotate(total=Sum("amount"), count=Count("id")).order_by("method")
    return render(
        request,
        "billing/cash_summary.html",
        {
            "day": day,
            "by_method": [{**row, "label": labels.get(row["method"], row["method"])} for row in by_method],
            "by_user": qs.values("received_by__username")
            .annotate(total=Sum("amount"), count=Count("id"))
            .order_by("received_by__username"),
            "total": qs.aggregate(s=Sum("amount"))["s"] or ZERO,
            "count": qs.count(),
        },
    )
