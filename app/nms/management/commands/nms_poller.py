"""NMS loop (icpanel-nms.service): poll routers and traffic counters, rules, server checks, notifications, cleanup."""

import logging
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from core.middleware import activate_site_timezone
from core.models import SiteSettings
from nms import collector, notify, rules, traffic
from nms.alerts import resolve_alert
from nms.models import Alert, DeviceMetric

log = logging.getLogger(__name__)

INTERVAL = 60
RADIUS_EVERY = 300
PURGE_EVERY = 3600
KEEP_METRICS = timedelta(days=7)


def poll_routers(site):
    from radius.models import Nas

    routers = list(Nas.objects.filter(is_active=True).prefetch_related("traffic_graphs"))
    graphs = {nas.pk: list(nas.traffic_graphs.all()) for nas in routers}
    # Network reads run in parallel (no DB in threads), so a few dead routers do not stretch the loop past 60 s.
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [(nas, pool.submit(collector.read_router, nas, {g.interface for g in graphs[nas.pk]}))
                   for nas in routers]
    for nas, future in futures:
        try:
            data = future.result()
            counters, counters_at = data.pop("counters", None), data.pop("counters_at", None)
            metric = DeviceMetric.objects.create(nas=nas, checked_at=timezone.now(), **data)
            rules.evaluate_router(nas, metric, site)
            if counters is not None:  # API read failed: keep the old counters, the gap rule handles long outages
                for graph in graphs[nas.pk]:
                    traffic.record(graph, counters, counters_at)
        except Exception:
            log.exception("nms: polling %s failed", nas.name)
    for alert in Alert.objects.filter(nas__is_active=False, resolved_at__isnull=True):
        resolve_alert(alert.kind, alert.nas)


def purge_traffic(state):
    """Traffic retention runs once an hour, not every poll."""
    now = time.monotonic()
    if now - state.get("purge_at", -PURGE_EVERY) >= PURGE_EVERY:
        state["purge_at"] = now
        traffic.purge()


def run_cycle(state):
    """One poll cycle. `state` keeps the time of the last RADIUS self-test between cycles."""
    close_old_connections()
    site = SiteSettings.load()
    activate_site_timezone(site.timezone)  # alert texts, notifications and daily traffic buckets use the panel zone
    now = time.monotonic()
    with_radius = now - state.get("radius_at", -RADIUS_EVERY) >= RADIUS_EVERY
    if with_radius:
        state["radius_at"] = now
    for step in (lambda: poll_routers(site), lambda: rules.server_checks(site, with_radius), notify.send_pending,
                 lambda: DeviceMetric.objects.filter(checked_at__lt=timezone.now() - KEEP_METRICS).delete(),
                 lambda: purge_traffic(state)):
        try:
            step()
        except Exception:  # e.g. database restart: log and try again next cycle
            log.exception("nms: poll step failed")


class Command(BaseCommand):
    help = "Run the NMS poller forever (every 60 s). Stops cleanly on SIGTERM."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run a single cycle and exit")

    def handle(self, *args, once=False, **options):
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        state = {}
        while not stop.is_set():
            started = time.monotonic()
            run_cycle(state)
            if once:
                break
            stop.wait(max(1.0, INTERVAL - (time.monotonic() - started)))
        log.info("nms: poller stopped")
