from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from radius.models import RadPostAuth
from radius.services import close_stale_sessions


class Command(BaseCommand):
    help = ("Close open radacct rows with no interim update for 15 minutes (stop = last update, Stale-Session); "
            "delete login attempts older than 90 days.")

    def handle(self, *args, **options):
        closed = close_stale_sessions()
        if closed:
            self.stdout.write(f"Closed {closed} stale session(s).")
        # Attempts hold typed passwords (PAP), so they are kept only as long as troubleshooting needs.
        RadPostAuth.objects.filter(authdate__lt=timezone.now() - timedelta(days=90)).delete()
