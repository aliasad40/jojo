"""Alert rules (design v2, NMS and alerts). Thresholds come from SiteSettings.rule(name)."""

import logging
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db.models import Max
from django.utils import timezone

from nms.alerts import open_alert, resolve_alert
from nms.models import Alert

log = logging.getLogger(__name__)

CRITICAL, WARNING = Alert.CRITICAL, Alert.WARNING
DISK_PATH = "/var"
OFFSITE_STAMP = Path("/var/lib/icpanel/offsite.stamp")


def hhmm(moment):
    return timezone.localtime(moment).strftime("%H:%M %Z")


def toggle(kind, bad, severity, message, nas=None):
    """Open the alert while `bad`, resolve it once the check passes."""
    if bad:
        open_alert(kind, severity, message, nas)
    else:
        resolve_alert(kind, nas)


def _streak(recent, n, pred):
    return len(recent) >= n and all(pred(m) for m in recent[:n])


def _dropped(base, cur, rules):
    drop = (base or 0) - cur
    return drop >= rules["ppp_drop_min_users"] and drop * 100 >= rules["ppp_drop_percent"] * base


# ---- per router -------------------------------------------------------------------------------------------------


def evaluate_router(nas, metric, site):
    """Apply the router rules to the newest DeviceMetric of `nas` (already saved)."""
    r = {k: site.rule(k) for k in (
        "router_down_polls", "interface_down_polls", "high_cpu_percent", "high_cpu_polls", "ppp_drop_percent",
        "ppp_drop_min_users", "ppp_drop_window_minutes", "clock_drift_seconds",
    )}
    depth = max(r["router_down_polls"], r["interface_down_polls"], r["high_cpu_polls"])
    recent = list(nas.metrics.filter(checked_at__lte=metric.checked_at)[:depth])  # newest first

    if not metric.reachable:
        n = r["router_down_polls"]
        open_now = Alert.objects.filter(kind="router_down", nas=nas, resolved_at__isnull=True).exists()
        if not open_now and _streak(recent, n, lambda m: not m.reachable):  # open once; "since" never moves
            open_alert("router_down", CRITICAL, f"{nas.name} Router down since {hhmm(_down_since(nas, metric))}", nas)
        return
    resolve_alert("router_down", nas)
    if metric.uptime_seconds is None:  # ping only, API failed: nothing else to judge
        return

    _check_reboot(nas, metric)

    n = r["interface_down_polls"]
    down = [i for i in nas.interface_list if _streak(recent, n, lambda m, i=i: m.interfaces.get(i) is False)]
    if down:
        open_alert("interface_down", CRITICAL, f"{nas.name} Interface down: {', '.join(down)}", nas)
    elif _streak(recent, n, lambda m: m.uptime_seconds is not None
                 and not any(m.interfaces.get(i) is False for i in nas.interface_list)):
        resolve_alert("interface_down", nas)  # n good polls in a row, so a flapping link does not re-notify

    pct, n = r["high_cpu_percent"], r["high_cpu_polls"]
    if _streak(recent, n, lambda m: m.cpu is not None and m.cpu > pct):
        open_alert("high_cpu", WARNING, f"{nas.name} CPU above {pct}% for {n} polls ({metric.cpu}%)", nas)
    elif _streak(recent, n, lambda m: m.cpu is not None and m.cpu <= pct):
        resolve_alert("high_cpu", nas)

    if metric.ppp_active is not None:
        _check_ppp(nas, metric, r)

    drift_ms = r["clock_drift_seconds"] * 1000
    off = metric.clock_offset_ms
    if metric.ntp_synced is False:
        open_alert("router_clock", WARNING, f"{nas.name} Router clock not synchronised (NTP)", nas)
    elif off is not None and abs(off) > drift_ms:
        open_alert("router_clock", WARNING, f"{nas.name} Router clock off by {off / 1000:.1f} s", nas)
    elif metric.ntp_synced or off is not None:
        resolve_alert("router_clock", nas)


def _down_since(nas, metric):
    """Time of the first unreachable poll of the current outage."""
    up = nas.metrics.filter(reachable=True, checked_at__lt=metric.checked_at).first()
    rows = nas.metrics.filter(checked_at__lte=metric.checked_at)
    if up:
        rows = rows.filter(checked_at__gt=up.checked_at)
    return rows.order_by("checked_at").values_list("checked_at", flat=True).first()


def _check_reboot(nas, metric):
    prev = nas.metrics.filter(checked_at__lt=metric.checked_at, uptime_seconds__isnull=False).first()
    if not prev or metric.uptime_seconds >= prev.uptime_seconds:
        resolve_alert("router_rebooted", nas)
        return
    boot = metric.checked_at - timedelta(seconds=metric.uptime_seconds)
    open_alert("router_rebooted", WARNING, f"{nas.name} Router rebooted at {hhmm(boot)}", nas)
    try:
        from radius.services import close_sessions_for_reboot  # lazy: radius imports nothing from nms

        closed = close_sessions_for_reboot(nas, boot)
        log.info("nms: %s rebooted, closed %s open sessions", nas.name, closed)
    except Exception:
        log.exception("nms: closing sessions after reboot of %s failed", nas.name)


