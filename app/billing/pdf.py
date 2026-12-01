"""Invoice print page and A4 PDF (design v2, "Invoice PDF"). One template serves both."""

from pathlib import Path

from django.template.loader import render_to_string

from core.models import SiteSettings

GROUPS = ("One-time charges", "Monthly charges", "Other")


def line_group(item_type):
    if item_type.code == "FINE":
        return GROUPS[2]
    return GROUPS[1] if item_type.recurring else GROUPS[0]


def grouped_lines(lines):
    """[(heading, [lines])] in GROUPS order; lines keep their sort_order/id order inside each group."""
    groups = {name: [] for name in GROUPS}
    for line in lines:
        groups[line_group(line.item_type)].append(line)
    return [(name, rows) for name, rows in groups.items() if rows]


def invoice_context(invoice, for_pdf=False):
    site = SiteSettings.load()
    logo = ""
    if site.logo:
        # WeasyPrint reads the file directly; fetching /media/ over HTTP could block a gunicorn worker.
        logo = Path(site.logo.path).as_uri() if for_pdf else site.logo.url
    lines = list(invoice.lines.select_related("item_type"))
    return {
        "invoice": invoice,
        "lines": lines,
        "groups": grouped_lines(lines),
        "customer": invoice.customer,
        "service": invoice.service,
        "site": site,
        "logo_src": logo,
        "for_pdf": for_pdf,
    }


def render_invoice_html(invoice, for_pdf=False):
    return render_to_string("billing/invoice_print.html", invoice_context(invoice, for_pdf))


def render_invoice_pdf(invoice):
    from weasyprint import HTML  # lazy: needs Pango, which only the Linux server has

    return HTML(string=render_invoice_html(invoice, for_pdf=True)).write_pdf()
