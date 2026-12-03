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
    router_clock = models.CharField(max_length=80, blank=True, default="", help_text="router /system clock at poll")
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
    """One open alert per (kind, nas). The NMS poller sends Discord/email for rows not yet notified."""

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


class TrafficGraph(models.Model):
    """'Graph this interface': the poller turns rx/tx byte counters into bits/s (Cacti style)."""

    nas = models.ForeignKey("radius.Nas", on_delete=models.CASCADE, related_name="traffic_graphs")
    interface = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    last_rx_bytes = models.BigIntegerField(null=True, blank=True)
    last_tx_bytes = models.BigIntegerField(null=True, blank=True)
    last_sample_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["interface"]
        constraints = [models.UniqueConstraint(fields=["nas", "interface"], name="nms_trafficgraph_nas_interface")]

    def __str__(self):
        return f"{self.nas} – {self.interface}"


class TrafficPoint(models.Model):
    """One bucket of a round-robin archive: AVERAGE and MAX of the samples in [ts, ts + resolution)."""

    RESOLUTIONS = [(300, "5 minutes"), (1800, "30 minutes"), (7200, "2 hours"), (86400, "1 day")]

    graph = models.ForeignKey(TrafficGraph, on_delete=models.CASCADE, related_name="points")
    resolution = models.PositiveIntegerField(choices=RESOLUTIONS)
    ts = models.DateTimeField(help_text="bucket start")
    rx_avg = models.BigIntegerField(help_text="bits/s")
    tx_avg = models.BigIntegerField(help_text="bits/s")
    rx_max = models.BigIntegerField(help_text="bits/s")
    tx_max = models.BigIntegerField(help_text="bits/s")
    samples = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["ts"]
        # The unique constraint's index on (graph, resolution, ts) also serves the graph queries.
        constraints = [models.UniqueConstraint(fields=["graph", "resolution", "ts"], name="nms_trafficpoint_bucket")]
