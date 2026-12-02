import csv
import gzip
import os
import shutil
import subprocess
from datetime import date, datetime, time, timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from compliance.annexa import PKT
from compliance.exports import RADACCT_FIELDS, write_csv
from compliance.integrity import append_entries, dates_in_manifest, manifest_path, sha256_file
from compliance.models import RadAcctExport
from radius.models import RadAcct


def gzip_keep_mtime(src):
    dst = src.with_name(src.name + ".gz")
    st = src.stat()
    with open(src, "rb") as fi, gzip.open(dst, "wb") as fo:
        shutil.copyfileobj(fi, fo)
    os.utime(dst, (st.st_atime, st.st_mtime))
    src.unlink()
    return dst


def seed_exported(integrity_dir):
    """First run after upgrade: rows already in an existing radacct CSV (old stop-day export) count as exported."""
    marks = {}
    for path in sorted(integrity_dir.glob("radacct-*.csv")):
        day = date.fromisoformat(path.name[8:18])
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if row.get("radacctid", "").isdigit():
                    marks.setdefault(int(row["radacctid"]), day)
    RadAcctExport.objects.bulk_create([RadAcctExport(radacctid=k, day=v) for k, v in marks.items()],
                                      batch_size=5000, ignore_conflicts=True)


class Command(BaseCommand):
    help = "Daily 00:30 as root: gzip yesterday's syslog, export closed radacct, hash files into the manifest."

    def add_arguments(self, parser):
        parser.add_argument("--date", type=date.fromisoformat, help="Day to process (default: yesterday, PKT)")

    def handle(self, *args, date=None, **options):
        day = date or timezone.localdate() - timedelta(days=1)
        integrity_dir = Path(settings.ICPANEL_INTEGRITY_DIR)
        integrity_dir.mkdir(parents=True, exist_ok=True)
        manifest = manifest_path()
        if str(day) in dates_in_manifest(manifest):
            self.stdout.write(f"{day} already in manifest; nothing to do")
            return

        syslog_files = []
        for router in sorted(Path(settings.ICPANEL_SYSLOG_DIR).glob("*")):
            plain, gz = router / f"{day}.log", router / f"{day}.log.gz"
            if plain.is_file():
                syslog_files.append(gzip_keep_mtime(plain))
            elif gz.is_file():
                syslog_files.append(gz)

        if not RadAcctExport.objects.exists():
            seed_exported(integrity_dir)
        # Rows closed during the day plus rows closed since the last run with an earlier, back-dated stop time
        # (reboot close, late Accounting-Stop): every closed row lands in exactly one manifested CSV.
        end = datetime.combine(day, time.min, tzinfo=PKT) + timedelta(days=1)
        closed = RadAcct.objects.filter(acctstoptime__lt=end).exclude(
            radacctid__in=RadAcctExport.objects.values("radacctid"))
        csv_path = integrity_dir / f"radacct-{day}.csv"
        flow_files = sorted(
            p for p in Path(settings.ICPANEL_FLOW_DIR).glob(f"*/{day:%Y/%m/%d}/*") if p.is_file()
        )
        files = [*flow_files, *syslog_files, csv_path]
        with transaction.atomic():  # markers commit only with the manifest entry: a crash re-exports, never loses
            rows = list(closed.order_by("radacctid").values_list(*RADACCT_FIELDS))  # radacctid first
            with open(csv_path, "w", encoding="utf-8", newline="") as fh:
                write_csv(fh, RADACCT_FIELDS, rows)
            RadAcctExport.objects.bulk_create([RadAcctExport(radacctid=r[0], day=day) for r in rows],
                                              batch_size=5000)
            append_entries(manifest, [
                {"date": str(day), "file": str(p), "sha256": sha256_file(p), "size": p.stat().st_size} for p in files
            ])
        try:
            subprocess.run(["chattr", "+a", str(manifest)], capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            pass  # not Linux / no chattr: the hash chain still detects edits
        self.stdout.write(f"{day}: {len(files)} files hashed")
