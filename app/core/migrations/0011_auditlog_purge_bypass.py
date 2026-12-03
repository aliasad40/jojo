"""Let the go-live cleanup clear the audit log: the trigger allows changes only when the transaction set
`SET LOCAL icpanel.audit_purge = 'on'` (cleanup_data does, superuser-only). Everything else stays blocked."""

from django.db import migrations

FORWARD = """
CREATE OR REPLACE FUNCTION icpanel_audit_append_only() RETURNS trigger AS $$
BEGIN
    IF current_setting('icpanel.audit_purge', true) = 'on' THEN
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        IF TG_OP = 'UPDATE' THEN RETURN NEW; END IF;
        RETURN NULL;
    END IF;
    RAISE EXCEPTION 'core_auditlog is append-only';
END;
$$ LANGUAGE plpgsql;
"""

BACKWARD = """
CREATE OR REPLACE FUNCTION icpanel_audit_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'core_auditlog is append-only';
END;
$$ LANGUAGE plpgsql;
"""


def forward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(FORWARD)


def backward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(BACKWARD)


class Migration(migrations.Migration):
    dependencies = [("core", "0010_sitesettings_auto_update")]
    operations = [migrations.RunPython(forward, backward)]
