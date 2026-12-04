from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from compliance.archive import archive_paths, build_archive
from compliance.models import ArchiveJob
from core.audit import audit

STALE_AFTER = timedelta(hours=6)  # icpanel-jobs.service TimeoutStartSec; a longer `running` job was killed


class Command(BaseCommand):
    help = "Process pending Archive Export jobs (icpanel-jobs.timer, every minute)."

    def handle(self, *args, **options):
        failed = 0
        # A worker killed mid-build (reboot, timeout) leaves its job `running` and a .part file forever.
        for job in ArchiveJob.objects.filter(status="running", created_at__lt=timezone.now() - STALE_AFTER):
            archive_paths(job)[1].unlink(missing_ok=True)
            if ArchiveJob.objects.filter(pk=job.pk, status="running").update(
                    status="failed", error="interrupted (worker stopped or rebooted); request it again",
                    finished_at=timezone.now()):
                self.stderr.write(f"job {job.pk} was stuck in running; marked failed")
                failed += 1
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
                failed += 1
                continue
            ArchiveJob.objects.filter(pk=job.pk).update(
                status="done", path=str(path), size_bytes=path.stat().st_size, finished_at=timezone.now())
            audit(None, "compliance.archive_built", obj=job, after={"path": str(path)})
            self.stdout.write(f"job {job.pk}: {path}")
        if failed:  # non-zero exit: OnFailure= raises the panel's "Job failed" alert
            raise CommandError(f"{failed} archive job(s) failed")
