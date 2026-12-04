"""Hash-chained integrity manifest: one JSON object per line, each with prev_hash = sha256 of the previous line."""

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from core.audit import audit
from core.models import AuditLog

GENESIS = "0" * 64
MIN_RETENTION_DAYS = 400  # PECA 2016 s.32 minimum (1 year) plus margin; never lower
# External anchor: the chain head is also written to the append-only AuditLog, so truncating the manifest's tail
# or rewriting the whole chain no longer verifies. A reset (go-live IPDR purge) starts a new anchor series.
ANCHOR, ANCHOR_RESET = "integrity.anchor", "integrity.anchor_reset"


def retention_days():
    """Effective retention: ICPANEL_RETENTION_DAYS, never below MIN_RETENTION_DAYS (same rule as retention_run)."""
    return max(settings.ICPANEL_RETENTION_DAYS, MIN_RETENTION_DAYS)


def manifest_path():
    return Path(settings.ICPANEL_INTEGRITY_DIR) / "manifest.log"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def line_hash(line):
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def read_lines(path):
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def dates_in_manifest(path):
    return {json.loads(line).get("date") for line in read_lines(path) if line.strip()}


def append_entries(path, entries):
    """Append entries (dicts) to the chain. Opened in append mode so `chattr +a` keeps working."""
    lines = read_lines(path)
    prev = line_hash(lines[-1]) if lines else GENESIS
    with open(path, "a", encoding="utf-8") as fh:
        for entry in entries:
            line = json.dumps({**entry, "prev_hash": prev}, sort_keys=True)
            fh.write(line + "\n")
            prev = line_hash(line)


def anchor(path, day):
    """Record the manifest head (line count + hash of the last line) after `day` was appended."""
    lines = read_lines(path)
    audit(None, ANCHOR, after={"date": str(day), "lines": len(lines), "head": line_hash(lines[-1])})


def reset_anchor(reason):
    audit(None, ANCHOR_RESET, after={"reason": reason})


def check_anchors(lines):
    """Problems: manifest shorter than / different from the last anchored head, or an anchored day missing."""
    reset = AuditLog.objects.filter(action=ANCHOR_RESET).order_by("-pk").values_list("pk", flat=True).first()
    anchors = AuditLog.objects.filter(action=ANCHOR, pk__gt=reset or 0).order_by("pk").values_list("after", flat=True)
    anchors = [a for a in anchors if isinstance(a, dict)]
    if not anchors:
        return []
    problems = []
    last = anchors[-1]
    n = last.get("lines", 0)
    if not 0 < n <= len(lines) or line_hash(lines[n - 1]) != last.get("head"):
        problems.append(f"manifest head does not match the anchor of {last.get('date')} "
                        f"({len(lines)} lines, anchored {n}): truncated or rewritten")
    elif len(lines) > n:
        problems.append(f"{len(lines) - n} manifest line(s) after the last anchor ({last.get('date')}) "
                        "are not anchored")
    present = set()
    for line in lines:
        try:
            present.add(json.loads(line).get("date"))
        except ValueError:
            pass
    missing = sorted({a.get("date") for a in anchors} - present)
    if missing:
        problems.append(f"anchored day(s) missing from the manifest: {', '.join(missing)}")
    return problems


def verify(path):
    """Problems found: broken chain, changed file, a missing file not yet past retention, or an anchor mismatch."""
    problems = check_anchors(read_lines(path))
    expired_before = timezone.localdate() - timedelta(days=retention_days())
    prev = GENESIS
    for n, line in enumerate(read_lines(path), start=1):
        try:
            entry = json.loads(line)
        except ValueError:
            problems.append(f"line {n}: not JSON")
            prev = line_hash(line)
            continue
        if entry.get("prev_hash") != prev:
            problems.append(f"line {n}: hash chain broken (edited or removed line before it)")
        prev = line_hash(line)
        file = Path(entry.get("file", ""))
        if not file.is_file():
            if date.fromisoformat(entry["date"]) >= expired_before:
                problems.append(f"line {n}: missing {file}")
        elif sha256_file(file) != entry.get("sha256"):
            problems.append(f"line {n}: hash mismatch {file}")
    return problems
