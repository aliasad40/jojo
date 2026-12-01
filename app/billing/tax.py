"""Tax engine (design v2, "Billing, invoices and tax"). Decimal with ROUND_HALF_UP only; never float or round()."""

from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
RUPEE = Decimal("1")


def q2(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def compute_line(base, p, g, a, k):
    """Taxes for one line. k: advance tax is charged on base + provincial tax. Keys match InvoiceLine fields."""
    base = q2(base)
    bp = base * p
    prov = q2(bp)
    gst = q2(base * g)
    adv = q2((base + (bp if k else 0)) * a)  # unrounded b x p, as the design requires
    return {"base": base, "prov_tax": prov, "gst": gst, "adv_tax": adv, "line_total": base + prov + gst + adv}


def base_from_inclusive(price, p, g, a, k):
    """Base worked back from a tax-inclusive price P, rounded half-up to 2 dp."""
    return q2(Decimal(price) / (1 + p + g + a * (1 + (p if k else 0))))


def invoice_totals(lines, listed_total=None):
    """Sum line dicts (from compute_line). Grand total = whole rupees half-up, or `listed_total` when prices
    include tax; the difference is the Rounding amount. Keys match Invoice fields."""
    sums = {f: sum((line[f] for line in lines), ZERO) for f in ("base", "prov_tax", "gst", "adv_tax", "line_total")}
    total = q2(listed_total if listed_total is not None else sums["line_total"].quantize(RUPEE, ROUND_HALF_UP))
    return {
        "subtotal": sums["base"],
        "prov_tax": sums["prov_tax"],
        "gst": sums["gst"],
        "adv_tax": sums["adv_tax"],
        "rounding": total - sums["line_total"],
        "total": total,
    }
