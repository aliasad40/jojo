import sys
import types
from contextlib import contextmanager
from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from nms import collector, rules
from nms.models import Alert, DeviceMetric

pytestmark = pytest.mark.django_db
T0 = timezone.now() - timedelta(hours=1)


def test_parse_uptime():
    assert collector.parse_uptime("1w2d3h4m5s") == 7 * 86400 + 2 * 86400 + 3 * 3600 + 4 * 60 + 5
    assert collector.parse_uptime("45s") == 45
    assert collector.parse_uptime("3h0s") == 10800
    assert collector.parse_uptime("") is None
    assert collector.parse_uptime("garbage") is None
    assert collector.parse_uptime("1h junk") is None


def test_parse_ntp_tolerant():
    assert collector.parse_ntp({"enabled": True, "status": "synchronized", "system-offset": "-1.5ms"}) == (True, -2)
    assert collector.parse_ntp({"enabled": True, "status": "waiting", "last-adjustment": "2s300ms"}) == (False, 2300)
    assert collector.parse_ntp({"enabled": False}) == (False, None)
    assert collector.parse_ntp({"enabled": True}) == (None, None)


class Feed:
    """Store fake polls one minute apart and run the router rules after each."""

    def __init__(self, nas, site):
        self.nas, self.site, self.t = nas, site, T0

    def __call__(self, reachable=True, **fields):
        self.t += timedelta(minutes=1)
        if reachable:
            fields = {"cpu": 10, "memory": 20, "uptime_seconds": 1000 + int((self.t - T0).total_seconds()),
                      "ppp_active": 100, "ntp_synced": True, "clock_offset_ms": 0,
                      "interfaces": {"ether1": True}, **fields}
        metric = DeviceMetric.objects.create(nas=self.nas, reachable=reachable, checked_at=self.t, **fields)
        with mock.patch("django.utils.timezone.now", return_value=self.t):  # alert started_at = poll time
            rules.evaluate_router(self.nas, metric, self.site)
        return metric


@contextmanager
def fake_services(**funcs):
    """radius.services is built by another team; tests replace the whole module."""
    module = types.SimpleNamespace(**funcs)
    with mock.patch.dict(sys.modules, {"radius.services": module}):
        yield module


def is_open(kind, nas=None):
    return Alert.objects.filter(kind=kind, nas=nas, resolved_at__isnull=True).exists()


@pytest.fixture
def feed(nas, site):
    return Feed(nas, site)


def test_router_down_after_three_polls_and_resolves(feed, nas):
    feed()
    feed(reachable=False)
    feed(reachable=False)
    assert not is_open("router_down", nas)
    feed(reachable=False)
    alert = Alert.objects.get(kind="router_down", nas=nas)
    assert alert.severity == "critical" and alert.message.startswith("NAS-1 Router down since ")
    feed()
    assert not is_open("router_down", nas)


def test_reboot_closes_sessions_with_boot_time(feed, nas):
    feed()
    with fake_services(close_sessions_for_reboot=mock.Mock(return_value=4)) as svc:
        metric = feed(uptime_seconds=30)
    close = svc.close_sessions_for_reboot
    assert is_open("router_rebooted", nas)
    close.assert_called_once_with(nas, metric.checked_at - timedelta(seconds=30))
    feed(uptime_seconds=90)
    assert not is_open("router_rebooted", nas)


def test_reboot_alert_opens_even_if_session_close_fails(feed, nas):
    feed()
    with fake_services(close_sessions_for_reboot=mock.Mock(side_effect=RuntimeError)):
        feed(uptime_seconds=5)
    assert is_open("router_rebooted", nas)


def test_interface_down_two_polls(feed, nas):
    feed(interfaces={"ether1": False})
    assert not is_open("interface_down", nas)
    feed(interfaces={"ether1": False})
    assert Alert.objects.get(kind="interface_down").message == "NAS-1 Interface down: ether1"
    feed()
    assert is_open("interface_down", nas)  # one good poll is not enough: a flapping link must not re-notify
    feed(interfaces={"ether1": False})
    feed()
    assert is_open("interface_down", nas)
    feed()
    assert not is_open("interface_down", nas)  # 2 good polls in a row


