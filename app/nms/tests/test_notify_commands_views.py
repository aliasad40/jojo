import json
import urllib.error
from datetime import timedelta
from io import StringIO
from unittest import mock

import pytest
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, SiteSettings
from core.roles import ADMIN, COMPLIANCE, OPERATOR
from nms import notify
from nms.alerts import open_alert, resolve_alert
from nms.management.commands import nms_poller
from nms.models import Alert, DeviceMetric
from nms.tests.conftest import make_user

pytestmark = pytest.mark.django_db


WEBHOOK = "https://discord.com/api/webhooks/123/SECRET"


@pytest.fixture
def discord(site):
    site.discord_webhook = WEBHOOK
    site.company_name = "Fibre Co"
    site.save()
    resp = mock.MagicMock(status=204)
    resp.__enter__.return_value = resp
    with mock.patch.object(notify.urllib.request, "urlopen", return_value=resp) as urlopen:
        yield urlopen


def payloads(urlopen):
    return [json.loads(c.args[0].data) for c in urlopen.call_args_list]


# ---- notifications ----


def test_open_recovery_and_reminder(discord):
    alert, _ = open_alert("router_down", "critical", "NAS-1 Router down since 14:05 PKT")
    notify.send_pending()
    req = discord.call_args.args[0]
    assert req.full_url == WEBHOOK and req.get_method() == "POST" and discord.call_args.kwargs["timeout"] == 10
    assert req.get_header("Content-type") == "application/json"
    body = payloads(discord)[0]
    embed = body["embeds"][0]
    assert body["username"] == "Fibre Co NMS" and embed["title"] == "Critical alert"
    assert embed["color"] == 0xDC2626 and "[CRITICAL] NAS-1 Router down" in embed["description"]
    assert "T" in embed["timestamp"]
    notify.send_pending()
    assert discord.call_count == 1  # nothing new due

    later = timezone.now() + timedelta(minutes=61)
    notify.send_pending(now=later)
    assert discord.call_count == 2 and "REMINDER" in payloads(discord)[1]["embeds"][0]["description"]
    notify.send_pending(now=later + timedelta(minutes=5))
    assert discord.call_count == 2  # next reminder only after another 60 min

    resolve_alert("router_down")
    notify.send_pending()
    recovery = payloads(discord)[2]["embeds"][0]
    assert "RESOLVED" in recovery["description"] and recovery["color"] == 0x16A34A
    alert.refresh_from_db()
    assert alert.resolve_notified_at is not None


@pytest.mark.parametrize("severity, color", [("critical", 0xDC2626), ("warning", 0xD97706),
                                             ("recovery", 0x16A34A), ("info", 0x2563EB)])
def test_discord_colours(discord, site, severity, color):
    assert notify.send_discord(SiteSettings.load(), "t", "m", severity)
    assert payloads(discord)[0]["embeds"][0]["color"] == color


def test_discord_non_2xx_and_http_error_fail(discord, caplog):
    discord.return_value.status = 500
    assert not notify.send_discord(SiteSettings.load(), "t", "m")
    discord.side_effect = urllib.error.HTTPError(WEBHOOK, 404, "Not Found", {}, None)
    assert not notify.send_discord(SiteSettings.load(), "t", "m")
    assert "SECRET" not in caplog.text and "HTTP 404" in caplog.text


def test_discord_refuses_non_discord_url(discord, site):
    site.discord_webhook = "https://evil.example/api/webhooks/1/x"  # e.g. set directly in the database
    assert not notify.send_discord(site, "t", "m") and discord.call_count == 0


def test_failed_send_is_retried(discord):
    discord.side_effect = urllib.error.URLError("no route")
    open_alert("disk", "warning", "Disk /var 85% full")
    notify.send_pending()
    assert Alert.objects.get().notified_at is None
    discord.side_effect = None
    notify.send_pending()
    assert Alert.objects.get().notified_at is not None


def test_acknowledged_alert_gets_no_reminder(discord):
    alert, _ = open_alert("disk", "warning", "Disk full")
    notify.send_pending()
    Alert.objects.filter(pk=alert.pk).update(acknowledged_at=timezone.now())
    notify.send_pending(now=timezone.now() + timedelta(hours=3))
    assert discord.call_count == 1


def test_reboot_event_has_no_recovery_message(discord):
    open_alert("router_rebooted", "warning", "NAS-1 Router rebooted")
    notify.send_pending()
    resolve_alert("router_rebooted")
    notify.send_pending()
    assert discord.call_count == 1 and Alert.objects.get().resolve_notified_at is not None


