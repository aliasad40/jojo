from django.core.management.base import BaseCommand

from billing.services import expire_due


class Command(BaseCommand):
    help = "Expire active services past expires_at + grace_days with the renewal unpaid (5-minute timer)."

    def handle(self, *args, **options):
        expired = expire_due()
        self.stdout.write(f"{len(expired)} service(s) expired")
