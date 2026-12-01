"""Invoice print page and A4 PDF (design v2, "Invoice PDF"). One template serves both."""

from pathlib import Path

from django.template.loader import render_to_string

from core.models import SiteSettings


def invoice_context(invoice, for_pdf=False):
    site = SiteSettings.load()
    logo = ""
    if site.logo:
        # WeasyPrint reads the file directly; fetching /media/ over HTTP could block a gunicorn worker.
        logo = Path(site.logo.path).as_uri() if for_pdf else site.logo.url
    return {
        "invoice": invoice,
        "lines": invoice.lines.select_related("item_type"),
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
