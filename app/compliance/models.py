from django.conf import settings
from django.db import models


class PortAppMap(models.Model):
    PROTOCOLS = [("tcp", "TCP"), ("udp", "UDP")]

    protocol = models.CharField(max_length=3, choices=PROTOCOLS)
    port = models.PositiveIntegerField()
    label = models.CharField(max_length=40)

    class Meta:
        ordering = ["protocol", "port"]
        constraints = [models.UniqueConstraint(fields=["protocol", "port"], name="uniq_port_app")]

    def __str__(self):
        return f"{self.protocol.upper()}/{self.port} {self.label}"


class ArchiveJob(models.Model):
    """Archive Export requests; processed by the `run_jobs` command (icpanel-jobs.timer)."""

    STATUS = [("pending", "Pending"), ("running", "Running"), ("done", "Done"), ("failed", "Failed")]

    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    date_from = models.DateField()
    date_to = models.DateField()
    status = models.CharField(max_length=8, choices=STATUS, default="pending", db_index=True)
    path = models.CharField(max_length=255, blank=True)
    size_bytes = models.BigIntegerField(null=True, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class RadAcctExport(models.Model):
    """radacct rows already written to a manifested radacct-<day>.csv, so each closed row is exported exactly once,
    also when it is closed later with a back-dated acctstoptime (NAS reboot, late Accounting-Stop)."""

    radacctid = models.BigIntegerField(primary_key=True)  # no FK: radacct rows are deleted by retention
    day = models.DateField(db_index=True)  # the CSV the row went to


class InspectionReport(models.Model):
    """PTA Commencement Inspection Report: one per company (pk=1). `data` is the form exactly as the page saves it
    ({fields, tables, checklist, done}); the page reads only the keys it knows."""

    data = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
