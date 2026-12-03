import os
import uuid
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
    ("district", "District"),
    ("country", "Country"),
    ("latitude", "Latitude"),
    ("longitude", "Longitude"),
    ("type", "Type"),
]


COUNTRY = "Pakistan"  # PTA licence: every connection is in Pakistan


class District(models.Model):
    name = models.CharField(max_length=80, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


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


KYC_EXTENSIONS = (".jpg", ".png", ".pdf")


def kyc_upload_to(instance, filename):
    """Random private name under MEDIA_ROOT/kyc/ (nginx serves only /media/branding/)."""
    ext = os.path.splitext(filename)[1].lower()
    return f"kyc/{uuid.uuid4().hex}{ext if ext in KYC_EXTENSIONS else ''}"


class RegisteredManager(models.Manager):
    """Customers that exist for Annex-B, counts and search: everything except unfinished drafts."""

    def get_queryset(self):
        return super().get_queryset().exclude(status=Customer.STATUS_DRAFT)


class Customer(models.Model):
    TYPE_RESIDENTIAL = "Residential"
    TYPE_CORPORATE = "Corporate"
    TYPES = [(TYPE_RESIDENTIAL, TYPE_RESIDENTIAL), (TYPE_CORPORATE, TYPE_CORPORATE)]
    STATUS_DRAFT = "draft"
    STATUS_ACTIVE = "active"
    STATUS_CLOSED = "closed"
    STATUS = [(STATUS_DRAFT, "Draft"), (STATUS_ACTIVE, "Active"), (STATUS_CLOSED, "Closed")]

    # Drafts (new-customer wizard) have no Customer ID and may miss address/location until their step is saved.
    # NULL, not "": many drafts at once must not collide on the unique index.
    customer_id = models.CharField("Customer ID", max_length=12, unique=True, null=True, editable=False)  # noqa: DJ001
    name = models.CharField(max_length=120)
    mobile = models.CharField(max_length=12)
    alt_contact = models.CharField("Alternate contact", max_length=40, blank=True)
    email = models.EmailField(blank=True)
    cnic = models.CharField("CNIC", max_length=15, db_index=True)
    ntn = models.CharField("NTN", max_length=20, default=NTN_NOT_APPLICABLE)
    address = models.TextField()
    area = models.ForeignKey(Area, on_delete=models.PROTECT, null=True)
    city = models.ForeignKey(City, on_delete=models.PROTECT, null=True)
    district = models.ForeignKey(District, on_delete=models.PROTECT, null=True)
    latitude = models.DecimalField(max_digits=12, decimal_places=8, null=True)
    longitude = models.DecimalField(max_digits=12, decimal_places=8, null=True)
    type = models.CharField(max_length=12, choices=TYPES, default=TYPE_RESIDENTIAL)
    status = models.CharField(max_length=10, choices=STATUS, default=STATUS_ACTIVE)
    cnic_front = models.FileField("CNIC front", upload_to=kyc_upload_to, blank=True)
    cnic_back = models.FileField("CNIC back", upload_to=kyc_upload_to, blank=True)
    # Wizard only: {"service": {...ServiceForm data...}, "confirm_duplicate": bool}; emptied on create.
    draft_data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    objects = models.Manager()  # first = default manager: admin, FKs and migrations see drafts too
    registered = RegisteredManager()

    class Meta:
        ordering = ["customer_id"]

    def __str__(self):
        return f"{self.reference} {self.name}"

    @property
    def is_draft(self):
        return self.status == self.STATUS_DRAFT

    @property
    def reference(self):
        """Customer ID, or the draft's temporary reference until it gets one."""
        return self.customer_id or f"Draft #{self.pk}"

    @property
    def maps_url(self):
        if self.latitude is None or self.longitude is None:
            return ""
        return f"https://www.google.com/maps?q={self.latitude},{self.longitude}"

    @property
    def country(self):
        return COUNTRY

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
    # A subscriber can connect through any NAS (the real one comes from RADIUS accounting), so this is only an
    # optional fallback for an offline disconnect; SET_NULL lets a NAS be deleted without touching customers.
    nas = models.ForeignKey("radius.Nas", null=True, blank=True, on_delete=models.SET_NULL)
    activated_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    status = models.CharField(max_length=10, choices=STATUS, default=STATUS_DISABLED, db_index=True)

    def __str__(self):
        return self.pppoe_username

    @property
    def can_login(self):
        return self.status == self.STATUS_ACTIVE
