"""Telegram and email notifications, driven from the Alert table so a failed send is retried next loop."""

import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from django.core.mail import EmailMessage, get_connection
from django.db.models import Q
from django.utils import timezone

from core.models import SiteSettings
from nms.models import Alert
from nms.rules import hhmm

log = logging.getLogger(__name__)

TIMEOUT = 10
EVENT_KINDS = {"router_rebooted"}  # one-off events: no recovery message


def send_telegram(site, text):
    """True on success. Never logs the bot token (it is part of the URL)."""
    token, chat = site.telegram_bot_token, site.telegram_chat_id
    if not (token and chat):
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 - fixed https URL
            return resp.status == 200
    except urllib.error.HTTPError as exc:
        log.warning("nms: Telegram send failed: HTTP %s", exc.code)
    except (urllib.error.URLError, OSError) as exc:
        log.warning("nms: Telegram send failed: %s", type(exc).__name__)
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
    return bool(site.telegram_bot_token and site.telegram_chat_id) or bool(site.alert_email_to and site.smtp_host)


def deliver(site, text):
    """True if at least one configured channel accepted the message (avoids repeats on a partial failure)."""
    sent_tg = send_telegram(site, text)
    sent_mail = send_email(site, text.split("\n")[0][:120], text)
    return sent_tg or sent_mail


def open_text(alert):
    return f"[{alert.severity.upper()}] {alert.message}"


def recovery_text(alert):
    return f"[RESOLVED] {alert.message} - cleared at {hhmm(alert.resolved_at)}"


def reminder_text(alert):
    return f"[REMINDER] [{alert.severity.upper()}] {alert.message} - still open since {hhmm(alert.started_at)}"


def send_pending(now=None):
    """Send open, recovery and reminder messages for alerts whose notice is still due."""
    site, now = SiteSettings.load(), now or timezone.now()
    # No channel configured: mark as handled so turning Telegram on later does not replay old alerts.
    configured = channels(site)

    def mark(alert, field, text):
        if not configured or deliver(site, text):
            setattr(alert, field, now)
            alert.save(update_fields=[field])

    for alert in Alert.objects.filter(notified_at__isnull=True).select_related("nas"):
        mark(alert, "notified_at", open_text(alert))
    resolved = Alert.objects.filter(resolved_at__isnull=False, resolve_notified_at__isnull=True,
                                    notified_at__isnull=False)
    for alert in resolved:
        if alert.kind in EVENT_KINDS:
            alert.resolve_notified_at = now
            alert.save(update_fields=["resolve_notified_at"])
        else:
            mark(alert, "resolve_notified_at", recovery_text(alert))
    due = now - timedelta(minutes=site.rule("reminder_minutes"))
    reminders = Alert.objects.filter(resolved_at__isnull=True, acknowledged_at__isnull=True,
                                     notified_at__lte=due).filter(
        Q(last_reminder_at__isnull=True) | Q(last_reminder_at__lte=due)
    ).exclude(kind__in=EVENT_KINDS)
    for alert in reminders:
        mark(alert, "last_reminder_at", reminder_text(alert))
