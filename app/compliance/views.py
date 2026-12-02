from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from core.audit import audit
from core.roles import COMPLIANCE, role_required
from customers.models import ANNEX_B_COLUMNS
from radius.models import Nas, RadAcct

from . import annexa
from .annexa import ANNEX_A_COLUMNS, LATEST_LIMIT, LATEST_WINDOW, NOT_FOUND, ComplianceError, Filters
from .exports import table_response
from .forms import AnnexBForm, ArchiveForm, ConnectionSearchForm, RouterLogForm, SessionHistoryForm, export_format
from .models import ArchiveJob

ROW_LIMITS = {None: 1000, "xlsx": 100_000, "csv": 100_000, "pdf": 5000}
LOG_LINE_CAP = 2000
TEMPLATE = "compliance/connection_logs.html"


@role_required(COMPLIANCE)
def home(request):
    return render(request, "compliance/home.html", {"routers": _routers()})


def _routers():
    return Nas.objects.only("name", "annex_a_source")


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
            return render(request, TEMPLATE, {"form": form, "limits": ROW_LIMITS, "limit": ROW_LIMITS[None],
                                              "routers": _routers()})
        d = form.cleaned_data
        fmt = export_format(request.POST.get("export"))
        start, end, filters, sort = d["start"], d["end"], d["filters"], d["sort"]
        router, identity = (d["router"].ip if d["router"] else None), form.identity()
        limit = ROW_LIMITS[fmt]
        action = "compliance.annex_a_export" if fmt else "compliance.annex_a_search"
        inputs = {**form.inputs(), "format": fmt or "screen"}
    inputs.update(start=start.isoformat(), end=end.isoformat())
    context = {"form": form, "limits": ROW_LIMITS, "limit": limit, "start": start, "end": end,
               "latest": request.method == "GET", "columns": ANNEX_A_COLUMNS, "routers": _routers()}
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
    return render(request, "compliance/sessions.html", {"form": form, "page": page})


@role_required(COMPLIANCE)
def router_logs(request):
    form = RouterLogForm(request.GET or None)
    lines, capped, found = [], False, False
    if form.is_bound and form.is_valid():
        d = form.cleaned_data
        # Path built only from a Nas row and a parsed date: no traversal from user input.
        fh = annexa.open_log(Path(settings.ICPANEL_SYSLOG_DIR) / d["router"].ip / f"{d['date']}.log")
        if fh:
            found = True
            needle = d["q"].lower()
            with fh:
                for line in fh:
                    if needle in line.lower():
                        if len(lines) >= LOG_LINE_CAP:
                            capped = True
                            break
                        lines.append(line.rstrip("\n"))
        audit(request, "compliance.router_logs",
              after={"router": d["router"].name, "date": str(d["date"]), "q": d["q"], "rows": len(lines)})
    return render(request, "compliance/router_logs.html",
                  {"form": form, "lines": lines, "capped": capped, "found": found, "cap": LOG_LINE_CAP})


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
    return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name)

