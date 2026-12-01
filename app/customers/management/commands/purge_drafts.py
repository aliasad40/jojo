"""Delete abandoned wizard drafts and CNIC pictures that no customer points to (runs daily with retention)."""

from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.audit import audit
from customers.models import Customer

KYC_FIELDS = ("cnic_front", "cnic_back")


class Command(BaseCommand):
    help = "Delete drafts started more than --days days ago (default 30) and orphaned files in MEDIA_ROOT/kyc/."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)

    def handle(self, *args, days, **opts):
        if days < 1:
            raise ValueError("--days must be at least 1")
        cutoff = timezone.now() - timedelta(days=days)
        drafts = 0
        for draft in Customer.objects.filter(status=Customer.STATUS_DRAFT, created_at__lt=cutoff):
            files = [getattr(draft, f) for f in KYC_FIELDS if getattr(draft, f)]
            with transaction.atomic():
                audit(None, "customer.draft_purge", obj=draft, before={"name": draft.name, "cnic": draft.cnic})
                draft.delete()
            for f in files:
                f.storage.delete(f.name)
            drafts += 1

        # Files left behind by a rolled-back save or a double submit. A day's grace covers uploads in progress.
        kyc_dir = Path(settings.MEDIA_ROOT) / "kyc"
        known = {Path(name).name for f in KYC_FIELDS for name in Customer.objects.exclude(**{f: ""})
                 .values_list(f, flat=True)}
        orphans = 0
        grace = (timezone.now() - timedelta(days=1)).timestamp()
        if kyc_dir.is_dir():
            for path in kyc_dir.iterdir():
                if path.is_file() and path.name not in known and path.stat().st_mtime < grace:
                    path.unlink()
                    orphans += 1
        self.stdout.write(f"Purged {drafts} draft(s) and {orphans} orphaned CNIC file(s).")
