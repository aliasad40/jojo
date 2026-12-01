import importlib
import re
from decimal import Decimal as D

from django.apps import apps

from billing import services
from billing.models import InvoiceItemType
from billing.pdf import grouped_lines, invoice_context, render_invoice_html
from billing.seed import ITEM_TYPES, seed_item_types

from .conftest import T0

EXPECTED = {
    "INST": 10,
    "CABLE": 20,
    "SHIFT": 30,
    "HWSALE": 40,
    "DEP": 50,
    "PKG": 60,
    "LINE": 70,
    "SIP": 80,
    "RENT": 90,
    "FINE": 100,
}


def test_seed_sets_sort_order_and_keeps_existing_rows(site):
    assert dict(InvoiceItemType.objects.values_list("code", "sort_order")) == EXPECTED
    assert {row[0]: row[-1] for row in ITEM_TYPES} == EXPECTED
    InvoiceItemType.objects.filter(code="PKG").update(sort_order=5, name="Edited")
    seed_item_types()  # get_or_create: an existing row is left alone
    pkg = InvoiceItemType.objects.get(code="PKG")
    assert (pkg.sort_order, pkg.name) == (5, "Edited")


def test_data_migration_sets_sort_order_on_existing_rows(site):
    InvoiceItemType.objects.update(sort_order=0)
    migration = importlib.import_module("billing.migrations.0002_item_type_sort_order")
    migration.set_sort_order(apps, None)
    assert dict(InvoiceItemType.objects.values_list("code", "sort_order")) == EXPECTED


def test_lines_ordered_one_time_monthly_fine(make_service, radius, operator):
    svc = make_service()
    lines = [
        ("FINE", "Late fine", D("100")),
        ("RENT", "Router rent", D("200")),
        ("PKG", "Package", D("999")),
        ("DEP", "Deposit", D("1000")),
        ("INST", "Installation", D("500")),
    ]
    inv = services.create_invoice(svc.customer, lines, "manual", svc, (T0, T0), operator, T0)
    order = ["INST", "DEP", "PKG", "RENT", "FINE"]
    assert [ln.item_type.code for ln in inv.lines.all()] == order
    ids = list(inv.lines.values_list("id", flat=True))
    assert ids == sorted(ids)  # created in print order too

    ctx = invoice_context(inv)
    assert [(h, [ln.item_type.code for ln in rows]) for h, rows in ctx["groups"]] == [
        ("One-time charges", ["INST", "DEP"]),
        ("Monthly charges", ["PKG", "RENT"]),
        ("Other", ["FINE"]),
    ]
    html = render_invoice_html(inv, for_pdf=True)
    marks = [
        "One-time charges",
        "Installation",
        "Deposit",
        "Monthly charges",
        "Package",
        "Router rent",
        "Other",
        "Late fine",
    ]
    positions = [html.index(m) for m in marks]
    assert positions == sorted(positions)


def test_grouped_lines_skips_empty_groups(site, make_service, operator):
    svc = make_service()
    inv = services.create_invoice(svc.customer, [("DEP", "", D("10"))], "manual", user=operator, now=T0)
    assert [h for h, _ in grouped_lines(inv.lines.select_related("item_type"))] == ["One-time charges"]


def test_print_layout_is_fixed_and_wraps_long_text(site, make_service, operator):
    site.company_name = "Very Long Company Name " * 5
    site.address = "House 1, " + "Extremely-long-unbroken-street-name-" * 8 + "\nFaisalabad"
    site.ntn, site.prov_tax_reg_no, site.phone = "1234567-8", "PRA-" + "9" * 30, "041-1234567"
    site.save()
    svc = make_service()
    svc.customer.name = "Muhammad " * 13
    svc.customer.address = "Plot " + "X" * 300
    svc.customer.save()
    lines = [("PKG" if i % 2 else "INST", f"Line {i:02d} " + "description-" * 12, D("10")) for i in range(40)]
    inv = services.create_invoice(svc.customer, lines, "manual", svc, (T0, T0), operator, T0)
    html = render_invoice_html(inv, for_pdf=True)

    assert inv.lines.count() == 40 and all(f"Line {i:02d} " in html for i in range(40))
    assert site.company_name.strip() in html and svc.customer.name.strip() in html
    style = html[html.index("<style>") : html.index("</style>")]
    for rule in (
        "size: A4",
        "table-layout: fixed",
        "overflow-wrap: anywhere",
        "display: table-header-group",
        "break-inside: avoid",
        "counter(pages)",
        "max-height: 22mm",
        "object-fit: contain",
    ):
        assert rule in style, rule
    # Every layout table carries explicit column widths, so content can only grow downwards.
    assert html.count("<colgroup>") == 4
    lines_table = re.search(r'<table class="lines">(.*?)</table>', html, re.S).group(1)
    assert lines_table.count("<thead>") == 1 and "Provincial tax" in lines_table and "Advance tax" in lines_table
    assert html.count('<td class="num">') >= 40 * 5
    assert "This is a computer-generated invoice." in html
