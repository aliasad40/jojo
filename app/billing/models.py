from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum

ZERO = Decimal("0.00")


def money():
    return models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)


def rate():
    return models.DecimalField(max_digits=6, decimal_places=4, default=Decimal("0"))


class InvoiceItemType(models.Model):
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=80)
    prov_tax_rate = rate()
    fbr_gst_rate = rate()
    adv_tax_rate = rate()
    adv_tax_on_prov = models.BooleanField(default=False)
    recurring = models.BooleanField(default=False)
    sort_order = models.PositiveSmallIntegerField(default=0, help_text="Line order on invoices (lowest first)")

    class Meta:
        ordering = ["sort_order", "code"]

    def __str__(self):
        return f"{self.code} {self.name}"

    @staticmethod
    def _percent(rate):
        """0.1950 -> '19.5' for display."""
        return f"{(rate * 100).normalize():f}"

    @property
    def prov_percent(self):
        return self._percent(self.prov_tax_rate)

    @property
    def gst_percent(self):
        return self._percent(self.fbr_gst_rate)

    @property
    def adv_percent(self):
        return self._percent(self.adv_tax_rate)


class Invoice(models.Model):
    KIND_ACTIVATION = "activation"
    KIND_RENEWAL = "renewal"
    KIND_MANUAL = "manual"
    KINDS = [(KIND_ACTIVATION, "Activation"), (KIND_RENEWAL, "Renewal"), (KIND_MANUAL, "Manual")]
    STATUS = [("unpaid", "Unpaid"), ("partial", "Partial"), ("paid", "Paid"), ("void", "Void")]

    number = models.CharField(max_length=30, unique=True)
    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="invoices")
    service = models.ForeignKey(
        "customers.Service", null=True, blank=True, on_delete=models.PROTECT, related_name="invoices"
    )
    kind = models.CharField(max_length=10, choices=KINDS, default=KIND_MANUAL)
    issue_date = models.DateField()
    due_date = models.DateField()
    period_from = models.DateTimeField(null=True, blank=True)
    period_to = models.DateTimeField(null=True, blank=True)
    subtotal = money()
    prov_tax = money()
    gst = money()
    adv_tax = money()
    rounding = money()
    total = money()
    status = models.CharField(max_length=8, choices=STATUS, default="unpaid", db_index=True)
    fine_applied = models.BooleanField(default=False, help_text="Late fine already charged for this invoice")
    pdf_path = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-issue_date", "-number"]
        constraints = [
            # One package invoice per service period, so a timer re-run cannot bill twice.
            models.UniqueConstraint(
                fields=["service", "period_from"],
                condition=models.Q(kind__in=["activation", "renewal"]) & ~models.Q(status="void"),
                name="uniq_package_invoice_per_period",
            )
        ]

    def __str__(self):
        return self.number

    @property
    def amount_paid(self):
        return self.payments.aggregate(s=Sum("amount"))["s"] or ZERO

    @property
    def balance(self):
        return self.total - self.amount_paid


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    item_type = models.ForeignKey(InvoiceItemType, on_delete=models.PROTECT)
    description = models.CharField(max_length=200)
    qty = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("1"))
    unit_price = money()
    # Rates copied at creation so later rate changes never alter an issued invoice.
    prov_tax_rate = rate()
    fbr_gst_rate = rate()
    adv_tax_rate = rate()
    adv_tax_on_prov = models.BooleanField(default=False)
    base = money()
    prov_tax = money()
    gst = money()
    adv_tax = money()
    line_total = money()

    class Meta:
        # One-time charges first, then monthly, then fine (InvoiceItemType.sort_order).
        ordering = ["item_type__sort_order", "id"]

    # Percents from the rates copied at issue time, never today's item_type rates.
    @property
    def prov_percent(self):
        return InvoiceItemType._percent(self.prov_tax_rate)

    @property
    def gst_percent(self):
        return InvoiceItemType._percent(self.fbr_gst_rate)

    @property
    def adv_percent(self):
        return InvoiceItemType._percent(self.adv_tax_rate)


class Payment(models.Model):
    METHODS = [
        ("cash", "Cash"),
        ("bank", "Bank"),
        ("jazzcash", "JazzCash"),
        ("easypaisa", "Easypaisa"),
        ("other", "Other"),
    ]

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    method = models.CharField(max_length=10, choices=METHODS, default="cash")
    reference = models.CharField(max_length=80, blank=True)
    received_on = models.DateTimeField()
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-received_on"]
