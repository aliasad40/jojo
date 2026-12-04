from django.db import migrations


def forget(apps, schema_editor):
    """Accepted logins stored the customer's real password; keep it only for rejects (troubleshooting)."""
    apps.get_model("radius", "RadPostAuth").objects.filter(reply="Access-Accept").exclude(passwd="").update(passwd="")


class Migration(migrations.Migration):
    dependencies = [("radius", "0004_radpostauth_attempt_details")]
    operations = [migrations.RunPython(forget, migrations.RunPython.noop)]
