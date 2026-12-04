"""Auto-update: check GitHub for a newer release, record it for the login banner, and (when enabled)
trigger the privileged apply. The apply/rollback itself runs as root in installer/selfupdate.sh."""

import json
import logging
import urllib.request
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from core.models import SiteSettings
from core.version import current_version

log = logging.getLogger(__name__)

GITHUB_REPO = "aliasad40/jojo"
LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"


def _status_file():
    return Path(settings.ICPANEL_STATE_DIR) / "update-status.json"


def _parse(v):
    # shortcut: compare numeric dotted parts only; any pre-release/suffix is ignored. Fine for v1.2.3 tags.
    parts = [int("".join(c for c in p if c.isdigit()) or 0) for p in str(v).lstrip("vV").split(".")]
    return tuple(parts) or (0,)


def is_newer(candidate, installed):
    a, b = _parse(candidate), _parse(installed)
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def fetch_latest(timeout=10):
    """Latest GitHub release as {version, notes, url}, or None (no releases, offline, or any error)."""
    req = urllib.request.Request(
        LATEST_URL, headers={"User-Agent": "icpanel-updater", "Accept": "application/vnd.github+json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https GitHub host
            data = json.load(resp)
    except (OSError, ValueError) as exc:
        log.warning("update check failed: %s", type(exc).__name__)
        return None
    tag = str(data.get("tag_name", "")).lstrip("vV")
    if not tag:
        return None
    return {"version": tag, "notes": str(data.get("body", ""))[:4000], "url": str(data.get("html_url", ""))}


def write_status(status):
    try:
        path = _status_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(status), encoding="utf-8")
    except OSError as exc:
        log.warning("could not write update status: %s", type(exc).__name__)


def read_status():
    """Last check's result, with `current`/`available` recomputed: an update since the check makes it stale."""
    try:
        status = json.loads(_status_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    status["current"] = current_version()
    status["available"] = bool(status.get("latest") and is_newer(status["latest"], status["current"]))
    return status


def _failed_before(version):
    """This version already failed and was rolled back: don't auto-retry it every hour (Update now still can)."""
    try:
        state = settings.ICPANEL_UPDATE_STATE.read_text(encoding="utf-8")
    except OSError:
        return False
    return state.startswith(f"failed Update to {version} failed")


def check():
    """Compare installed vs latest, record it, and auto-apply when the setting is on. Returns the status."""
    current = current_version()
    latest = fetch_latest()
    available = bool(latest and is_newer(latest["version"], current))
    status = {
        "current": current,
        "checked_at": timezone.now().isoformat(),
        "latest": latest["version"] if latest else None,
        "notes": latest["notes"] if latest else "",
        "url": latest["url"] if latest else "",
        "available": available,
    }
    if available and SiteSettings.load().auto_update and not _failed_before(latest["version"]):
        from core.utils import service_control

        ok, msg = service_control("self-update", latest["version"])
        status["apply_triggered"] = ok
        status["apply_message"] = msg
    write_status(status)
    return status
