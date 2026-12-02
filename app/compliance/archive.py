"""Archive Export: one .tar.zst with flows, syslog, radacct, Annex-B register, customer versions and the manifest."""

import io
import json
import os
import subprocess
import tarfile
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from customers.models import ANNEX_B_COLUMNS, CustomerVersion
from radius.models import RadAcct

from .annexa import NFDUMP_FORMAT, PKT
from .exports import write_csv, write_radacct_csv
from .forms import registered_customers
from .integrity import manifest_path

README = """icpanel compliance archive {date_from} to {date_to}
Created {created} (Asia/Karachi). nfdump used by the panel: {nfdump_version}

Contents
  flows/<router-ip>/YYYY/MM/DD/nfcapd.*   IPFIX flows (nfdump format)
  syslog/<router-ip>/YYYY-MM-DD.log[.gz] router syslog (srcnat "icnat" lines for syslog-source routers)
  radacct.csv                            PPPoE sessions overlapping the range
  customers-annex-b.csv                  Annex-B customer register at export time
  customer-versions.json                 every Annex-B snapshot with valid_from / valid_to
  integrity/manifest.log, radacct-*.csv  hash-chained integrity manifest and daily session exports

Query offline (install nfdump; times are local, run with TZ=Asia/Karachi):
  TZ=Asia/Karachi nfdump -R flows/<router-ip>/2026/12/01 -t 2026/12/01.10:00:00-2026/12/01.11:00:00 \\
      -o "{fmt}" "src ip 100.64.0.10"
  Public IP (NAT source):   "src xip 203.0.113.5 and src xport 40001"
  Destination:              "dst ip 142.250.1.1"
Then match the private IP to radacct.csv (same nasipaddress, acctstarttime <= flow start < acctstoptime)
and the username to customer-versions.json valid at the flow start.
"""


def _nfdump_version():
    try:
        out = subprocess.run(["nfdump", "-V"], capture_output=True, text=True, timeout=10, check=False)
        return (out.stdout or out.stderr).strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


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


def build_archive(job):
    out_dir = Path(settings.ICPANEL_ARCHIVE_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / f"icpanel-archive-{job.date_from}-{job.date_to}.tar.zst"
    part = final.with_name(final.name + ".part")
    days = [job.date_from + timedelta(days=i) for i in range((job.date_to - job.date_from).days + 1)]
    start = datetime.combine(job.date_from, time.min, tzinfo=PKT)
    end = datetime.combine(job.date_to + timedelta(days=1), time.min, tzinfo=PKT)
    flow_dir, syslog_dir = Path(settings.ICPANEL_FLOW_DIR), Path(settings.ICPANEL_SYSLOG_DIR)
    integrity_dir = Path(settings.ICPANEL_INTEGRITY_DIR)

    with tarfile.open(part, "w:zst") as tar:
        for router in sorted(p for p in flow_dir.glob("*") if p.is_dir()):
            for day in days:
                src = router / f"{day:%Y/%m/%d}"
                if src.is_dir():
                    tar.add(src, arcname=f"flows/{router.name}/{day:%Y/%m/%d}")
        for router in sorted(p for p in syslog_dir.glob("*") if p.is_dir()):
            for day in days:
                for src in (router / f"{day}.log", router / f"{day}.log.gz"):
                    if src.is_file():
                        tar.add(src, arcname=f"syslog/{router.name}/{src.name}")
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
            date_from=job.date_from, date_to=job.date_to, created=timezone.localtime().strftime("%Y-%m-%d %H:%M"),
            nfdump_version=_nfdump_version(), fmt=NFDUMP_FORMAT)))
    os.replace(part, final)
    return final
