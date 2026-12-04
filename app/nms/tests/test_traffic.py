from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog
from core.roles import ADMIN, COMPLIANCE, OPERATOR
from nms import collector, traffic
from nms.collector import interface_names as real_interface_names  # imported before conftest patches it
from nms.management.commands import nms_poller
from nms.models import TrafficGraph, TrafficPoint
from nms.tests.conftest import make_user

pytestmark = pytest.mark.django_db

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)  # aligned to every resolution below one day
MB = 1_000_000


@pytest.fixture
def graph(nas):
    return TrafficGraph.objects.create(nas=nas, interface="ether1")


def feed(graph, at, rx, tx, name="ether1"):
    return traffic.record(graph, {name: (rx, tx)}, at)


def points(graph, resolution):
    return list(TrafficPoint.objects.filter(graph=graph, resolution=resolution).order_by("ts"))


# ---- counters -> rate ----


def test_rate_from_counters():
    assert traffic.rate(1000, 1000 + 7_500_000, 60) == MB  # 7.5 MB in 60 s = 1 Mbps
    assert traffic.rate(5000, 4000, 60) is None  # counter went backwards: reboot/reset
    assert traffic.rate(None, 10, 60) is None and traffic.rate(1, 10, 0) is None


def test_first_sample_only_stores_counter(graph):
    assert feed(graph, T0, 100, 200) is None
    graph.refresh_from_db()
    assert (graph.last_rx_bytes, graph.last_tx_bytes, graph.last_sample_at) == (100, 200, T0)
    assert not TrafficPoint.objects.exists()