def test_no_channel_configured_marks_handled(site):
    open_alert("disk", "warning", "Disk full")
    notify.send_pending()
    assert Alert.objects.get().notified_at is not None


def test_email_channel(site):
    site.smtp_host, site.alert_email_to, site.smtp_port = "smtp.example.com", "noc@example.com", 587
    site.save()
    open_alert("disk", "critical", "Disk full")
    with mock.patch.object(notify, "get_connection") as conn, \
            mock.patch.object(notify, "EmailMessage") as msg:
        msg.return_value.send.return_value = 1
        notify.send_pending()
    assert conn.call_args.kwargs["use_tls"] is True and Alert.objects.get().notified_at is not None


# ---- commands ----


def test_poller_survives_one_router_raising(nas, site):
    from radius.models import Nas

    other = Nas.objects.create(name="NAS-2", ip="10.0.0.2", radius_secret="s")

    def read(router, traffic=()):
        if router.pk == nas.pk:
            raise OSError("boom")
        return {"reachable": True, "uptime_seconds": 100, "cpu": 5, "interfaces": {}}

    old = DeviceMetric.objects.create(nas=other, reachable=True, checked_at=timezone.now() - timedelta(days=8))
    with mock.patch.object(nms_poller.collector, "read_router", side_effect=read), \
            mock.patch.object(nms_poller.rules, "server_checks") as checks, \
            mock.patch.object(nms_poller.notify, "send_pending") as send:
        call_command("nms_poller", "--once")
    assert DeviceMetric.objects.filter(nas=other).count() == 1
    assert not DeviceMetric.objects.filter(pk=old.pk).exists()
    checks.assert_called_once_with(mock.ANY, True)
    send.assert_called_once()


def test_poller_radius_check_every_five_minutes(site):
    state = {}
    with mock.patch.object(nms_poller, "poll_routers"), mock.patch.object(nms_poller.notify, "send_pending"), \
            mock.patch.object(nms_poller.rules, "server_checks") as checks:
        nms_poller.run_cycle(state)
        nms_poller.run_cycle(state)
    assert [c.args[1] for c in checks.call_args_list] == [True, False]


def test_icpanel_alert_command(db):
    out = StringIO()
    call_command("icpanel_alert", "job_failed", "critical", "icpanel-billing.service", "failed", stdout=out)
    alert = Alert.objects.get(kind="job_failed")
    assert alert.message == "icpanel-billing.service failed" and alert.severity == "critical" and alert.nas is None
    call_command("icpanel_alert", "--resolve", "job_failed", stdout=out)
    alert.refresh_from_db()
    assert alert.resolved_at is not None
    with pytest.raises(CommandError):
        call_command("icpanel_alert", "Bad Kind!", "warning", "x")
    with pytest.raises(CommandError):
        call_command("icpanel_alert", "job_failed", "warning")


# ---- views ----


def test_dashboard_renders_tiles(client, nas):
    open_alert("router_down", "critical", "NAS-1 Router down since 14:05 PKT", nas)
    client.force_login(make_user("viewer", COMPLIANCE))
    html = client.get(reverse("nms:dashboard")).content.decode()
    for label in ["Active customers", "Online now", "Expiring in 3 days", "Collected today", "Outstanding",
                  "Open tickets", "Routers down", "NAS-1 Router down since 14:05 PKT", "No open tickets."]:
        assert label in html
    assert "Off-site sync is not configured" not in html  # backup alerts are off by default


def test_dashboard_lists_open_tickets_high_priority_first(client, nas):
    from helpdesk.models import Ticket

    Ticket.objects.create(number="TKT-000001", category="other", subject="Old normal", priority="normal")
    Ticket.objects.create(number="TKT-000002", category="no_internet", subject="Urgent outage", priority="high")
    Ticket.objects.create(number="TKT-000003", category="billing", subject="Closed one", status="closed")
    client.force_login(make_user("op2", OPERATOR))
    html = client.get(reverse("nms:dashboard")).content.decode()
    assert "Closed one" not in html
    assert html.index("Urgent outage") < html.index("Old normal")
    assert reverse("helpdesk:ticket", args=[Ticket.objects.get(number="TKT-000002").pk]) in html


def test_dashboard_requires_login(client):
    assert client.get(reverse("nms:dashboard")).status_code == 302


