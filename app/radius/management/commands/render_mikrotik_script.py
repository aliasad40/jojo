from django.core.management.base import BaseCommand, CommandError

from core.audit import audit
from radius.models import Nas
from radius.services import render_mikrotik_script


class Command(BaseCommand):
    help = "Print the MikroTik .rsc script for one router (contains secrets)."

    def add_arguments(self, parser):
        parser.add_argument("router_name")

    def handle(self, *args, router_name, **options):
        nas = Nas.objects.filter(name=router_name).first()
        if nas is None:
            raise CommandError(f"No router named {router_name!r}.")
        audit(None, "nas.script_render", obj=nas)
        self.stdout.write(render_mikrotik_script(nas), ending="")