def test_high_cpu_five_polls(feed, nas):
    for _ in range(4):
        feed(cpu=90)
    assert not is_open("high_cpu", nas)
    feed(cpu=90)
    assert is_open("high_cpu", nas)
    for _ in range(4):
        feed(cpu=20)
    assert is_open("high_cpu", nas)  # resolves only after 5 good polls in a row, like it opened
    feed(cpu=20)
    assert not is_open("high_cpu", nas)


def test_router_down_since_is_first_failed_poll_and_stays(feed, nas):
    feed()
    first = feed(reachable=False)
    feed(reachable=False)
    feed(reachable=False)
    msg = Alert.objects.get(kind="router_down").message
    assert msg == f"NAS-1 Router down since {rules.hhmm(first.checked_at)}"
    for _ in range(3):
        feed(reachable=False)
    assert Alert.objects.get(kind="router_down").message == msg  # does not creep forward each poll


def test_severity_downgrade_is_silent(nas):
    from nms.alerts import open_alert

    alert, _ = open_alert("disk", Alert.CRITICAL, "Disk 96% full")
    alert.notified_at = timezone.now()
    alert.save(update_fields=["notified_at"])
    open_alert("disk", Alert.WARNING, "Disk 85% full")
    alert.refresh_from_db()
    assert alert.severity == Alert.WARNING and alert.message == "Disk 85% full" and alert.notified_at is not None


def test_ppp_drop_thresholds(feed, nas):
    feed(ppp_active=10)
    feed(ppp_active=8)  # 20 %: no alert
    assert not is_open("ppp_drop", nas)
    feed(ppp_active=7)  # 30 % and 3 users
    assert is_open("ppp_drop", nas)
    for _ in range(6):  # window moves on, users still missing: stays open
        feed(ppp_active=7)
    assert is_open("ppp_drop", nas)
    feed(ppp_active=9)
    assert not is_open("ppp_drop", nas)


def test_ppp_drop_needs_min_users(feed, nas):
    feed(ppp_active=4)
    feed(ppp_active=2)  # 50 % but only 2 users
    assert not is_open("ppp_drop", nas)


def test_router_clock(feed, nas):
    feed(ntp_synced=False)
    assert is_open("router_clock", nas)
    feed()
    assert not is_open("router_clock", nas)
    feed(clock_offset_ms=2500)
    assert "off by 2.5 s" in Alert.objects.get(kind="router_clock", resolved_at__isnull=True).message
    feed(ntp_synced=None, clock_offset_ms=None)  # unknown: no change
    assert is_open("router_clock", nas)


# ---- server checks ----


def proc(rc=0, out=""):
    return mock.Mock(returncode=rc, stdout=out)


def test_radius_down_and_recovery(site):
    with mock.patch.object(rules, "_run", return_value=proc(3)):
        rules.check_radius()
    assert is_open("radius_down")
    with mock.patch.object(rules, "_run", return_value=proc(0)), \
            fake_services(selftest=lambda: False):
        rules.check_radius()
    assert is_open("radius_down")
    with mock.patch.object(rules, "_run", return_value=proc(0)), \
            fake_services(selftest=lambda: True):
        rules.check_radius()
    assert not is_open("radius_down")


def test_disk_levels(site):
    for used, kind_open, sev in [(85, True, "warning"), (95, True, "critical"), (50, False, None)]:
        with mock.patch.object(rules.shutil, "disk_usage", return_value=mock.Mock(used=used, total=100)):
            rules.check_disk(site)
        assert is_open("disk") == kind_open
        if sev:
            assert Alert.objects.get(kind="disk", resolved_at__isnull=True).severity == sev


