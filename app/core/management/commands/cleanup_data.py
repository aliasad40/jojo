"""Wipe chosen data categories — the go-live reset after testing. Superuser/CLI only; the web UI (A2) calls this.

Deletion runs in one transaction in FK-safe order (children before parents). Picking `customers` also clears
their invoices and tickets, because Invoice.customer and Ticket.customer are PROTECT. Kept always: site
settings, NAS, packages, item types, areas/cities, and superusers. `users` deletes every other account;
`ipdr` empties the NAT logs and archives through the root helper (outside the transaction, irreversible).
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from billing.models import Invoice, Payment
from compliance.models import ArchiveJob, InspectionReport, RadAcctExport
from core.audit import audit
from core.models import AuditLog
from customers.models import Customer, CustomerVersion, Service
from helpdesk.models import Ticket, TicketUpdate
from nms.models import Alert, DeviceMetric, TrafficGraph, TrafficPoint
from radius.models import RadAcct, RadCheck, RadPostAuth, RadReply
from radius.services import SELFTEST_USER

# Global FK-safe delete order: (category, model), children before the parents that PROTECT them.
STEPS = [
    ("nms", TrafficPoint), ("nms", TrafficGraph), ("nms", DeviceMetric), ("nms", Alert),
    ("sessions", RadAcct), ("sessions", RadPostAuth),
    ("helpdesk", TicketUpdate), ("helpdesk", Ticket),
    ("billing", Payment), ("billing", Invoice),
    ("customers", Service), ("customers", CustomerVersion),
    ("customers", RadCheck), ("customers", RadReply), ("customers", Customer),
    ("compliance", InspectionReport), ("compliance", ArchiveJob), ("compliance", RadAcctExport),
    ("users", get_user_model()),  # non-superusers only, see _queryset
    ("audit", AuditLog),  # last, so the cleanup's own audit row (written after) is the one that remains
]  # fmt: skip
CATEGORIES = ["nms", "sessions", "helpdesk", "billing", "customers", "compliance", "users", "audit", "ipdr"]
# Shown on the Settings > Go-live cleanup screen (A2). Order follows CATEGORIES.
CATEGORY_LABELS = {
    "nms": "NMS metrics, traffic graphs & alerts",
    "sessions": "Session history (RADIUS accounting & post-auth)",
    "helpdesk": "Helpdesk tickets",
    "billing": "Invoices & payments",
    "customers": "Customers & services (also clears their invoices & tickets)",
    "compliance": "Compliance reports & export marks",
    "users": "User accounts (every user except superusers)",
    "audit": "Audit log",
    "ipdr": "IPDR: NAT logs (ClickHouse), log archives and integrity files — PTA data, cannot be restored",
}
# A customer row is PROTECTed by its invoices and tickets, so clearing customers must clear these too.
# ipdr empties the integrity CSVs and archives: the export marks (else those radacct rows are never exported
# again) and the ArchiveJob rows (else the UI lists `done` archives whose files are gone) must go with them.
REQUIRES = {"customers": {"billing", "helpdesk"}, "ipdr": {"compliance"}}


class Command(BaseCommand):
    help = "Delete chosen data categories (go-live reset). Keeps settings, NAS, packages, users."

    def add_arguments(self, parser):
        parser.add_argument("--categories", default="", help=f"comma list of: {', '.join(CATEGORIES)}")
        parser.add_argument("--all", action="store_true", help="every category")
        parser.add_argument("--dry-run", action="store_true", help="show counts, delete nothing")
        parser.add_argument("--yes", action="store_true", help="confirm deletion (required unless --dry-run)")
        parser.add_argument("--backup", action="store_true", help="run an encrypted backup first (server only)")

    def handle(self, *args, **opts):
        selected = self._selected(opts)
        steps = [(cat, model) for cat, model in STEPS if cat in selected]

        if opts["dry_run"]:
            counts = {model._meta.label: self._queryset(model).count() for _, model in steps}
            self._report(counts, selected, dry_run=True)
            return

        if opts["backup"]:
            self._backup()

        counts = {}
        with transaction.atomic():
            # Deleting users nulls AuditLog.user (an UPDATE), so they also need the trigger lifted.
            if selected & {"audit", "users"} and connection.vendor == "postgresql":
                with connection.cursor() as cur:  # lifts the append-only trigger for this transaction only
                    cur.execute("SET LOCAL icpanel.audit_purge = 'on'")
            for _, model in steps:
                if model is Customer:
                    self._delete_kyc_files()
                qs = self._queryset(model)
                counts[model._meta.label] = qs.count()
                qs.delete()
            audit(None, "data.cleanup", after={"categories": sorted(selected), "counts": counts})
        if "ipdr" in selected:
            self._purge_ipdr()
        self._report(counts, selected, dry_run=False)

    @staticmethod
    def _queryset(model):
        if model is get_user_model():
            return model.objects.filter(is_superuser=False)
        if model in (RadCheck, RadReply):  # the installer's RADIUS self-test login is not a customer
            return model.objects.exclude(username=SELFTEST_USER)
        return model.objects.all()

    def _purge_ipdr(self):
        from compliance.integrity import reset_anchor
        from core.utils import service_control

        ok, detail = service_control("purge-ipdr")
        if not ok:
            raise CommandError(f"database data deleted, but the IPDR purge failed: {detail}")
        audit(None, "data.cleanup.ipdr")
        reset_anchor("go-live cleanup emptied the integrity manifest")  # verify_integrity starts a new anchor series
        self.stdout.write(detail.strip())

    def _selected(self, opts):
        chosen = set(CATEGORIES) if opts["all"] else {c.strip() for c in opts["categories"].split(",") if c.strip()}
        bad = chosen - set(CATEGORIES)
        if bad:
            raise CommandError(f"unknown categories: {', '.join(sorted(bad))} (valid: {', '.join(CATEGORIES)})")
        if not chosen:
            raise CommandError("pass --categories <list> or --all")
        for cat, needs in REQUIRES.items():
            if cat in chosen:
                chosen |= needs
        if not opts["dry_run"] and not opts["yes"]:
            raise CommandError("refusing to delete without --yes (or use --dry-run to preview)")
        return chosen

    def _delete_kyc_files(self):
        for field in ("cnic_front", "cnic_back"):
            for c in Customer.objects.exclude(**{field: ""}).only(field).iterator():
                getattr(c, field).delete(save=False)

    def _backup(self):
        from core.utils import service_control

        ok, detail = service_control("backup-wait")  # wait: deleting while it runs would miss data
        if not ok:
            raise CommandError(f"backup failed, nothing deleted: {detail}")
        self.stdout.write("backup finished")

    def _report(self, counts, selected, dry_run):
        verb = "would delete" if dry_run else "deleted"
        for label, n in counts.items():
            self.stdout.write(f"{verb} {n:>7}  {label}")
        total = sum(counts.values())
        head = "Dry run" if dry_run else "Done"
        self.stdout.write(self.style.SUCCESS(f"{head}: {total} rows across {sorted(selected)}"))
