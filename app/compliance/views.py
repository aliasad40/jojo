import json
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from core.audit import audit
from core.models import SiteSettings
from core.roles import COMPLIANCE, role_required
from customers.models import ANNEX_B_COLUMNS, Customer, Service
from radius.models import RadAcct

from . import annexa, inspection
from .annexa import ANNEX_A_COLUMNS, LATEST_LIMIT, LATEST_WINDOW, MAX_WINDOW, NOT_FOUND, ComplianceError, Filters
from .exports import table_response
from .forms import AnnexBForm, ArchiveForm, ConnectionSearchForm, SessionHistoryForm, export_format
from .models import ArchiveJob, InspectionReport

ROW_LIMITS = {None: 1000, "xlsx": 100_000, "csv": 100_000, "pdf": 5000}
TEMPLATE = "compliance/connection_logs.html"


@role_required(COMPLIANCE)
def home(request):
    return render(request, "compliance/home.html")


@role_required(COMPLIANCE)
@require_http_methods(["GET", "POST"])
def connection_logs(request):
    """Annex-A. GET shows the latest connections (no personal inputs). Filtered searches and exports are POST, so
    CNICs and IPs stay out of URLs and access logs, and a link from another site cannot trigger an export."""
    if request.method == "GET":
        form = ConnectionSearchForm()
        end = timezone.now()
        start, filters, router, identity, sort, fmt = end - LATEST_WINDOW, Filters(), None, None, "desc", None
        limit, action, inputs = LATEST_LIMIT, "compliance.annex_a_latest", {"window": "1h"}
    else:
        form = ConnectionSearchForm(request.POST)
        if not form.is_valid():
            return render(request, TEMPLATE, {"form": form, "limits": ROW_LIMITS, "limit": ROW_LIMITS[None]})
        d = form.cleaned_data
        fmt = export_format(request.POST.get("export"))
        start, end, filters, sort = d["start"], d["end"], d["filters"], d["sort"]
        router, identity = (d["router"].ip if d["router"] else None), form.identity()
        limit = ROW_LIMITS[fmt]
        action = "compliance.annex_a_export" if fmt else "compliance.annex_a_search"
        inputs = {**form.inputs(), "format": fmt or "screen"}
    inputs.update(start=start.isoformat(), end=end.isoformat())
    context = {"form": form, "limits": ROW_LIMITS, "limit": limit, "start": start, "end": end,
               "latest": request.method == "GET", "columns": ANNEX_A_COLUMNS}
    try:
        rows, truncated = annexa.search(filters, start, end, router=router, identity=identity, limit=limit,
                                        newest_first=sort != "asc")
        response = table_response(fmt, "annex-a", "Annex-A", ANNEX_A_COLUMNS, rows) if fmt else None
    except ComplianceError as exc:
        audit(request, "compliance.annex_a_error", after={**inputs, "error": str(exc)})
        messages.error(request, str(exc))
        return render(request, TEMPLATE, context)
    audit(request, action, after={**inputs, "rows": len(rows), "truncated": truncated})
    if response:
        return response
    context.update(truncated=truncated, count=len(rows), rows=[
        (list(zip(ANNEX_A_COLUMNS, row, strict=True)), row.customer_pk, row[9] == NOT_FOUND) for row in rows])
    return render(request, TEMPLATE, context)


@role_required(COMPLIANCE)
def annex_b(request):
    # POST only: an export writes an audit row, so another site must not be able to trigger it with a link.
    form = AnnexBForm(request.POST or None)
    fmt = export_format(request.POST.get("export"))
    if fmt and form.is_valid():
        rows = [[c.annex_b_snapshot()[k] for k, _ in ANNEX_B_COLUMNS] for c in form.queryset()]
        try:
            response = table_response(fmt, "annex-b", "Annex-B", [label for _, label in ANNEX_B_COLUMNS], rows)
        except ComplianceError as exc:
            messages.error(request, str(exc))
        else:
            audit(request, "compliance.annex_b_export", after={**form.inputs(), "format": fmt, "rows": len(rows)})
            return response
    count = matches = None
    if form.is_bound and form.is_valid():
        count = form.queryset().count()
        if form.cleaned_data["q"].strip() or form.cleaned_data["customer"]:  # show who was found, not only a count
            matches = form.queryset().order_by("name")[:50]
            audit(request, "compliance.annex_b_search", after={**form.inputs(), "rows": count})
    return render(request, "compliance/annex_b.html", {"form": form, "count": count, "matches": matches})


@role_required(COMPLIANCE)
def session_history(request):
    form = SessionHistoryForm(request.GET or None)
    page = None
    if form.is_bound and form.is_valid():
        username = form.cleaned_data["username"]
        qs = RadAcct.objects.filter(username=username).order_by("-acctstarttime")
        page = Paginator(qs, 100).get_page(request.GET.get("page"))
        for s in page:
            seconds = s.acctsessiontime
            if seconds is None and s.acctstarttime and s.acctstoptime:
                seconds = int((s.acctstoptime - s.acctstarttime).total_seconds())
            s.duration = timedelta(seconds=seconds) if seconds is not None else None
        audit(request, "compliance.session_history",
              after={"username": username, "rows": qs.count(), "page": page.number})
    users = (Service.objects.order_by("pppoe_username")
             .values_list("pppoe_username", "customer__name", "customer__customer_id"))
    return render(request, "compliance/sessions.html", {"form": form, "page": page, "users": users})


