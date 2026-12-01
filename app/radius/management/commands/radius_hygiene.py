from django.core.management.base import BaseCommand

from radius.services import close_stale_sessions


class Command(BaseCommand):
    help = "Close open radacct rows with no interim update for 15 minutes (stop = last update, Stale-Session)."

    def handle(self, *args, **options):
        closed = close_stale_sessions()
        if closed:
            self.stdout.write(f"Closed {closed} stale session(s).")