def test_nms_role_access(client, nas):
    DeviceMetric.objects.create(nas=nas, reachable=True, cpu=12, uptime_seconds=90061, checked_at=timezone.now())
    client.force_login(make_user("comp", COMPLIANCE))
    assert client.get(reverse("nms:status")).status_code == 403
    client.force_login(make_user("op", OPERATOR))
    html = client.get(reverse("nms:status")).content.decode()
    assert "NAS-1" in html and "1d 1h 1m" in html
    assert client.get(reverse("nms:router", args=[nas.pk])).status_code == 200
    assert client.post(reverse("nms:discord_test")).status_code == 403


def test_acknowledge_is_audited(client, nas):
    alert, _ = open_alert("high_cpu", "warning", "NAS-1 CPU high", nas)
    client.force_login(make_user("op", OPERATOR))
    assert client.get(reverse("nms:acknowledge", args=[alert.pk])).status_code == 405
    client.post(reverse("nms:acknowledge", args=[alert.pk]))
    alert.refresh_from_db()
    assert alert.acknowledged_by.username == "op" and alert.is_open
    assert AuditLog.objects.filter(action="alert.acknowledge", object_id=str(alert.pk)).exists()


def test_discord_test_view(client, discord):
    client.force_login(make_user("boss", ADMIN))
    resp = client.post(reverse("nms:discord_test"), HTTP_REFERER="https://evil.example/x")
    assert resp.status_code == 302 and resp.url == reverse("nms:status")
    assert discord.call_count == 1 and AuditLog.objects.filter(action="discord.test").exists()


def test_router_detail_sparkline(client, nas):
    now = timezone.now()
    for i in range(5):
        DeviceMetric.objects.create(nas=nas, reachable=True, cpu=10 * i, memory=50, ppp_active=i,
                                    checked_at=now - timedelta(minutes=5 - i))
    client.force_login(make_user("op", OPERATOR))
    html = client.get(reverse("nms:router", args=[nas.pk])).content.decode()
    assert html.count("<polyline") == 3


def test_poller_cycle_uses_site_timezone(site):
    site.timezone = "UTC"
    site.save()
    seen = []

    def poll(_site):
        seen.append(timezone.get_current_timezone_name())

    with mock.patch.object(nms_poller, "poll_routers", side_effect=poll), \
            mock.patch.object(nms_poller.notify, "send_pending"), mock.patch.object(nms_poller.rules, "server_checks"):
        with timezone.override("Asia/Karachi"):
            nms_poller.run_cycle({})
    assert seen == ["UTC"]


def test_resolve_alert_admin_only_and_audited(client, nas):
    alert, _ = open_alert("ppp_drop", "critical", "NAS-1 PPPoE users dropped from 100 to 10", nas)
    client.force_login(make_user("op", OPERATOR))
    assert "Resolve</button>" not in client.get(reverse("nms:status")).content.decode()
    assert client.post(reverse("nms:resolve", args=[alert.pk])).status_code == 403
    client.force_login(make_user("boss", ADMIN))
    assert "Resolve</button>" in client.get(reverse("nms:status")).content.decode()
    assert client.get(reverse("nms:resolve", args=[alert.pk])).status_code == 405
    client.post(reverse("nms:resolve", args=[alert.pk]))
    alert.refresh_from_db()
    assert alert.resolved_at is not None
    assert AuditLog.objects.filter(action="alert.resolve", object_id=str(alert.pk)).exists()


def test_status_shows_server_time_of_the_poll(client, nas):
    at = timezone.now() - timedelta(hours=3)
    DeviceMetric.objects.create(nas=nas, reachable=True, uptime_seconds=10, router_clock="2026-12-03 10:00:00",
                                checked_at=at)
    client.force_login(make_user("op", OPERATOR))
    html = client.get(reverse("nms:status")).content.decode()
    assert "Server time at poll" in html and timezone.localtime(at).strftime("%H:%M:%S") in html


def test_router_detail_skips_live_api_when_last_poll_had_no_api_data(client, nas, _no_live_router_api):
    DeviceMetric.objects.create(nas=nas, reachable=True, checked_at=timezone.now())  # ping only
    client.force_login(make_user("op", OPERATOR))
    assert client.get(reverse("nms:router", args=[nas.pk])).status_code == 200
    _no_live_router_api.assert_not_called()
    DeviceMetric.objects.create(nas=nas, reachable=True, uptime_seconds=10, checked_at=timezone.now())
    client.get(reverse("nms:router", args=[nas.pk]))
    _no_live_router_api.assert_called_once()
