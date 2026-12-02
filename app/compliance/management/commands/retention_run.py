import shutil
from datetime import date, datetime, time, timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from compliance.annexa import PKT
from compliance.integrity import MIN_RETENTION_DAYS, retention_days
from compliance.models import ArchiveJob, RadAcctExport
from radius.models import RadAcct

MIN_DAYS = MIN_RETENTION_DAYS


def _date(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


class Command(BaseCommand):
    help = "Daily 01:00: delete flows, syslog, integrity CSVs, radacct and archives older than 400 days."

    def handle(self, *args, **options):
        today = timezone.localdate()
        cutoff = today - timedelta(days=retention_days())
        if (today - cutoff).days < MIN_DAYS:
            raise CommandError("retention cutoff younger than 400 days; refusing")

        def expired(d):
            return d is not None and d < cutoff

        removed = 0
        for day_dir in Path(settings.ICPANEL_FLOW_DIR).glob("*/*/*/*"):
            d = _date("-".join(day_dir.parts[-3:]))
            if day_dir.is_dir() and expired(d):
                shutil.rmtree(day_dir)
                removed += 1
        for f in Path(settings.ICPANEL_SYSLOG_DIR).glob("*/*.log*"):
            if expired(_date(f.name[:10])):
                f.unlink()
                removed += 1
        for f in Path(settings.ICPANEL_INTEGRITY_DIR).glob("radacct-*.csv"):
            if expired(_date(f.name[8:18])):
                f.unlink()
                removed += 1

        cutoff_dt = datetime.combine(cutoff, time.min, tzinfo=PKT)
        sessions, _ = RadAcct.objects.filter(acctstoptime__lt=cutoff_dt).delete()
        RadAcctExport.objects.filter(day__lt=cutoff).delete()  # their CSVs were removed above
        for job in ArchiveJob.objects.filter(created_at__lt=cutoff_dt).exclude(path=""):
            Path(job.path).unlink(missing_ok=True)
            job.path = ""
            job.save(update_fields=["path"])
            removed += 1
        self.stdout.write(f"cutoff {cutoff}: {removed} files/dirs, {sessions} radacct rows deleted")
