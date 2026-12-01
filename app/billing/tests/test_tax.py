from decimal import Decimal as D

import pytest

from billing.models import InvoiceItemType
from billing.seed import ITEM_TYPES, seed_item_types
from billing.tax import base_from_inclusive, compute_line, invoice_totals

P, A = D("0.195"), D("0.15")

PACKAGES = [  # price, provincial, advance, invoice total (design v2 acceptance table)
    ("999", "194.81", "179.07", "1373"),
    ("1500", "292.50", "268.88", "2061"),
    ("2000", "390.00", "358.50", "2749"),  # 2748.50 -> 2749: half-up, not banker's
    ("3000", "585.00", "537.75", "4123"),
    ("5000", "975.00", "896.25", "6871"),
]


@pytest.mark.parametrize("price,prov,adv,total", PACKAGES)
def test_default_packages(price, prov, adv, total):
    line = compute_line(D(price), P, D("0"), A, True)
    assert (line["prov_tax"], line["gst"], line["adv_tax"]) == (D(prov), D("0.00"), D(adv))
    totals = invoice_totals([line])
    assert totals["total"] == D(total)
    assert totals["total"] - totals["rounding"] == line["line_total"]


@pytest.mark.parametrize("price", [p[0] for p in PACKAGES])
def test_inclusive_total_equals_listed_price(price):
    base = base_from_inclusive(D(price), P, D("0"), A, True)
    assert base < D(price) and base == base.quantize(D("0.01"))
    totals = invoice_totals([compute_line(base, P, D("0"), A, True)], listed_total=D(price))
    assert totals["total"] == D(price)
    assert abs(totals["rounding"]) < D("0.05")


def test_gst_and_rent_lines():
    assert compute_line(D("1000"), D("0"), D("0.18"), D("0"), False)["line_total"] == D("1180.00")
    assert compute_line(D("500"), D("0.16"), D("0"), D("0"), False)["line_total"] == D("580.00")


@pytest.mark.django_db
def test_seed_idempotent_and_keeps_edits():
    seed_item_types()
    InvoiceItemType.objects.filter(code="PKG").update(prov_tax_rate=D("0.16"))
    seed_item_types()
    assert InvoiceItemType.objects.count() == len(ITEM_TYPES) == 10
    pkg = InvoiceItemType.objects.get(code="PKG")
    assert pkg.prov_tax_rate == D("0.16") and pkg.adv_tax_on_prov and pkg.recurring
    assert InvoiceItemType.objects.get(code="HWSALE").fbr_gst_rate == D("0.18")