def test_second_sample_writes_every_archive(graph):
    feed(graph, T0, 0, 0)
    assert feed(graph, T0 + timedelta(seconds=60), 7_500_000, 3_750_000) == (MB, MB // 2)
    for res in traffic.RESOLUTIONS:
        (p,) = points(graph, res)
        assert (p.rx_avg, p.tx_avg, p.rx_max, p.tx_max, p.samples) == (MB, MB // 2, MB, MB // 2, 1)
        assert p.ts == traffic.bucket_start(T0 + timedelta(seconds=60), res)


def test_counter_reset_and_gap_are_skipped_but_counter_kept(graph):
    feed(graph, T0, 10_000, 10_000)
    assert feed(graph, T0 + timedelta(minutes=1), 500, 500) is None  # router rebooted
    graph.refresh_from_db()
    assert graph.last_rx_bytes == 500 and not TrafficPoint.objects.exists()
    assert feed(graph, T0 + timedelta(minutes=12), 9_000, 9_000) is None  # 11 min gap
    graph.refresh_from_db()
    assert graph.last_rx_bytes == 9_000 and not TrafficPoint.objects.exists()
    assert feed(graph, T0 + timedelta(minutes=13), 9_000 + 7_500_000, 9_000) == (MB, 0)


def test_missing_interface_resets_state(graph):
    feed(graph, T0, 100, 100)
    assert traffic.record(graph, {"ether2": (1, 1)}, T0 + timedelta(minutes=1)) is None
    graph.refresh_from_db()
    assert graph.last_sample_at is None and graph.last_rx_bytes is None
    assert feed(graph, T0 + timedelta(minutes=2), 9_999_999, 1) is None  # back again: a fresh first sample
    assert not TrafficPoint.objects.exists()


def test_bucket_average_max_and_rollups(graph):
    # rates per minute: 1, 3 Mbps in the first 5-minute bucket, then 2 Mbps in the next one
    rx = 0
    feed(graph, T0, rx, 0)
    for minute, mbps in [(1, 1), (2, 3), (6, 2)]:
        rx += mbps * MB * 60 // 8 * (1 if minute != 6 else 4)  # minute 6 follows a 4-minute interval
        feed(graph, T0 + timedelta(minutes=minute), rx, 0)
    five = points(graph, 300)
    assert [(p.rx_avg, p.rx_max, p.samples) for p in five] == [(2 * MB, 3 * MB, 2), (2 * MB, 2 * MB, 1)]
    for res in (1800, 7200, 86400):  # roll-ups: one bucket, running average over all three samples
        (p,) = points(graph, res)
        assert (p.rx_avg, p.rx_max, p.samples, p.tx_max) == (2 * MB, 3 * MB, 3, 0)


def test_day_bucket_starts_at_karachi_midnight():
    # 2026-12-01 20:30 UTC is 01:30 on 2 Dec in Karachi (UTC+5): the day bucket is 2 Dec 00:00 PKT
    assert traffic.bucket_start(datetime(2026, 12, 1, 20, 30, tzinfo=UTC), 86400) == datetime(2026, 12, 1, 19, 0,
                                                                                             tzinfo=UTC)
    assert traffic.bucket_start(datetime(2026, 12, 1, 18, 59, tzinfo=UTC), 86400) == datetime(2026, 11, 30, 19, 0,
                                                                                             tzinfo=UTC)
    assert traffic.bucket_start(datetime(2026, 12, 1, 20, 30, tzinfo=UTC), 7200) == datetime(2026, 12, 1, 20, 0,
                                                                                            tzinfo=UTC)


def test_retention_cutoffs(graph):
    now = T0
    keep, drop = [], []
    for res, age in traffic.RETENTION.items():
        drop.append(TrafficPoint.objects.create(graph=graph, resolution=res, ts=now - age - timedelta(seconds=1),
                                                rx_avg=1, tx_avg=1, rx_max=1, tx_max=1, samples=1))
        keep.append(TrafficPoint.objects.create(graph=graph, resolution=res, ts=now - age + timedelta(seconds=1),
                                                rx_avg=1, tx_avg=1, rx_max=1, tx_max=1, samples=1))
    assert traffic.RETENTION[7200] >= timedelta(days=60) and traffic.RETENTION[86400] == timedelta(days=400)
    assert traffic.purge(now) == 4
    assert set(TrafficPoint.objects.values_list("pk", flat=True)) == {p.pk for p in keep}


# ---- scaling and labels ----


@pytest.mark.parametrize("value, text", [(None, "n/a"), (0, "0.00 bps"), (999, "999.00 bps"), (1500, "1.50 Kbps"),
                                         (87_400_000, "87.40 Mbps"), (2_500_000_000, "2.50 Gbps")])
def test_fmt_bps(value, text):
    assert traffic.fmt_bps(value) == text


@pytest.mark.parametrize("top, scale", [(0, (1000, 250)), (87 * MB, (100 * MB, 25 * MB)), (3 * MB, (3 * MB, MB)),
                                        (950, (1000, 250)), (1_200_000_000, (1_500_000_000, 500_000_000))])
def test_nice_scale(top, scale):
    assert traffic.nice_scale(top) == scale


def test_time_ticks_in_karachi():
    ticks = traffic.time_ticks(T0 - timedelta(hours=10), T0 + timedelta(hours=14), "hours", 3, "%H:%M")
    assert ticks[0][1] == "06:00" and len(ticks) == 8  # 00:00 UTC is 05:00 PKT
    months = traffic.time_ticks(T0 - timedelta(days=365), T0, "months", 1, "%b")
    assert [label for _, label in months][:2] == ["Jan", "Feb"] and len(months) == 12


# ---- poller and collector ----


def test_poller_records_traffic(graph, site):
    calls = iter([{"reachable": True, "interfaces": {}, "counters": {"ether1": (0, 0)}, "counters_at": T0},
                  {"reachable": True, "interfaces": {}, "counters": {"ether1": (7_500_000, 0)},
                   "counters_at": T0 + timedelta(minutes=1)}])
    with mock.patch.object(nms_poller.collector, "read_router", side_effect=lambda nas, names: next(calls)) as read, \
            mock.patch.object(nms_poller.rules, "server_checks"), \
            mock.patch.object(nms_poller.notify, "send_pending"), \
            mock.patch.object(nms_poller.traffic, "purge") as purge:
        state = {}
        nms_poller.run_cycle(state)
        nms_poller.run_cycle(state)
    assert read.call_args.args[1] == {"ether1"}
    assert points(graph, 300)[0].rx_avg == MB
    purge.assert_called_once()  # hourly, not every poll


def test_collector_reads_router_clock(nas):
    rows = {("system", "clock"): [{"date": "2026-12-03", "time": "18:30:45", "time-zone-name": "Asia/Karachi"}]}
    api = mock.MagicMock()
    api.path.side_effect = lambda *p: iter(rows.get(p, []))
    with mock.patch.object(collector, "ping", return_value=True), \
            mock.patch.object(collector, "connect_api", return_value=api):
        data = collector.read_router(nas)
    assert data["router_clock"] == "2026-12-03 18:30:45 Asia/Karachi"


def test_collector_reads_counters(nas):
    rows = {("interface",): [{"name": "ether1", "running": True, "rx-byte": 123, "tx-byte": 456},
                             {"name": "ether2", "running": False, "rx-byte": 1, "tx-byte": 2},
                             {"name": "<pppoe-x>", "dynamic": True, "rx-byte": 5, "tx-byte": 6}]}
    api = mock.MagicMock()
    api.path.side_effect = lambda *p: iter(rows.get(p, []))
    with mock.patch.object(collector, "ping", return_value=True), \
            mock.patch.object(collector, "connect_api", return_value=api):
        data = collector.read_router(nas, {"ether1", "missing"})
        assert data["counters"] == {"ether1": (123, 456)} and data["counters_at"] is not None
        assert "counters" not in collector.read_router(nas)
        assert real_interface_names(nas) == ["ether1", "ether2"]  # dynamic PPPoE interfaces left out
    with mock.patch.object(collector, "connect_api", side_effect=OSError):
        assert real_interface_names(nas) is None


# ---- views ----


def make_points(graph, resolution=300):
    end = traffic.bucket_start(timezone.now(), resolution)
    rows = [(1 * MB, MB // 2, 5 * MB, 2 * MB), (3 * MB, 3 * MB // 2, 3 * MB, MB)]  # rx, tx avg; rx, tx max
    for i, (rx, tx, rx_max, tx_max) in enumerate(rows):
        TrafficPoint.objects.create(graph=graph, resolution=resolution,
                                    ts=end - timedelta(seconds=resolution * (1 - i)),
                                    rx_avg=rx, tx_avg=tx, rx_max=rx_max, tx_max=tx_max, samples=5)


def test_traffic_view_renders_svg_and_legend(client, graph):
    make_points(graph)
    client.force_login(make_user("op", OPERATOR))
    html = client.get(reverse("nms:traffic", args=[graph.pk])).content.decode()
    assert html.count('<svg class="traffic-graph"') == 4 and html.count('role="img"') >= 4
    for name in ["Daily", "Weekly", "Monthly", "Yearly", "NAS-1 – ether1", "Mbps", "No data yet"]:
        assert name in html
    # Daily legend: current = last point, average of the two, maximum from *_max
    daily = html[html.index("Daily"):html.index("Weekly")]
    assert ">3.00 Mbps<" in daily and ">2.00 Mbps<" in daily and ">5.00 Mbps<" in daily  # inbound
    assert ">1.50 Mbps<" in daily and ">1.00 Mbps<" in daily  # outbound current, average
    assert 'class="tg-in" d="M' in daily and 'class="tg-out" d="M' in daily
    assert "inbound average 2.00 Mbps, maximum 5.00 Mbps" in daily  # aria-label summary
    assert "#" not in html[html.index('<svg class="traffic-graph"'):html.index("</svg>")]  # colours come from CSS


def test_gap_breaks_the_line(graph):
    end = traffic.bucket_start(timezone.now(), 300)
    for k in (0, 1, 5):
        TrafficPoint.objects.create(graph=graph, resolution=300, ts=end - timedelta(seconds=300 * k),
                                    rx_avg=MB, tx_avg=MB, rx_max=MB, tx_max=MB, samples=1)
    daily = traffic.graphs_for(graph)[0]
    assert daily["area"].count("M") == 2 and daily["line"].count("M") == 2


def test_traffic_permissions(client, graph):
    client.force_login(make_user("comp", COMPLIANCE))
    assert client.get(reverse("nms:traffic", args=[graph.pk])).status_code == 403
    assert client.post(reverse("nms:traffic_add", args=[graph.nas.pk]), {"interface": "ether2"}).status_code == 403
    client.force_login(make_user("op", OPERATOR))
    assert client.post(reverse("nms:traffic_remove", args=[graph.pk])).status_code == 403
    assert client.get(reverse("nms:traffic_add", args=[graph.nas.pk])).status_code == 405


def test_operator_adds_graph_audited(client, nas):
    client.force_login(make_user("op", OPERATOR))
    resp = client.post(reverse("nms:traffic_add", args=[nas.pk]), {"interface": "sfp-sfpplus1"})
    graph = TrafficGraph.objects.get(nas=nas, interface="sfp-sfpplus1")
    assert resp.url == reverse("nms:traffic", args=[graph.pk])
    assert AuditLog.objects.filter(action="traffic.graph_add", object_id=str(graph.pk)).exists()
    client.post(reverse("nms:traffic_add", args=[nas.pk]), {"interface": "sfp-sfpplus1"})  # idempotent
    assert TrafficGraph.objects.count() == 1 and AuditLog.objects.filter(action="traffic.graph_add").count() == 1
    client.post(reverse("nms:traffic_add", args=[nas.pk]), {"interface": "  "})
    client.post(reverse("nms:traffic_add", args=[nas.pk]), {"interface": "x" * 65})
    assert TrafficGraph.objects.count() == 1


def test_admin_removes_graph_and_points(client, graph):
    make_points(graph)
    client.force_login(make_user("boss", ADMIN))
    resp = client.post(reverse("nms:traffic_remove", args=[graph.pk]))
    assert resp.url == reverse("nms:router", args=[graph.nas.pk])
    assert not TrafficGraph.objects.exists() and not TrafficPoint.objects.exists()
    assert AuditLog.objects.get(action="traffic.graph_remove").before["interface"] == "ether1"


def test_router_page_lists_interfaces(client, nas, graph, _no_live_router_api):
    from nms.models import DeviceMetric

    client.force_login(make_user("op", OPERATOR))
    html = client.get(reverse("nms:router", args=[nas.pk])).content.decode()
    assert "Router API not reachable" in html and reverse("nms:traffic", args=[graph.pk]) in html
    assert "Remove graph" not in html  # Admin only
    _no_live_router_api.assert_not_called()  # no metric yet: do not try the API
    DeviceMetric.objects.create(nas=nas, reachable=True, uptime_seconds=10, checked_at=timezone.now())
    _no_live_router_api.return_value = ["bridge1", "ether1"]
    html = client.get(reverse("nms:router", args=[nas.pk])).content.decode()
    assert "Interfaces read from the router now" in html and "bridge1" in html
    assert html.count("Graph this interface") == 1  # bridge1 only; ether1 is graphed
    client.force_login(make_user("boss", ADMIN))
    assert "Remove graph" in client.get(reverse("nms:router", args=[nas.pk])).content.decode()


def test_migrations_are_in_sync():
    call_command("makemigrations", "--check", "--dry-run", verbosity=0)


@pytest.mark.django_db
def test_nms_page_shows_one_daily_graph_per_router(client, graph):
    second = TrafficGraph.objects.create(nas=graph.nas, interface="ether2")
    now = timezone.now()
    feed(graph, now - timedelta(minutes=10), 0, 0)
    feed(graph, now - timedelta(minutes=5), 75_000_000, 37_500_000)  # 2 Mbps in, 1 Mbps out over 300 s
    client.force_login(make_user("op", OPERATOR))
    html = client.get(reverse("nms:status")).content.decode()
    assert reverse("nms:traffic", args=[graph.pk]) in html and "5-minute average" in html
    assert reverse("nms:traffic", args=[second.pk]) not in html  # only the first graph on this page
    assert 'class="tg-in"' in html


def test_day_bucket_follows_active_timezone():
    with timezone.override("UTC"):
        assert traffic.bucket_start(datetime(2026, 12, 1, 20, 30, tzinfo=UTC), 86400) == datetime(2026, 12, 1,
                                                                                                 tzinfo=UTC)
