from django.core.management.base import BaseCommand
from django.utils import timezone

from compliance.archive import build_archive
from compliance.models import ArchiveJob
from core.audit import audit


class Command(BaseCommand):
    help = "Process pending Archive Export jobs (icpanel-jobs.timer, every minute)."

    def handle(self, *args, **options):
        for job in ArchiveJob.objects.filter(status="pending").order_by("created_at"):
            # Claim atomically so two overlapping timer runs never build the same job.
            if not ArchiveJob.objects.filter(pk=job.pk, status="pending").update(status="running"):
                continue
            try:
                path = build_archive(job)
            except Exception as exc:  # any failure is recorded on the job
                ArchiveJob.objects.filter(pk=job.pk).update(
                    status="failed", error=str(exc)[:2000], finished_at=timezone.now())
                self.stderr.write(f"job {job.pk} failed: {exc}")
                continue
            ArchiveJob.objects.filter(pk=job.pk).update(
                status="done", path=str(path), size_bytes=path.stat().st_size, finished_at=timezone.now())
            audit(None, "compliance.archive_built", obj=job, after={"path": str(path)})
            self.stdout.write(f"job {job.pk}: {path}")
