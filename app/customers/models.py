from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

NTN_NOT_APPLICABLE = "Not Applicable"

# Annex-B: exact PTA column order and headings. Exports and snapshots use this list.
ANNEX_B_COLUMNS = [
    ("customer_id", "Customer ID"),
    ("name", "Name"),
    ("mobile", "Mobile"),
    ("alt_contact", "Alternate Contact"),
    ("email", "Email"),
    ("cnic", "CNIC"),
    ("ntn", "NTN"),
    ("address", "Address"),
    ("area", "Area"),
    ("city", "City"),
    ("latitude", "Latitude"),
    ("longitude", "Longitude"),
    ("type", "Type"),
]


class City(models.Model):
    code = models.CharField(max_length=5, unique=True, help_text="e.g. FSD; used in Customer ID and username")
    name = models.CharField(max_length=80)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "cities"

    def __str__(self):
        return f"{self.name} ({self.code})"


class Area(models.Model):
    city = models.ForeignKey(City, on_delete=models.PROTECT, related_name="areas")
    name = models.CharField(max_length=80)

    class Meta:
        ordering = ["city__name", "name"]
        constraints = [models.UniqueConstraint(fields=["city", "name"], name="uniq_area_per_city")]

    def __str__(self):
        return self.name


class Package(models.Model):
    name = models.CharField(max_length=60, unique=True)
    download_mbps = models.PositiveIntegerField()
    upload_mbps = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=12, decimal_places=2)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["price"]

    def __str__(self):
        return f"{self.name} ({self.download_mbps} Mbps)"

    @property
    def rate_limit(self):
        """Mikrotik-Rate-Limit: rx/tx from the router's side = upload/download of the subscriber."""
        return f"{self.upload_mbps}M/{self.download_mbps}M"


class Customer(models.Model):
    TYPE_RESIDENTIAL = "Residential"
    TYPE_CORPORATE = "Corporate"
    TYPES = [(TYPE_RESIDENTIAL, TYPE_RESIDENTIAL), (TYPE_CORPORATE, TYPE_CORPORATE)]
    STATUS = [("active", "Active"), ("closed", "Closed")]

    customer_id = models.CharField("Customer ID", max_length=12, unique=True, editable=False)
    name = models.CharField(max_length=120)
    mobile = models.CharField(max_length=12)
    alt_contact = models.CharField("Alternate contact", max_length=40, blank=True)
    email = models.EmailField(blank=True)
    cnic = models.CharField("CNIC", max_length=15, db_index=True)
    ntn = models.CharField("NTN", max_length=20, default=NTN_NOT_APPLICABLE)
    address = models.TextField()
    area = models.ForeignKey(Area, on_delete=models.PROTECT)
    city = models.ForeignKey(City, on_delete=models.PROTECT)
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    type = models.CharField(max_length=12, choices=TYPES, default=TYPE_RESIDENTIAL)
    status = models.CharField(max_length=10, choices=STATUS, default="active")
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["customer_id"]

    def __str__(self):
        return f"{self.customer_id} {self.name}"

    def annex_b_snapshot(self):
        """Annex-B fields as plain JSON values, keyed as in ANNEX_B_COLUMNS."""
        values = {}
        for key, _label in ANNEX_B_COLUMNS:
            value = getattr(self, key)
            if isinstance(value, Decimal):
                value = str(value)
            elif isinstance(value, models.Model):
                value = value.name
            values[key] = value
        return values


class CustomerVersion(models.Model):
    """Annex-B snapshot history. Written on create and on every edit (customers.services)."""

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="versions")
    snapshot = models.JSONField()
    valid_from = models.DateTimeField(db_index=True)
    valid_to = models.DateTimeField(null=True, blank=True, db_index=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["customer", "-valid_from"]

    @classmethod
    def record(cls, customer, user=None, at=None):
        """Close the current version and open a new one. Call inside the transaction that saved `customer`."""
        at = at or timezone.now()
        cls.objects.filter(customer=customer, valid_to__isnull=True).update(valid_to=at)
        return cls.objects.create(
            customer=customer, snapshot=customer.annex_b_snapshot(), valid_from=at, changed_by=user
        )

    @classmethod
    def at(cls, customer_id, moment):
        """Snapshot valid at `moment` (half-open: valid_from <= moment < valid_to)."""
        return (
            cls.objects.filter(customer_id=customer_id, valid_from__lte=moment)
            .filter(models.Q(valid_to__isnull=True) | models.Q(valid_to__gt=moment))
            .order_by("-valid_from")
            .first()
        )


class Service(models.Model):
    STATUS_ACTIVE = "active"
    STATUS_SUSPENDED = "suspended"
    STATUS_EXPIRED = "expired"
    STATUS_DISABLED = "disabled"
    STATUS = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_SUSPENDED, "Suspended"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_DISABLED, "Disabled"),
    ]

    customer = models.OneToOneField(Customer, on_delete=models.PROTECT, related_name="service")
    pppoe_username = models.CharField(max_length=64, unique=True)
    pppoe_password = models.CharField(max_length=64)  # reversible: RADIUS needs Cleartext-Password
    package = models.ForeignKey(Package, on_delete=models.PROTECT)
    mac_binding = models.CharField(max_length=17, blank=True)
    static_ip = models.GenericIPAddressField(protocol="IPv4", null=True, blank=True, unique=True)
    nas = models.ForeignKey("radius.Nas", on_delete=models.PROTECT)
    activated_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    status = models.CharField(max_length=10, choices=STATUS, default=STATUS_DISABLED, db_index=True)

    def __str__(self):
        return self.pppoe_username

    @property
    def can_login(self):
        return self.status == self.STATUS_ACTIVE
