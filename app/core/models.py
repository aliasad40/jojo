from decimal import Decimal

from django.conf import settings
from django.db import models

from core.crypto import decrypt, encrypt

TAX_AUTHORITIES = [
    ("PRA", "PRA (Punjab)"),
    ("SRB", "SRB (Sindh)"),
    ("KPRA", "KPRA (Khyber Pakhtunkhwa)"),
    ("BRA", "BRA (Balochistan)"),
    ("ICT", "ICT (Islamabad, FBR)"),
]


def default_alert_rules():
    """Alert thresholds (design v2, NMS). Editable in Settings."""
    return {
        "router_down_polls": 3,
        "interface_down_polls": 2,
        "high_cpu_percent": 85,
        "high_cpu_polls": 5,
        "ppp_drop_percent": 30,
        "ppp_drop_min_users": 3,
        "ppp_drop_window_minutes": 5,
        "clock_drift_seconds": 2,
        "flow_stale_minutes": 15,
        "disk_warning_percent": 80,
        "disk_critical_percent": 90,
        "backup_stale_hours": 26,
        "offsite_stale_hours": 26,
        "reminder_minutes": 60,
    }


class SiteSettings(models.Model):
    """Single row (pk=1) of company, tax, billing and notification settings. Edited by Admin only."""

    company_name = models.CharField(max_length=120, default="My ISP")
    short_code = models.CharField(max_length=6, default="isp")
    logo = models.ImageField(upload_to="branding/", blank=True)
    login_background = models.ImageField(
        upload_to="branding/", blank=True, help_text="Picture behind the login box (JPEG/PNG, up to 3 MB)"
    )
    ntn =models.CharField("NTN", max_length=20, blank=True)
    strn = models.CharField("STRN", max_length=30, blank=True)
    prov_tax_authority = models.CharField(max_length=5, choices=TAX_AUTHORITIES, default="PRA")
    prov_tax_reg_no = models.CharField("Provincial tax registration no.", max_length=40, blank=True)
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)

    invoice_prefix = models.CharField(max_length=10, default="INV")
    prices_include_tax = models.BooleanField(default=False)
    grace_days = models.PositiveSmallIntegerField(default=0)
    invoice_days_before_expiry = models.PositiveSmallIntegerField(default=5)
    late_fine_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    payment_instructions = models.TextField(blank=True)

    telegram_bot_token_enc = models.TextField(blank=True)
    telegram_chat_id = models.CharField(max_length=40, blank=True)
    smtp_host = models.CharField(max_length=120, blank=True)
    smtp_port = models.PositiveIntegerField(default=587)
    smtp_user = models.CharField(max_length=120, blank=True)
    smtp_password_enc = models.TextField(blank=True)
    smtp_from = models.EmailField(blank=True)
    smtp_tls = models.BooleanField(default=True)
    alert_email_to = models.EmailField(blank=True)
    alert_rules = models.JSONField(default=default_alert_rules)
    backup_alerts = models.BooleanField(
        default=False,
        help_text="Alert when the nightly backup or off-site copy is missing (backups still run when off)",
    )

    offsite_target = models.CharField(
        max_length=200, blank=True, help_text="user@host:/path for nightly rsync over SSH; empty = off"
    )
    admin_allow_list = models.TextField(blank=True, help_text="One IP or CIDR per line; empty = open")

    class Meta:
        verbose_name = "settings"

    def __str__(self):
        return self.company_name

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def telegram_bot_token(self):
        return decrypt(self.telegram_bot_token_enc)

    @telegram_bot_token.setter
    def telegram_bot_token(self, value):
        self.telegram_bot_token_enc = encrypt(value)

    @property
    def smtp_password(self):
        return decrypt(self.smtp_password_enc)

    @smtp_password.setter
    def smtp_password(self, value):
        self.smtp_password_enc = encrypt(value)

    def rule(self, name):
        return {**default_alert_rules(), **(self.alert_rules or {})}[name]


class Counter(models.Model):
    """Gapless sequences (invoice per year, customer per city, tickets). Use core.counters.next_number."""

    name = models.CharField(max_length=60, unique=True)
    value = models.BigIntegerField(default=0)

    def __str__(self):
        return f"{self.name}={self.value}"


class AuditLog(models.Model):
    """Append-only. A PostgreSQL trigger (migration 0002) rejects UPDATE and DELETE."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    username = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=60, db_index=True)
    object_type = models.CharField(max_length=60, blank=True)
    object_id = models.CharField(max_length=60, blank=True)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-at"]

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M} {self.username} {self.action}"
