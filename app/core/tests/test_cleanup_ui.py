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
