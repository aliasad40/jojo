from django.core.management.base import BaseCommand

from billing.services import generate_renewals


class Command(BaseCommand):
    help = "Issue renewal invoices due within invoice_days_before_expiry (hourly timer)."

    def handle(self, *args, **options):
        created = generate_renewals()
        self.stdout.write(f"{len(created)} renewal invoice(s) issued")
