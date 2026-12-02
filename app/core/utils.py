import ipaddress


def client_ip(request):
    """Client IP. nginx is the only peer (unix socket) and overwrites X-Real-IP with $remote_addr."""
    for value in (request.META.get("HTTP_X_REAL_IP"), request.META.get("REMOTE_ADDR")):
        try:
            return str(ipaddress.ip_address((value or "").strip()))
        except ValueError:
            continue
    return None


NAS_SYNC_ARGV = ["sudo", "-n", "/usr/local/sbin/icpanel-nas-sync"]


def run_nas_sync():
    """Run the root helper that rewrites ufw/chrony/nfcapd/FreeRADIUS from the database. Returns (ok, message)."""
    import subprocess

    try:
        result = subprocess.run(NAS_SYNC_ARGV, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"icpanel-nas-sync could not run: {exc}"
    if result.returncode != 0:
        return False, f"icpanel-nas-sync failed ({result.returncode}): {(result.stderr or result.stdout).strip()[:300]}"
    return True, "Firewall and services updated."


# Root helper that restarts allow-listed services and schedules a reboot. The helper keeps its own copy of this
# allow-list; the panel mirrors it so a bad key never reaches sudo. key -> (label, warning shown before restart)
SERVICE_CONTROL = "/usr/local/sbin/icpanel-service-control"
SERVICES = {
    "freeradius": ("FreeRADIUS", "Subscribers cannot log in for ~5 s."),
    "rsyslog": ("rsyslog (Router Logs)", ""),
    "chrony": ("chrony (NTP)", ""),
    "nginx": ("nginx", "This page will disconnect for a few seconds."),
    "icpanel-web": ("Panel web (gunicorn)", "This page will disconnect for a few seconds."),
    "icpanel-nms": ("NMS poller", ""),
    "icpanel-nfcapd": ("nfcapd (IPFIX)", ""),
    "network-log-server-receiver": ("Log server receiver (Alog)", ""),
    "network-log-server-worker": ("Log server worker (Alog)", ""),
    "redis-server": ("Redis", ""),
    "clickhouse-server": ("ClickHouse", ""),
    "postgresql": ("PostgreSQL", "The panel and RADIUS lose the database for a few seconds."),
}
UNKNOWN = "unknown"


def service_control(*args):
    """Run the service-control helper with an argv list (no shell). Returns (ok, stdout or an error message)."""
    import subprocess

    try:
        result = subprocess.run(["sudo", "-n", SERVICE_CONTROL, *args], capture_output=True, text=True, timeout=30,
                                check=False)
    except FileNotFoundError:
        return False, "The service control helper is not installed on this server."
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"icpanel-service-control could not run: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:300]
        return False, f"icpanel-service-control failed ({result.returncode}): {detail}"
    return True, result.stdout


def service_states():
    """{key: state} for every allow-listed service from `status` (`key=state` lines). Returns (states, error)."""
    states = dict.fromkeys(SERVICES, UNKNOWN)
    ok, out = service_control("status")
    if not ok:
        return states, out
    for line in out.splitlines():
        key, sep, state = (part.strip() for part in line.partition("="))
        if sep and key in states and state:
            states[key] = state[:20]
    return states, ""