def _check_ppp(nas, metric, r):
    window = timedelta(minutes=r["ppp_drop_window_minutes"])
    cur = metric.ppp_active

    def peak(before):
        rows = nas.metrics.filter(checked_at__gte=before - window, checked_at__lt=before)
        return rows.aggregate(m=Max("ppp_active"))["m"]

    base = peak(metric.checked_at)
    if base and _dropped(base, cur, r):
        open_alert("ppp_drop", CRITICAL, f"{nas.name} PPPoE users dropped from {base} to {cur}", nas)
        return
    alert = Alert.objects.filter(kind="ppp_drop", nas=nas, resolved_at__isnull=True).first()
    if alert:  # stays open until users come back near the count before the drop
        base = peak(alert.started_at)
        if not base or not _dropped(base, cur, r):
            resolve_alert("ppp_drop", nas)


# ---- server -----------------------------------------------------------------------------------------------------


def _run(argv):
    """CompletedProcess, or None when the tool is missing or hangs."""
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _active(unit):
    proc = _run(["systemctl", "is-active", "--quiet", unit])
    return proc is not None and proc.returncode == 0


def _age(path):
    try:
        return timezone.now().timestamp() - path.stat().st_mtime
    except OSError:
        return None


def _newest_age(paths):
    ages = [a for a in (_age(p) for p in paths if p.is_file()) if a is not None]
    return min(ages) if ages else None


def check_radius():
    from radius.services import selftest  # lazy, written by the radius app

    if not _active("freeradius"):
        open_alert("radius_down", CRITICAL, "RADIUS down: freeradius service is not active")
    else:
        # Second try: one reply slower than radclient's 3 s timeout is a slow server, not a down one.
        toggle("radius_down", not (selftest() or selftest()), CRITICAL, "RADIUS down: self-test login failed")


def check_disk(site):
    usage = shutil.disk_usage(DISK_PATH)
    pct = usage.used * 100 / usage.total
    msg = f"Disk {DISK_PATH} {pct:.0f}% full"
    if pct >= site.rule("disk_critical_percent"):
        open_alert("disk", CRITICAL, msg)
    else:
        toggle("disk", pct >= site.rule("disk_warning_percent"), WARNING, msg)


SERVER_CLOCK_MAX_OFFSET = 5  # seconds; chrony keeps a synced server within milliseconds


def check_server_clock():
    """Synced upstream AND close to it: chrony says "Normal" while it slowly slews away an hours-wrong clock."""
    proc = _run(["chronyc", "-n", "tracking"])
    out = proc.stdout if proc is not None and proc.returncode == 0 else ""
    offset = re.search(r"System time\s*:\s*([\d.]+) seconds (fast|slow)", out)
    local = re.search(r"Reference ID\s*:\s*(7F7F0101|LOCAL)", out)  # locked to its own clock, not upstream
    if not re.search(r"Leap status\s*:\s*Normal", out) or local:
        msg = "Server clock not synchronised upstream (chrony)"
    elif offset is None or float(offset[1]) > SERVER_CLOCK_MAX_OFFSET:
        msg = f"Server clock is {offset[1] if offset else '?'} s {offset[2] if offset else 'off'} of NTP time (chrony)"
    else:
        msg = ""
    toggle("server_clock", bool(msg), CRITICAL, msg or "Server clock synchronised")


def check_backup(site):
    if not site.backup_alerts:  # switched off in Settings: backups still run, no alarm
        resolve_alert("backup_stale")
        return
    hours = site.rule("backup_stale_hours")
    age = _newest_age(Path(settings.ICPANEL_BACKUP_DIR).glob("*"))
    toggle("backup_stale", age is None or age > hours * 3600, WARNING, f"No successful backup in {hours} hours")


def check_offsite(site):
    if not site.backup_alerts:
        resolve_alert("offsite_stale")
        return
    hours = site.rule("offsite_stale_hours")
    age = _age(OFFSITE_STAMP)
    bad = bool(site.offsite_target) and (age is None or age > hours * 3600)
    toggle("offsite_stale", bad, WARNING, f"No successful off-site sync in {hours} hours")


def server_checks(site, with_radius=True):
    """Run every server check; one failing check is logged and does not stop the others."""
    checks = [lambda: check_disk(site), check_server_clock,
              lambda: check_backup(site), lambda: check_offsite(site)]
    if with_radius:
        checks.insert(0, check_radius)
    for check in checks:
        try:
            check()
        except Exception:
            log.exception("nms: server check failed")