def test_server_clock(site):
    with mock.patch.object(rules, "_run", return_value=proc(0, "Leap status     : Not synchronised\n")):
        rules.check_server_clock()
    assert is_open("server_clock")
    ok = "Reference ID    : B97DBE7B (185.125.190.123)\nSystem time     : 0.000945 seconds fast of NTP time\n"
    with mock.patch.object(rules, "_run", return_value=proc(0, ok + "Leap status     : Normal\n")):
        rules.check_server_clock()
    assert not is_open("server_clock")


def test_server_clock_far_off_or_local_alerts(site):
    far = "Reference ID    : B97DBE7B\nSystem time     : 11940.5 seconds fast of NTP time\nLeap status     : Normal\n"
    with mock.patch.object(rules, "_run", return_value=proc(0, far)):
        rules.check_server_clock()
    assert "11940.5 s fast" in Alert.objects.get(kind="server_clock", resolved_at__isnull=True).message
    local = "Reference ID    : 7F7F0101 ()\nSystem time     : 0.0 seconds slow of NTP time\nLeap status     : Normal\n"
    with mock.patch.object(rules, "_run", return_value=proc(0, local)):
        rules.check_server_clock()
    assert "not synchronised" in Alert.objects.get(kind="server_clock", resolved_at__isnull=True).message


def test_radius_one_slow_reply_is_not_down(site):
    answers = iter([False, True])
    with mock.patch.object(rules, "_run", return_value=proc(0)), fake_services(selftest=lambda: next(answers)):
        rules.check_radius()
    assert not is_open("radius_down")


def _touch(path, age_hours):
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    t = timezone.now().timestamp() - age_hours * 3600
    os.utime(path, (t, t))


def test_backup_alerts_off_by_default(site, settings, tmp_path):
    settings.ICPANEL_BACKUP_DIR = tmp_path / "none"
    assert site.backup_alerts is False
    rules.check_backup(site)
    site.offsite_target = "backup@host:/srv"
    with mock.patch.object(rules, "OFFSITE_STAMP", tmp_path / "missing.stamp"):
        rules.check_offsite(site)
    assert not is_open("backup_stale") and not is_open("offsite_stale")


def test_backup_and_offsite_stale(site, settings, tmp_path):
    site.backup_alerts = True
    settings.ICPANEL_BACKUP_DIR = tmp_path / "backups"
    rules.check_backup(site)
    assert is_open("backup_stale")
    _touch(tmp_path / "backups" / "db.dump", 1)
    rules.check_backup(site)
    assert not is_open("backup_stale")

    stamp = tmp_path / "offsite.stamp"
    with mock.patch.object(rules, "OFFSITE_STAMP", stamp):
        rules.check_offsite(site)  # no target: never alerts
        assert not is_open("offsite_stale")
        site.offsite_target = "backup@host:/srv"
        rules.check_offsite(site)
        assert is_open("offsite_stale")
        _touch(stamp, 30)
        rules.check_offsite(site)
        assert is_open("offsite_stale")
        _touch(stamp, 2)
        rules.check_offsite(site)
        assert not is_open("offsite_stale")


def test_open_alert_updates_message_without_renotify(nas):
    from nms.alerts import open_alert

    alert, created = open_alert("router_clock", Alert.WARNING, "clock off by 2.0 s", nas)
    alert.notified_at = timezone.now()
    alert.save(update_fields=["notified_at"])
    same, created2 = open_alert("router_clock", Alert.WARNING, "clock off by 9.0 s", nas)
    same.refresh_from_db()
    assert created and not created2 and same.pk == alert.pk
    assert same.message == "clock off by 9.0 s" and same.notified_at is not None  # no second notification
    open_alert("router_clock", Alert.CRITICAL, "clock off by 90 s", nas)
    same.refresh_from_db()
    assert same.severity == Alert.CRITICAL and same.message == "clock off by 90 s" and same.notified_at is None
