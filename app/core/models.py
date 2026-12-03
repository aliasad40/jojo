import re
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from core.crypto import decrypt, encrypt

TAX_AUTHORITIES = [
    ("PRA", "PRA (Punjab)"),
    ("SRB", "SRB (Sindh)"),
    ("KPRA", "KPRA (Khyber Pakhtunkhwa)"),
    ("BRA", "BRA (Balochistan)"),
    ("ICT", "ICT (Islamabad, FBR)"),
]


# Colour themes (docs/ui-guide.md, "Themes"). The key is the CSS data-theme value.
THEMES = [
    ("ocean", "Ocean (corporate blue)"),
    ("plum", "Plum (Odoo 17 style)"),
    ("midnight", "Midnight (dark)"),
    ("emerald", "Emerald (green)"),
    ("sunset", "Sunset (warm orange)"),
]
WEEKDAYS = [(0, "Monday"), (1, "Tuesday"), (2, "Wednesday"), (3, "Thursday"), (4, "Friday"), (5, "Saturday"),
            (6, "Sunday")]


# Discord webhook URL as copied from Server Settings > Integrations > Webhooks (also blocks SSRF to other hosts).
DISCORD_WEBHOOK_RE = re.compile(r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d{1,25}/[A-Za-z0-9_-]{1,100}")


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
    contract_term_months = models.PositiveSmallIntegerField(
        "Contract initial term (months)", default=12, validators=[MinValueValidator(1), MaxValueValidator(120)],
        help_text="Initial term printed on the PTA customer contract",
    )
    # Defaults for new customers (wizard step 2). The district applies to every customer.
    city = models.ForeignKey("customers.City", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    district = models.ForeignKey(
        "customers.District", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    invoice_prefix = models.CharField(max_length=10, default="INV")
    prices_include_tax = models.BooleanField(default=False)
    grace_days = models.PositiveSmallIntegerField(default=0)
    invoice_days_before_expiry = models.PositiveSmallIntegerField(default=5)
    late_fine_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    payment_instructions = models.TextField(blank=True)

    discord_webhook_enc = models.TextField(blank=True)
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
    default_theme = models.CharField(max_length=12, choices=THEMES, default="ocean",
                                     help_text="Used by staff who have not picked their own theme")

    timezone = models.CharField(
        max_length=40, default="Asia/Karachi",
        help_text="Panel display timezone; also set on the server and pushed to routers via the NAS script",
    )
    ntp_server = models.CharField(
        max_length=120, blank=True,
        help_text="Upstream NTP server for the panel (routers sync from the panel). Empty keeps the default",
    )
    auto_update = models.BooleanField(
        default=False,
        help_text="Apply a new release automatically when the hourly check finds one. Off: notify only",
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
    def discord_webhook(self):
        return decrypt(self.discord_webhook_enc)

    @discord_webhook.setter
    def discord_webhook(self, value):
        self.discord_webhook_enc = encrypt(value)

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


class StaffProfile(models.Model):
    """HR details of a staff user: designation, contact, shift, and their chosen theme."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff")
    designation = models.CharField(max_length=80, blank=True)
    department = models.CharField(max_length=80, blank=True)
    mobile = models.CharField(max_length=12, blank=True)
    cnic = models.CharField("CNIC", max_length=15, blank=True)
    joining_date = models.DateField(null=True, blank=True)
    shift_start = models.TimeField(null=True, blank=True)
    shift_end = models.TimeField(null=True, blank=True, help_text="Earlier than the start = shift ends next day")
    weekly_off = models.PositiveSmallIntegerField(choices=WEEKDAYS, null=True, blank=True)
    theme = models.CharField(max_length=12, choices=THEMES, blank=True, help_text="Empty = company default")

    def __str__(self):
        return f"{self.user.get_username()} ({self.designation or 'staff'})"

    def on_shift(self, moment=None):
        """True when `moment` (local time) is inside the shift and not on the weekly off day."""
        from django.utils import timezone

        if self.shift_start is None or self.shift_end is None:
            return None
        now = timezone.localtime(moment)
        t = now.time()
        if self.shift_start <= self.shift_end:
            inside, start_day = self.shift_start <= t < self.shift_end, now.weekday()
        elif t >= self.shift_start:  # night shift, evening part: it started today
            inside, start_day = True, now.weekday()
        else:  # night shift, early-morning part: it started yesterday
            inside, start_day = t < self.shift_end, (now.weekday() - 1) % 7
        # The weekly off day is the day a shift starts on, so Sunday off frees the whole Sunday-night shift.
        return inside and start_day != self.weekly_off
