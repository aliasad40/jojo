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
