"""Discord and email notifications, driven from the Alert table so a failed send is retried next loop."""

import json
import logging
import urllib.error
import urllib.request
from datetime import timedelta

from django.core.mail import EmailMessage, get_connection
from django.db.models import Q
from django.utils import timezone

from core.models import DISCORD_WEBHOOK_RE, SiteSettings
from nms.models import Alert
from nms.rules import hhmm

log = logging.getLogger(__name__)

TIMEOUT = 10
EVENT_KINDS = {"router_rebooted"}  # one-off events: no recovery message
COLORS = {"critical": 0xDC2626, "warning": 0xD97706, "recovery": 0x16A34A, "info": 0x2563EB}


def send_discord(site, title, message, severity="info"):
    """True when Discord accepts the embed (2xx, normally 204). Never logs the webhook URL (it holds the token)."""
    url = site.discord_webhook
    if not (url and DISCORD_WEBHOOK_RE.fullmatch(url)):
        return False
    body = json.dumps({
        "username": f"{site.company_name} NMS"[:80],
        "embeds": [{
            "title": title[:256], "description": message[:4000], "color": COLORS.get(severity, COLORS["info"]),
            "timestamp": timezone.now().isoformat(),
        }],
    }).encode()
    # Discord's CDN rejects urllib's default User-Agent.
    headers = {"Content-Type": "application/json", "User-Agent": "icpanel-nms/1.0"}
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310 - https Discord only
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 - URL checked against Discord above
            return 200 <= resp.status < 300
    except urllib.error.HTTPError as exc:
        log.warning("nms: Discord send failed: HTTP %s", exc.code)
    except (urllib.error.URLError, OSError) as exc:
        log.warning("nms: Discord send failed: %s", type(exc).__name__)
    return False


def send_email(site, subject, text):
    if not (site.alert_email_to and site.smtp_host):
        return False
    use_ssl = site.smtp_port == 465
    conn = get_connection(
        "django.core.mail.backends.smtp.EmailBackend", host=site.smtp_host, port=site.smtp_port,
        username=site.smtp_user or None, password=site.smtp_password or None,
        use_ssl=use_ssl, use_tls=site.smtp_tls and not use_ssl, timeout=TIMEOUT,
    )
    try:
        return EmailMessage(subject, text, site.smtp_from or None, [site.alert_email_to], connection=conn).send() == 1
    except Exception as exc:  # smtplib and socket errors
        log.warning("nms: alert email failed: %s", type(exc).__name__)
        return False


def channels(site):
    return bool(site.discord_webhook) or bool(site.alert_email_to and site.smtp_host)


def deliver(site, title, text, severity):
    """True if at least one configured channel accepted the message (avoids repeats on a partial failure)."""
    sent_discord = send_discord(site, title, text, severity)
    sent_mail = send_email(site, text.split("\n")[0][:120], text)
    return sent_discord or sent_mail


def open_text(alert):
    return f"[{alert.severity.upper()}] {alert.message}"


def recovery_text(alert):
    return f"[RESOLVED] {alert.message} - cleared at {hhmm(alert.resolved_at)}"


def reminder_text(alert):
    return f"[REMINDER] [{alert.severity.upper()}] {alert.message} - still open since {hhmm(alert.started_at)}"


def send_pending(now=None):
    """Send open, recovery and reminder messages for alerts whose notice is still due."""
    site, now = SiteSettings.load(), now or timezone.now()
    # No channel configured: mark as handled so turning Discord on later does not replay old alerts.
    configured = channels(site)

    def mark(alert, field, title, text, severity):
        if not configured or deliver(site, title, text, severity):
            setattr(alert, field, now)
            alert.save(update_fields=[field])

    for alert in Alert.objects.filter(notified_at__isnull=True).select_related("nas"):
        mark(alert, "notified_at", f"{alert.get_severity_display()} alert", open_text(alert), alert.severity)
    resolved = Alert.objects.filter(resolved_at__isnull=False, resolve_notified_at__isnull=True,
                                    notified_at__isnull=False)
    for alert in resolved:
        if alert.kind in EVENT_KINDS:
            alert.resolve_notified_at = now
            alert.save(update_fields=["resolve_notified_at"])
        else:
            mark(alert, "resolve_notified_at", "Resolved", recovery_text(alert), "recovery")
    due = now - timedelta(minutes=site.rule("reminder_minutes"))
    reminders = Alert.objects.filter(resolved_at__isnull=True, acknowledged_at__isnull=True,
                                     notified_at__lte=due).filter(
        Q(last_reminder_at__isnull=True) | Q(last_reminder_at__lte=due)
    ).exclude(kind__in=EVENT_KINDS)
    for alert in reminders:
        mark(alert, "last_reminder_at", "Reminder", reminder_text(alert), alert.severity)
