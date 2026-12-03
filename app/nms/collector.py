"""Read one MikroTik over ICMP and the read-only RouterOS API. No database access, so it can run in threads."""

import logging
import re
import ssl
import subprocess

import librouteros
from django.utils import timezone

log = logging.getLogger(__name__)

API_TIMEOUT = 5
# RouterOS v6/v7 field names for /system/ntp/client are confirmed in Phase 0; until then try each candidate.
NTP_FIELDS = {
    "status": ("status",),  # v6.45+ and v7: "synchronized" when locked
    "offset": ("system-offset", "last-adjustment"),  # v7, v6
}
NTP_SYNCED = {"synchronized"}

_UPTIME_RE = re.compile(r"(\d+)([wdhms])")
_UPTIME_UNITS = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
_OFFSET_RE = re.compile(r"(-?\d+(?:\.\d+)?)(ns|us|ms|s)")
_OFFSET_MS = {"ns": 1e-6, "us": 1e-3, "ms": 1, "s": 1000}


def parse_uptime(value):
    """RouterOS API uptime '1w2d3h4m5s' -> seconds. None if unparseable."""
    if isinstance(value, int):
        return value
    value = str(value or "").strip()
    parts = _UPTIME_RE.findall(value)
    if not parts or "".join(n + u for n, u in parts) != value:
        return None
    return sum(int(n) * _UPTIME_UNITS[u] for n, u in parts)


def parse_offset_ms(value):
    """'-1.5ms', '2ms300us', '1s' -> milliseconds (int). None if unparseable."""
    parts = _OFFSET_RE.findall(str(value or "").strip())
    if not parts:
        return None
    sign = -1 if str(value).strip().startswith("-") else 1
    return round(sign * sum(abs(float(n)) * _OFFSET_MS[u] for n, u in parts))


def _first(row, names):
    return next((row[n] for n in names if n in row), None)


def ping(ip):
    try:
        return subprocess.run(["ping", "-c", "1", "-W", "2", ip], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def connect_api(nas):
    kwargs = {"timeout": API_TIMEOUT, "port": nas.api_port}
    if nas.api_tls:
        ctx = ssl.create_default_context()
        # RouterOS api-ssl normally runs with a self-signed or no certificate on the LAN link.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.set_ciphers("DEFAULT:ADH:@SECLEVEL=0")
        kwargs["ssl_wrapper"] = ctx.wrap_socket
    return librouteros.connect(nas.ip, nas.api_user, nas.api_password, **kwargs)


def parse_ntp(row):
    """(ntp_synced, offset_ms) from one /system/ntp/client row; None where unknown."""
    if row.get("enabled") is False:
        return False, None
    status = _first(row, NTP_FIELDS["status"])
    synced = None if status is None else str(status).lower() in NTP_SYNCED
    offset = _first(row, NTP_FIELDS["offset"])
    return synced, (None if offset is None else parse_offset_ms(offset))


def read_router(nas, traffic=()):
    """Return DeviceMetric field values for one router. Never raises for network/API errors.

    `traffic` names interfaces whose byte counters are wanted: they come back as
    data["counters"] = {name: (rx_bytes, tx_bytes)} with data["counters_at"] (absent when the API read failed).
    """
    data = {"reachable": ping(nas.ip), "interfaces": {}}
    try:
        api = connect_api(nas)
    except Exception as exc:  # connection refused, timeout, login failure, TLS error
        log.warning("nms: API connect to %s (%s) failed: %s", nas.name, nas.ip, type(exc).__name__)
        return data
    try:
        res = next(iter(api.path("system", "resource")), {})
        total, free = res.get("total-memory"), res.get("free-memory")
        data.update(
            reachable=True,
            cpu=res.get("cpu-load"),
            memory=round((total - free) * 100 / total) if total and free is not None else None,
            uptime_seconds=parse_uptime(res.get("uptime")),
        )
        rows = list(api.path("interface"))
        running = {i.get("name"): bool(i.get("running")) for i in rows}
        data["interfaces"] = {name: running.get(name, False) for name in nas.interface_list}
        if traffic:
            data["counters_at"] = timezone.now()
            data["counters"] = {i["name"]: (int(i["rx-byte"]), int(i["tx-byte"])) for i in rows
                                if i.get("name") in traffic and i.get("rx-byte") is not None
                                and i.get("tx-byte") is not None}
        # shortcut: counts by iterating /ppp/active; switch to "print count-only" if a router has 5000+ sessions.
        data["ppp_active"] = sum(1 for _ in api.path("ppp", "active"))
        ntp = next(iter(api.path("system", "ntp", "client")), {})
        data["ntp_synced"], data["clock_offset_ms"] = parse_ntp(ntp)
        clock = next(iter(api.path("system", "clock")), {})
        data["router_clock"] = " ".join(v for v in (clock.get("date"), clock.get("time"),
                                                     clock.get("time-zone-name")) if v)
    except Exception as exc:  # a partial read still keeps what was collected
        log.warning("nms: API read from %s failed: %s", nas.name, type(exc).__name__)
    finally:
        try:
            api.close()
        except Exception:  # noqa: S110 - socket already gone
            pass
    return data


def interface_names(nas):
    """Static (non-dynamic) interface names from the router, or None when the API is not reachable."""
    try:
        api = connect_api(nas)
    except Exception as exc:  # connection refused, timeout, login failure, TLS error
        log.info("nms: API connect to %s failed: %s", nas.name, type(exc).__name__)
        return None
    try:
        # Dynamic entries (one per PPPoE session on a BRAS) are skipped: thousands, and renamed every login.
        return sorted(i["name"] for i in api.path("interface") if i.get("name") and not i.get("dynamic"))
    except Exception as exc:
        log.info("nms: interface list from %s failed: %s", nas.name, type(exc).__name__)
        return None
    finally:
        try:
            api.close()
        except Exception:  # noqa: S110 - socket already gone
            pass