@role_required(COMPLIANCE)
@require_http_methods(["GET", "POST"])
def archive(request):
    form = ArchiveForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        job = ArchiveJob.objects.create(requested_by=request.user, **form.cleaned_data)
        audit(request, "compliance.archive_request", obj=job,
              after={"date_from": str(job.date_from), "date_to": str(job.date_to)})
        messages.success(request, "Archive queued. It is built within a few minutes; refresh this page.")
        return redirect("compliance:archive")
    return render(request, "compliance/archive.html", {"form": form, "jobs": ArchiveJob.objects.all()[:50]})


@role_required(COMPLIANCE)
def archive_download(request, pk):
    job = get_object_or_404(ArchiveJob, pk=pk, status="done")
    root = Path(settings.ICPANEL_ARCHIVE_DIR).resolve()
    path = Path(job.path).resolve() if job.path else None
    if not path or root not in path.parents or not path.is_file():
        raise Http404("Archive file not found")
    audit(request, "compliance.archive_download", obj=job, after={"path": str(path)})
    if settings.DEBUG:  # dev server: no nginx in front
        return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name)
    # nginx sends the file (location /protected-archives/, internal): no gunicorn timeout on multi-GB archives.
    return HttpResponse(headers={"Content-Disposition": f'attachment; filename="{path.name}"',
                                 "X-Accel-Redirect": f"/protected-archives/{path.name}",
                                 "Content-Type": "application/octet-stream"})



REPORT_MAX_BYTES = 512 * 1024
# The inspection report's Annex-B columns (PTA sample order): ANNEX_B_COLUMNS without district and country.
REPORT_ANNEX_B = [k for k, _ in ANNEX_B_COLUMNS if k not in ("district", "country")]


@role_required(COMPLIANCE)
@require_http_methods(["GET", "POST"])
def inspection_report(request):
    """PTA Commencement Inspection Report. GET shows the form; POST (the page's autosave) stores it as JSON."""
    report, _ = InspectionReport.objects.get_or_create(pk=1)
    if request.method == "POST":
        if len(request.body) > REPORT_MAX_BYTES:
            return JsonResponse({"error": "The form is too large to save."}, status=413)
        try:
            data = json.loads(request.body)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return JsonResponse({"error": "Not a saved form."}, status=400)
        report.data, report.updated_by = data, request.user
        report.save()
        tables, done = data.get("tables"), data.get("done")
        audit(request, "compliance.inspection_report_save", obj=report, after={
            "rows": {k: len(v) for k, v in tables.items() if isinstance(v, list)} if isinstance(tables, dict) else {},
            "done": done if isinstance(done, dict) else {}})
        return JsonResponse({"saved": timezone.localtime(report.updated_at).strftime("%d-%m-%Y %H:%M:%S")})
    return render(request, "compliance/inspection_report.html", {
        "report": report, "defaults": _report_defaults(), "tables": inspection.TABLES})


def _report_defaults():
    site = SiteSettings.load()
    return {"company": site.company_name, "district": site.district.name if site.district else "",
            "address": site.address}


@role_required(COMPLIANCE)
@require_http_methods(["GET"])
def inspection_report_pdf(request):
    """The saved report as a PDF (no browser URL/date headers; checklist portrait, Pages 1-5 landscape)."""
    report, _ = InspectionReport.objects.get_or_create(pk=1)
    html = render_to_string("compliance/inspection_report_pdf.html", {
        "pdf": True, "state": inspection.report_state(report.data, _report_defaults())})
    try:
        from weasyprint import HTML  # lazy: needs Pango, which only the Linux server has

        data = HTML(string=html).write_pdf()
    except (ImportError, OSError):
        messages.error(request, "PDF engine (WeasyPrint/Pango) is not available on this server.")
        return redirect("compliance:inspection_report")
    audit(request, "compliance.inspection_report_pdf", obj=report)
    response = HttpResponse(data, content_type="application/pdf")
    name = f"PTA-Inspection-Report-{timezone.localdate():%Y-%m-%d}.pdf"
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


@role_required(COMPLIANCE)
@require_POST
def inspection_report_fill(request):
    """Sample lines for the report's Annex-A/B: the newest connections of the last 24 h from two different
    customers (or two of one customer if only one is found), and those customers' register rows."""
    end = timezone.now()
    start = end - MAX_WINDOW
    try:
        rows, _ = annexa.search(Filters(), start, end, limit=500)
    except ComplianceError as exc:
        return JsonResponse({"error": str(exc)}, status=502)
    known = [row for row in rows if row.customer_pk]
    picked, seen = [], []
    for row in known:
        if row.customer_pk not in seen:
            seen.append(row.customer_pk)
            picked.append(row)
            if len(picked) == 2:
                break
    if len(picked) == 1 and len(known) > 1:  # only one customer online: their next connection as the second line
        picked.append(known[1])
    customers = Customer.objects.in_bulk(seen)
    annex_b = [["" if v is None else str(v) for v in map(customers[pk].annex_b_snapshot().get, REPORT_ANNEX_B)]
               for pk in seen]
    audit(request, "compliance.inspection_report_fill",
          after={"start": start.isoformat(), "end": end.isoformat(), "rows": len(picked)})
    return JsonResponse({"annex_a": [["" if v is None else str(v) for v in row] for row in picked],
                         "annex_b": annex_b})
