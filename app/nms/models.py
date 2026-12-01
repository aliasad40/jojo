from django.conf import settings
from django.db import models


class DeviceMetric(models.Model):
    nas = models.ForeignKey("radius.Nas", on_delete=models.CASCADE, related_name="metrics")
    reachable = models.BooleanField()
    cpu = models.PositiveSmallIntegerField(null=True)
    memory = models.PositiveSmallIntegerField(null=True, help_text="percent used")
    uptime_seconds = models.BigIntegerField(null=True)
    ppp_active = models.PositiveIntegerField(null=True)
    ntp_synced = models.BooleanField(null=True)
    clock_offset_ms = models.IntegerField(null=True)
    interfaces = models.JSONField(default=dict, help_text="{name: running}")
    checked_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-checked_at"]

    @property
    def uptime_display(self):
        if self.uptime_seconds is None:
            return "-"
        d, rest = divmod(self.uptime_seconds, 86400)
        return f"{d}d {rest // 3600}h {rest % 3600 // 60}m"


class Alert(models.Model):
    """One open alert per (kind, nas). The NMS poller sends Telegram/email for rows not yet notified."""

    WARNING = "warning"
    CRITICAL = "critical"
    SEVERITIES = [(WARNING, "Warning"), (CRITICAL, "Critical")]

    nas = models.ForeignKey("radius.Nas", null=True, blank=True, on_delete=models.CASCADE, related_name="alerts")
    kind = models.CharField(max_length=40, db_index=True)
    severity = models.CharField(max_length=8, choices=SEVERITIES)
    message = models.CharField(max_length=300)
    started_at = models.DateTimeField(db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True, db_index=True)
    notified_at = models.DateTimeField(null=True, blank=True)
    resolve_notified_at = models.DateTimeField(null=True, blank=True)
    last_reminder_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"[{self.severity.upper()}] {self.message}"

    @property
    def is_open(self):
        return self.resolved_at is None
