"""Hourly update check (icpanel-update.timer): record a newer GitHub release and auto-apply when enabled."""

from django.core.management.base import BaseCommand

from core import updater


class Command(BaseCommand):
    help = "Check GitHub for a newer release; record it for the login banner and auto-apply if enabled."

    def handle(self, *args, **options):
        status = updater.check()
        if status.get("available"):
            self.stdout.write(f"update available: {status['current']} -> {status['latest']}")
        else:
            self.stdout.write(f"up to date: {status['current']}")
