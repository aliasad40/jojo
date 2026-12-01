from django.core.management.base import BaseCommand, CommandError

from compliance.integrity import manifest_path, verify


class Command(BaseCommand):
    help = "Walk the integrity manifest hash chain and re-hash every listed file."

    def handle(self, *args, **options):
        problems = verify(manifest_path())
        for p in problems:
            self.stderr.write(p)
        if problems:
            raise CommandError(f"{len(problems)} integrity problem(s)")
        self.stdout.write("manifest OK")
