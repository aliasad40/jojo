"""Open and resolve alerts. Any module may call these; nms.notify sends the messages later.

Kinds used across the project: router_down, router_rebooted, interface_down, high_cpu, ppp_drop,
router_clock, server_clock, radius_down, disk, job_failed, backup_stale, offsite_stale.
"""

from django.db import transaction
from django.utils import timezone

from nms.models import Alert


@transaction.atomic
def open_alert(kind, severity, message, nas=None):
    """Return (alert, created). An alert already open for (kind, nas) is kept with the latest message and severity;
    only an escalation to critical clears notified_at so the alert is sent again (a downgrade is silent)."""
    alert = Alert.objects.select_for_update().filter(kind=kind, nas=nas, resolved_at__isnull=True).first()
    if alert:
        if alert.severity != severity:
            alert.severity, alert.message = severity, message
            if severity == Alert.CRITICAL:
                alert.notified_at = None
            alert.save(update_fields=["severity", "message", "notified_at"])
        elif alert.message != message:
            alert.message = message
            alert.save(update_fields=["message"])
        return alert, False
    return Alert.objects.create(kind=kind, severity=severity, message=message, nas=nas,
                                started_at=timezone.now()), True


@transaction.atomic
def resolve_alert(kind, nas=None):
    """Resolve the open alert for (kind, nas), if any. Returns the alert or None."""
    alert = Alert.objects.select_for_update().filter(kind=kind, nas=nas, resolved_at__isnull=True).first()
    if alert:
        alert.resolved_at = timezone.now()
        alert.save(update_fields=["resolved_at"])
    return alert
