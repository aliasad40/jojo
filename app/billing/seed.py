"""Invoice item types seeded from the agreed tax table (design v2). Rates are fractions: 0.195 = 19.5%."""

from decimal import Decimal

from billing.models import InvoiceItemType

# code, name, provincial, FBR GST, advance tax s.236, advance tax on base + provincial, recurring, sort order
# Sort order puts one-time charges first, then monthly, then fine (migration 0002 copies these numbers).
ITEM_TYPES = [
    ("PKG", "Internet package (30 days)", "0.195", "0", "0.15", True, True, 60),
    ("LINE", "Fiber / internet line rent", "0.195", "0", "0.15", True, True, 70),
    ("INST", "Installation / activation fee", "0.195", "0", "0.15", True, False, 10),
    ("SHIFT", "Connection shifting fee", "0.195", "0", "0.15", True, False, 30),
    ("SIP", "Static IP charges", "0.195", "0", "0.15", True, True, 80),
    ("RENT", "Equipment rent (router / ONT)", "0.16", "0", "0", False, True, 90),
    ("HWSALE", "Router / ONT sale", "0", "0.18", "0", False, False, 40),
    ("CABLE", "Fiber cable / wire sale", "0", "0.18", "0", False, False, 20),
    ("DEP", "Refundable security deposit", "0", "0", "0", False, False, 50),
    ("FINE", "Late payment fine / surcharge", "0", "0", "0", False, False, 100),
]


def seed_item_types():
    """Idempotent. Existing rows are left alone so rates edited in Settings (July budget) survive a re-run."""
    for code, name, prov, gst, adv, on_prov, recurring, order in ITEM_TYPES:
        InvoiceItemType.objects.get_or_create(
            code=code,
            defaults={
                "name": name,
                "prov_tax_rate": Decimal(prov),
                "fbr_gst_rate": Decimal(gst),
                "adv_tax_rate": Decimal(adv),
                "adv_tax_on_prov": on_prov,
                "recurring": recurring,
                "sort_order": order,
            },
        )
