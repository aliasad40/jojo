"""Archive Export: one .tar.zst with radacct, the Annex-B register, customer versions and the integrity manifest."""

import io
import json
import os
import tarfile
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from customers.models import ANNEX_B_COLUMNS, CustomerVersion
from radius.models import RadAcct

from .annexa import PKT
from .exports import write_csv, write_radacct_csv
from .forms import registered_customers
from .integrity import manifest_path

README = """icpanel compliance archive {date_from} to {date_to}
Created {created} (Asia/Karachi).

Contents
  radacct.csv                            PPPoE sessions overlapping the range
  customers-annex-b.csv                  Annex-B customer register at export time
  customer-versions.json                 every Annex-B snapshot with valid_from / valid_to
  integrity/manifest.log, radacct-*.csv  hash-chained integrity manifest and daily session exports

Times in radacct.csv and integrity/radacct-*.csv are UTC (written with +00:00); Pakistan time (PKT) is UTC+5.

NAT logs (Annex-A) are not in this file: they are in the log server (Alog, ClickHouse) and its monthly
archive in /var/backups/network-log-server/archive. To attribute a NAT line offline, match its private IP
to radacct.csv (same nasipaddress, acctstarttime <= line time < acctstoptime) and the username to
customer-versions.json valid at that time.
"""


def _add_text(tar, name, write):
    """Spool a generated file to disk (radacct can be large), then add it to the tar."""
    with tempfile.TemporaryFile() as tmp:
        text = io.TextIOWrapper(tmp, encoding="utf-8", newline="")
        write(text)
        text.flush()
        info = tarfile.TarInfo(name)
        info.size = tmp.tell()
        info.mtime = int(timezone.now().timestamp())
        tmp.seek(0)
        tar.addfile(info, tmp)
        text.detach()


def archive_paths(job):
    """(final, part) file paths. job.pk in the name: two jobs for the same range never share (or expire) a file."""
    final = Path(settings.ICPANEL_ARCHIVE_DIR) / f"icpanel-archive-{job.date_from}-{job.date_to}-{job.pk}.tar.zst"
    return final, final.with_name(final.name + ".part")


def build_archive(job):
    Path(settings.ICPANEL_ARCHIVE_DIR).mkdir(parents=True, exist_ok=True)
    final, part = archive_paths(job)
    days = [job.date_from + timedelta(days=i) for i in range((job.date_to - job.date_from).days + 1)]
    start = datetime.combine(job.date_from, time.min, tzinfo=PKT)
    end = datetime.combine(job.date_to + timedelta(days=1), time.min, tzinfo=PKT)
    integrity_dir = Path(settings.ICPANEL_INTEGRITY_DIR)

    with tarfile.open(part, "w:zst") as tar:
        if manifest_path().is_file():
            tar.add(manifest_path(), arcname="integrity/manifest.log")
        for day in days:
            src = integrity_dir / f"radacct-{day}.csv"
            if src.is_file():
                tar.add(src, arcname=f"integrity/{src.name}")

        sessions = RadAcct.objects.filter(acctstarttime__lt=end).filter(
            Q(acctstoptime__isnull=True) | Q(acctstoptime__gte=start)
        ).order_by("radacctid")
        _add_text(tar, "radacct.csv", lambda fh: write_radacct_csv(fh, sessions))
        register = ([c.annex_b_snapshot()[k] for k, _ in ANNEX_B_COLUMNS]
                    for c in registered_customers().select_related("area", "city", "district").iterator())
        _add_text(tar, "customers-annex-b.csv",
                  lambda fh: write_csv(fh, [label for _, label in ANNEX_B_COLUMNS], register))
        versions = list(CustomerVersion.objects.values(
            "customer__customer_id", "snapshot", "valid_from", "valid_to").order_by("customer_id", "valid_from"))
        _add_text(tar, "customer-versions.json", lambda fh: json.dump(versions, fh, default=str, indent=1))
        _add_text(tar, "README.txt", lambda fh: fh.write(README.format(
            date_from=job.date_from, date_to=job.date_to, created=timezone.localtime().strftime("%Y-%m-%d %H:%M"))))
    os.chmod(part, 0o640)  # nginx (group of the archive dir) sends downloads via X-Accel-Redirect
    os.replace(part, final)
    return final
