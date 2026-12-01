from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.audit import audit
from helpdesk.models import Ticket
from helpdesk.services import AUTOCLOSE_DAYS, add_update


class Command(BaseCommand):
    help = f"Close tickets that have been Resolved for more than {AUTOCLOSE_DAYS} days."

    def handle(self, *args, **options):
        now = timezone.now()
        cutoff = now - timedelta(days=AUTOCLOSE_DAYS)
        closed = 0
        for pk in Ticket.objects.filter(status="resolved", resolved_at__lt=cutoff).values_list("pk", flat=True):
            with transaction.atomic():
                ticket = Ticket.objects.select_for_update().get(pk=pk)
                if ticket.status != "resolved":  # changed since the list was read
                    continue
                add_update(ticket, None, f"Closed automatically after {AUTOCLOSE_DAYS} days resolved.", "closed", now)
                audit(None, "ticket.autoclose", ticket, before={"status": "resolved"}, after={"status": "closed"})
                closed += 1
        self.stdout.write(f"Closed {closed} ticket(s).")
