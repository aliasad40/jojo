"""Raise or clear an alert from shell scripts and systemd OnFailure= units."""

import re

from django.core.management.base import BaseCommand, CommandError

from nms.alerts import open_alert, resolve_alert
from nms.models import Alert

KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def _kind(value):
    if not KIND_RE.match(value or ""):
        raise CommandError("kind must be lowercase letters, digits and _ (max 40)")
    return value


class Command(BaseCommand):
    help = "icpanel_alert <kind> <warning|critical> <message...>  |  icpanel_alert --resolve <kind>"

    def add_arguments(self, parser):
        parser.add_argument("kind", nargs="?")
        parser.add_argument("severity", nargs="?", choices=[Alert.WARNING, Alert.CRITICAL])
        parser.add_argument("message", nargs="*")
        parser.add_argument("--resolve", metavar="KIND")

    def handle(self, *args, kind=None, severity=None, message=(), resolve=None, **options):
        if resolve:
            alert = resolve_alert(_kind(resolve))
            self.stdout.write("resolved" if alert else "no open alert")
            return
        text = " ".join(message).strip()
        if not (kind and severity and text):
            raise CommandError("usage: icpanel_alert <kind> <warning|critical> <message...>")
        _, created = open_alert(_kind(kind), severity, text[:300])
        self.stdout.write("opened" if created else "already open")
