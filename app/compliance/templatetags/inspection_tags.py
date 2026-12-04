"""The inspection report's pages serve both the form (inputs filled by inspection.js) and the PDF (saved values)."""
from django import template
from django.template.loader import render_to_string
from django.utils.html import format_html

from compliance.inspection import TABLES, header_rows

register = template.Library()


@register.simple_tag(takes_context=True)
def pta_table(context, table_id):
    if not context.get("pdf"):
        return format_html('<div data-table="{}"></div>', table_id)
    spec = TABLES[table_id]
    return render_to_string("compliance/_pta_table.html", {
        "spec": spec, "head": header_rows(spec), "rows": context["state"]["tables"][table_id]})


@register.simple_tag(takes_context=True)
def pta_check(context, key):
    if not context.get("pdf"):
        return format_html('<input type="checkbox" class="form-check-input me-1" data-check="{}">', key)
    return format_html('<span class="pta-box">{}</span>', "✓" if context["state"]["checklist"].get(key) else "")
