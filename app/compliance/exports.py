"""Table exports (Excel, CSV, PDF) shared by Annex-A and Annex-B, and the radacct CSV used by integrity/archive."""

import csv
import io
import re

from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone

from .annexa import ComplianceError

FORMATS = ("xlsx", "csv", "pdf")
CONTENT_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv; charset=utf-8",
    "pdf": "application/pdf",
}

# Timestamps are written as Django gives them: UTC with +00:00 (PKT = UTC+5). The archive README says so; the
# format stays, because the daily integrity CSVs are already hashed into the manifest.
RADACCT_FIELDS = [
    "radacctid", "acctsessionid", "acctuniqueid", "username", "nasipaddress", "nasportid", "acctstarttime",
    "acctupdatetime", "acctstoptime", "acctsessiontime", "acctinputoctets", "acctoutputoctets", "calledstationid",
    "callingstationid", "acctterminatecause", "framedipaddress",
]


PLAIN_NUMBER = re.compile(r"[+-]?[\d\s-]+")
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    """No formula injection in Excel/CSV. Only plain numbers like '+92 300-1234567' keep a leading + or -."""
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(FORMULA_START) and not PLAIN_NUMBER.fullmatch(value):
        return "'" + value
    return value


def write_csv(fileobj, headings, rows):
    writer = csv.writer(fileobj)
    writer.writerow(headings)
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])


def table_response(fmt, filename, title, headings, rows):
    """HttpResponse with the table as an attachment. Raises ComplianceError if PDF is unavailable."""
    if fmt == "csv":
        body = io.StringIO()
        body.write("﻿")  # BOM: Excel opens Urdu names correctly
        write_csv(body, headings, rows)
        content = body.getvalue().encode("utf-8")
    elif fmt == "xlsx":
        from openpyxl import Workbook

        wb = Workbook(write_only=True)
        ws = wb.create_sheet(title[:31])
        ws.append(headings)
        for row in rows:
            ws.append([safe_cell(v) for v in row])
        buf = io.BytesIO()
        wb.save(buf)
        content = buf.getvalue()
    elif fmt == "pdf":
        try:
            from weasyprint import HTML
        except (ImportError, OSError) as exc:  # OSError: missing pango/cairo libraries
            raise ComplianceError("PDF export is not available on this server.") from exc
        html = render_to_string("compliance/pdf_table.html", {
            "title": title, "headings": headings, "rows": rows, "generated": timezone.localtime(),
        })
        content = HTML(string=html).write_pdf()
    else:
        raise ValueError(fmt)
    response = HttpResponse(content, content_type=CONTENT_TYPES[fmt])
    response["Content-Disposition"] = f'attachment; filename="{filename}.{fmt}"'
    return response


def write_radacct_csv(fileobj, queryset):
    write_csv(fileobj, RADACCT_FIELDS, queryset.values_list(*RADACCT_FIELDS).iterator())
