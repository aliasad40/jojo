"""Audit row for a restore started from the panel, written into the restored database (installer/restore.sh)."""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from core.models import AuditLog


class Command(BaseCommand):
    help = "Record in the audit log that this database was restored from a backup."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True)
        parser.add_argument("--user", required=True, help="panel user who started the restore")

    def handle(self, *args, file, user, **options):
        # The user may not exist in the restored database; the name is kept either way (the log is append-only).
        account = get_user_model().objects.filter(username=user).first()
        AuditLog.objects.create(user=account, username=user, action="backup.restore",
                                after={"file": file, "started_by": user})
