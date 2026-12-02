"""First-install seed (install.sh). Idempotent: re-running repairs missing rows but never regenerates secrets
and never resets an existing admin's password."""

import ipaddress
import os
import re
import secrets
from decimal import Decimal

from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from core.audit import audit
from core.models import SiteSettings
from core.roles import ADMIN, ALL_ROLES

PACKAGES = [  # name, down, up, price (PKR)
    ("Lite", 10, 10, "999"),
    ("Home", 20, 20, "1500"),
    ("Family", 30, 30, "2000"),
    ("Turbo", 50, 50, "3000"),
    ("Ultra", 75, 75, "5000"),
]


class Command(BaseCommand):
    help = "Seed settings, default city, packages, item types, port map, self-test user, first router and the Admin."

    def add_arguments(self, parser):
        for name in ("company", "short-code", "city-code", "city-name", "admin-user"):
            parser.add_argument(f"--{name}", required=True)
        parser.add_argument("--admin-email", default="")
        # First router: all three or none (routers can be added later in Settings > Routers).
        parser.add_argument("--router-name")
        parser.add_argument("--router-ip")
        parser.add_argument("--router-version", type=int, choices=[6, 7])

    def handle(self, *args, **opts):
        # Other apps' seeders are imported here so core does not depend on them at import time.
        from billing.seed import seed_item_types
        from compliance.seed import seed_port_map
        from customers.models import Area, City, Package
        from radius.models import Nas
        from radius.services import ensure_selftest_user

        short_code = opts["short_code"].strip()
        city_code = opts["city_code"].strip().upper()
        if not re.fullmatch(r"[a-z]{2,6}", short_code):
            raise CommandError("--short-code must be 2 to 6 lowercase letters.")
        if not re.fullmatch(r"[A-Z]{2,5}", city_code):
            raise CommandError("--city-code must be 2 to 5 letters.")
        router_opts = [opts["router_name"], opts["router_ip"], opts["router_version"]]
        if any(v is not None for v in router_opts) and not all(v is not None for v in router_opts):
            raise CommandError("Give --router-name, --router-ip and --router-version together, or none of them.")
        router_ip = None
        if opts["router_ip"] is not None:
            try:
                router_ip = str(ipaddress.IPv4Address(opts["router_ip"].strip()))
            except ValueError as exc:
                raise CommandError("--router-ip must be an IPv4 address.") from exc

        User = get_user_model()
        password = None
        if not User.objects.filter(username=opts["admin_user"]).exists():  # never reset an existing admin's password
            password = os.environ.get("ICPANEL_ADMIN_PASSWORD", "")
            if not password:
                raise CommandError("Set ICPANEL_ADMIN_PASSWORD for the first run.")
            try:
                password_validation.validate_password(password, User(username=opts["admin_user"]))
            except ValidationError as exc:
                raise CommandError("Admin password rejected: " + " ".join(exc.messages)) from exc

        with transaction.atomic():
            # First run only: after that company, cities and packages belong to Settings, and a repair
            # re-run of install.sh must not put back defaults the admin changed or deleted.
            if not SiteSettings.objects.exists():
                site = SiteSettings(company_name=opts["company"].strip(), short_code=short_code)
                site.save()
            site = SiteSettings.load()
            if not City.objects.exists():
                city = City.objects.create(code=city_code, name=opts["city_name"].strip())
                Area.objects.create(city=city, name="Main")
            if not Package.objects.exists():
                for name, down, up, price in PACKAGES:
                    Package.objects.create(name=name, download_mbps=down, upload_mbps=up, price=Decimal(price))

            seed_item_types()
            seed_port_map()
            ensure_selftest_user()

            if router_ip and not Nas.objects.filter(Q(name=opts["router_name"].strip()) | Q(ip=router_ip)).exists():
                nas = Nas(name=opts["router_name"].strip(), ip=router_ip, routeros_version=opts["router_version"])
                nas.radius_secret = secrets.token_hex(16)
                nas.api_password = secrets.token_urlsafe(18)
                nas.save()
                self.stdout.write(f"Router {nas.name} ({nas.ip}) created.")

            for role in ALL_ROLES:
                Group.objects.get_or_create(name=role)
            admin = User.objects.filter(username=opts["admin_user"]).first()
            if admin is None:
                admin = User.objects.create_superuser(opts["admin_user"], opts["admin_email"], password)
                self.stdout.write(f"Admin {admin.username} created.")
            admin.groups.add(Group.objects.get(name=ADMIN))

            audit(None, "seed_initial", site, after={"company": site.company_name, "short_code": short_code,
                                                     "city": city_code, "admin": admin.username})  # fmt: skip
        self.stdout.write(self.style.SUCCESS("Seed complete."))
