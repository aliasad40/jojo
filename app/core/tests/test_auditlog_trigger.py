"""The append-only trigger (PostgreSQL only): blocks deletes, except inside cleanup_data's purge transaction."""

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from django.db.utils import DatabaseError

from core.audit import audit
from core.models import AuditLog
from nms.models import Alert

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="trigger exists on PostgreSQL only"),
]


def test_plain_delete_still_blocked():
    audit(None, "x")
    with pytest.raises(DatabaseError), transaction.atomic():
        AuditLog.objects.all().delete()
    assert AuditLog.objects.count() == 1


def test_cleanup_clears_audit_and_others():
    audit(None, "x")
    from django.utils import timezone

    Alert.objects.create(kind="down", severity="warning", message="m", started_at=timezone.now())
    call_command("cleanup_data", categories="audit,nms", yes=True)
    assert Alert.objects.count() == 0
    assert list(AuditLog.objects.values_list("action", flat=True)) == ["data.cleanup"]
    with pytest.raises(DatabaseError), transaction.atomic():  # bypass ended with the transaction
        AuditLog.objects.all().delete()
