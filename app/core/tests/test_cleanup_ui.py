"""A2: Settings > Go-live cleanup tab — superuser-only, typed confirmation."""

import pytest
from django.contrib.auth.models import Group, User
from django.urls import reverse
from django.utils import timezone

from core.roles import ADMIN
from nms.models import Alert

SETTINGS = reverse("core:settings")


def _user(username, superuser):
    u = User.objects.create_user(username, f"{username}@e.com", "Str0ng-pass-123", is_superuser=superuser)
    u.groups.add(Group.objects.get(name=ADMIN))
    return u


def _alert():
    Alert.objects.create(kind="down", severity="warning", message="m", started_at=timezone.now())


@pytest.mark.django_db
def test_tab_hidden_from_non_superuser(client):
    client.force_login(_user("adm", False))
    assert "Go-live cleanup" not in client.get(SETTINGS).content.decode()
    assert "Type CLEAN" not in client.get(SETTINGS + "?tab=cleanup").content.decode()  # falls back to company


@pytest.mark.django_db
def test_non_superuser_post_does_not_delete(client):
    client.force_login(_user("adm", False))
    _alert()
    client.post(SETTINGS + "?tab=cleanup", {"categories": ["nms"], "confirm": "CLEAN"})
    assert Alert.objects.count() == 1


@pytest.mark.django_db
def test_superuser_sees_and_runs_cleanup(client):
    client.force_login(_user("root", True))
    assert "Go-live cleanup" in client.get(SETTINGS).content.decode()
    _alert()
    client.post(SETTINGS + "?tab=cleanup", {"categories": ["nms"], "confirm": "CLEAN"}, follow=True)
    assert Alert.objects.count() == 0


@pytest.mark.django_db
def test_wrong_confirm_keeps_data(client):
    client.force_login(_user("root", True))
    _alert()
    client.post(SETTINGS + "?tab=cleanup", {"categories": ["nms"], "confirm": "nope"})
    assert Alert.objects.count() == 1


@pytest.mark.django_db
def test_db_error_shows_message_not_500(client, monkeypatch):
    from django.db import DatabaseError

    import core.views

    def boom(*a, **k):
        raise DatabaseError("core_auditlog is append-only")

    monkeypatch.setattr(core.views, "call_command", boom)
    client.force_login(_user("root", True))
    resp = client.post(SETTINGS + "?tab=cleanup", {"categories": ["audit"], "confirm": "CLEAN"}, follow=True)
    assert resp.status_code == 200 and "Cleanup failed, nothing deleted" in resp.content.decode()


@pytest.fixture
def helper_calls(monkeypatch):
    import core.utils

    calls = []
    monkeypatch.setattr(core.utils, "service_control", lambda *a: calls.append(a) or (True, "IPDR purged\n"))
    return calls


@pytest.mark.django_db
def test_users_category_keeps_superusers(client):
    root = _user("root", True)
    _user("op1", False)
    client.force_login(root)
    client.post(SETTINGS + "?tab=cleanup", {"categories": ["users"], "confirm": "CLEAN"}, follow=True)
    assert list(User.objects.values_list("username", flat=True)) == ["root"]


@pytest.mark.django_db
def test_ipdr_needs_typed_confirm(client, helper_calls):
    client.force_login(_user("root", True))
    resp = client.post(SETTINGS + "?tab=cleanup", {"categories": ["ipdr"], "confirm": "CLEAN"}, follow=True)
    assert helper_calls == [] and "type IPDR" in resp.content.decode()


@pytest.mark.django_db
def test_ipdr_purge_and_waited_backup(client, helper_calls):
    client.force_login(_user("root", True))
    client.post(SETTINGS + "?tab=cleanup",
                {"categories": ["ipdr"], "confirm": "CLEAN", "confirm_ipdr": "IPDR", "backup": "1"}, follow=True)
    assert helper_calls == [("backup-wait",), ("purge-ipdr",)]  # backup finishes before anything is deleted


@pytest.mark.django_db
def test_ipdr_also_clears_compliance_marks_and_resets_anchor(client, helper_calls):
    from compliance.integrity import ANCHOR_RESET
    from compliance.models import ArchiveJob, RadAcctExport
    from core.models import AuditLog

    RadAcctExport.objects.create(radacctid=1, day=timezone.localdate())
    ArchiveJob.objects.create(date_from=timezone.localdate(), date_to=timezone.localdate(), status="done", path="/x")
    client.force_login(_user("root", True))
    client.post(SETTINGS + "?tab=cleanup", {"categories": ["ipdr"], "confirm": "CLEAN", "confirm_ipdr": "IPDR"})
    assert helper_calls == [("purge-ipdr",)]
    assert not RadAcctExport.objects.exists() and not ArchiveJob.objects.exists()
    assert AuditLog.objects.filter(action=ANCHOR_RESET).exists()


@pytest.mark.django_db
def test_failed_backup_deletes_nothing(client, monkeypatch):
    import core.utils

    monkeypatch.setattr(core.utils, "service_control", lambda *a: (False, "timeout"))
    client.force_login(_user("root", True))
    _alert()
    client.post(SETTINGS + "?tab=cleanup", {"categories": ["nms"], "confirm": "CLEAN", "backup": "1"})
    assert Alert.objects.count() == 1


def _user_post(**extra):
    return {"first_name": "Op", "email": "op@e.com", "role": ADMIN, **{f"hr-{k}": "" for k in ("designation",)},
            **extra}


@pytest.mark.django_db
def test_only_superuser_can_grant_superuser(client):
    target = _user("op1", False)
    client.force_login(_user("adm", False))
    url = reverse("core:user_edit", args=[target.pk])
    assert 'name="is_superuser"' not in client.get(url).content.decode()
    client.post(url, _user_post(is_superuser="on"))
    target.refresh_from_db()
    assert not target.is_superuser
    client.force_login(_user("root", True))
    assert 'name="is_superuser"' in client.get(url).content.decode()
    client.post(url, _user_post(is_superuser="on"))
    target.refresh_from_db()
    assert target.is_superuser


@pytest.mark.django_db
def test_superuser_cannot_demote_self(client):
    root = _user("root", True)
    client.force_login(root)
    client.post(reverse("core:user_edit", args=[root.pk]), _user_post())
    root.refresh_from_db()
    assert root.is_superuser
