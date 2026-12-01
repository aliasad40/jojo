import pytest
from django.db import transaction

from core.audit import audit, mask
from core.counters import next_number
from core.crypto import decrypt, encrypt
from core.models import AuditLog, SiteSettings


def test_crypto_roundtrip():
    token = encrypt("router-pass")
    assert token != "router-pass"
    assert decrypt(token) == "router-pass"
    assert encrypt("") == "" and decrypt("") == ""


def test_mask_hides_secrets_recursively():
    data = {"name": "NAS-1", "api_password": "x", "nested": {"radius_secret": "y", "ip": "10.0.0.1"}}
    assert mask(data) == {"name": "NAS-1", "api_password": "***", "nested": {"radius_secret": "***", "ip": "10.0.0.1"}}


@pytest.mark.django_db(transaction=True)
def test_counter_is_gapless_on_rollback():
    with transaction.atomic():
        assert next_number("invoice-2026") == 1
    with pytest.raises(RuntimeError), transaction.atomic():
        next_number("invoice-2026")
        raise RuntimeError("rollback")
    with transaction.atomic():
        assert next_number("invoice-2026") == 2


@pytest.mark.django_db(transaction=True)
def test_counter_requires_transaction():
    with pytest.raises(RuntimeError):
        next_number("x")


@pytest.mark.django_db
def test_settings_singleton_and_audit():
    s = SiteSettings.load()
    s.company_name = "XYZ Networks"
    s.save()
    assert SiteSettings.objects.count() == 1 and SiteSettings.load().company_name == "XYZ Networks"
    row = audit(None, "settings.update", obj=s, after={"smtp_password": "p"})
    assert AuditLog.objects.get(pk=row.pk).after == {"smtp_password": "***"}
    assert row.username == "system"
