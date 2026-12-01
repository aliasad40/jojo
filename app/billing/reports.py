"""Finance numbers for the Finance page and dashboard tiles. Pure ORM aggregates; money stays Decimal."""

from datetime import timedelta

from django.db.models import Count, DecimalField, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from billing.models import ZERO, Invoice, Payment
from billing.services import PACKAGE_KINDS
from customers.models import Service

OPEN = ("unpaid", "partial")
EXPIRY_WINDOW = timedelta(days=5)
MONEY = DecimalField(max_digits=12, decimal_places=2)

# key, label, min and max days past due (None = no limit). "current" = not due yet, so buckets add up to outstanding.
AGING_BUCKETS = [
    ("current", "Not due yet", None, -1),
    ("0-30", "0–30 days", 0, 30),
    ("31-60", "31–60 days", 31, 60),
    ("61-90", "61–90 days", 61, 90),
    ("90+", "90+ days", 91, None),
]


def _sum(qs, field):
    return qs.aggregate(s=Coalesce(Sum(field), Value(ZERO), output_field=MONEY))["s"]


def aging_q(key, today):
    """Filter for open invoices in one aging bucket; days past due = today - due_date."""
    for k, _label, lo, hi in AGING_BUCKETS:
        if k == key:
            q = Q(status__in=OPEN)
            if lo is not None:
                q &= Q(due_date__lte=today - timedelta(days=lo))
            if hi is not None:
                q &= Q(due_date__gte=today - timedelta(days=hi))
            return q
    raise ValueError(f"Unknown aging bucket {key!r}")


def open_invoices():
    """Unpaid/partial invoices annotated with `balance_due` (total minus payments), one query."""
    paid = Payment.objects.filter(invoice=OuterRef("pk")).values("invoice").annotate(s=Sum("amount")).values("s")
    return Invoice.objects.filter(status__in=OPEN).annotate(
        balance_due=F("total") - Coalesce(Subquery(paid, output_field=MONEY), Value(ZERO), output_field=MONEY)
    )


def finance_summary(today=None):
    """KPI numbers (Decimal): collected today / this month, billed this month (non-void), outstanding balance."""
    today = today or timezone.localdate()
    month_start = today.replace(day=1)
    payments = Payment.objects.all()
    return {
        "collected_today": _sum(payments.filter(received_on__date=today), "amount"),
        "collected_month": _sum(payments.filter(received_on__date__range=(month_start, today)), "amount"),
        "billed_month": _sum(
            Invoice.objects.exclude(status="void").filter(issue_date__range=(month_start, today)), "total"
        ),
        "outstanding": _sum(open_invoices(), "balance_due"),
    }


def aging(today=None):
    """[{key, label, count, amount}] per bucket, from one aggregate query."""
    today = today or timezone.localdate()
    aggs = {}
    for i, (key, *_) in enumerate(AGING_BUCKETS):
        q = aging_q(key, today)
        aggs[f"n{i}"] = Count("pk", filter=q)
        aggs[f"a{i}"] = Coalesce(Sum("balance_due", filter=q), Value(ZERO), output_field=MONEY)
    row = open_invoices().aggregate(**aggs)
    return [
        {"key": key, "label": label, "count": row[f"n{i}"], "amount": row[f"a{i}"]}
        for i, (key, label, *_) in enumerate(AGING_BUCKETS)
    ]


def collections_by_method(today=None):
    today = today or timezone.localdate()
    labels = dict(Payment.METHODS)
    rows = (
        Payment.objects.filter(received_on__date__range=(today.replace(day=1), today))
        .values("method")
        .annotate(total=Sum("amount"), count=Count("id"))
        .order_by("-total")
    )
    return [{**row, "label": labels.get(row["method"], row["method"])} for row in rows]


def expiring_services(now=None):
    """Active services expiring in the next 5 days, with their renewal invoice (if generated)."""
    now = now or timezone.now()
    renewal = Invoice.objects.filter(
        service=OuterRef("pk"), kind__in=PACKAGE_KINDS, period_from=OuterRef("expires_at")
    ).exclude(status="void")
    return (
        Service.objects.filter(status=Service.STATUS_ACTIVE, expires_at__gte=now, expires_at__lte=now + EXPIRY_WINDOW)
        .select_related("customer", "package")
        .annotate(
            renewal_pk=Subquery(renewal.values("pk")[:1]),
            renewal_number=Subquery(renewal.values("number")[:1]),
            renewal_status=Subquery(renewal.values("status")[:1]),
        )
        .order_by("expires_at")
    )
