"""B3: System tab software-update card (toggle + Update now) and the login banner."""

from unittest import mock

import pytest
from django.contrib.auth.models import Group, User
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import SiteSettings
from core.roles import ADMIN

SETTINGS = reverse("core:settings")


def _admin(client):
    u = User.objects.create_user("adm", "a@e.com", "Str0ng-pass-123")
    u.groups.add(Group.objects.get(name=ADMIN))
    client.force_login(u)


@pytest.mark.django_db
def test_system_tab_shows_version(client):
    _admin(client)
    r = client.get(SETTINGS + "?tab=system")
    assert r.status_code == 200 and b"Software update" in r.content


@pytest.mark.django_db
def test_update_auto_toggle(client):
    _admin(client)
    client.post(reverse("core:update_auto"), {"auto_update": "on"})
    assert SiteSettings.load().auto_update is True
    client.post(reverse("core:update_auto"), {})
    assert SiteSettings.load().auto_update is False


@pytest.mark.django_db
def test_update_now_triggers_apply(client):
    _admin(client)
    with mock.patch("core.views.read_status", return_value={"latest": "1.1.0", "available": True}), \
         mock.patch("core.views.service_control", return_value=(True, "ok")) as sc:
        client.post(reverse("core:update_now"))
    assert ("self-update", "1.1.0") in [c.args for c in sc.call_args_list]


@pytest.mark.django_db
def test_update_now_no_update(client):
    _admin(client)
    with mock.patch("core.views.read_status", return_value={}), \
         mock.patch("core.views.service_control") as sc:
        client.post(reverse("core:update_now"))
    sc.assert_not_called()


@pytest.mark.django_db
def test_login_banner_for_admin(client):
    _admin(client)
    with mock.patch("core.context_processors.read_status",
                    return_value={"available": True, "latest": "1.1.0", "current": "1.0.0"}):
        r = client.get(SETTINGS + "?tab=company")
    assert b"New version" in r.content and b"1.1.0" in r.content


@pytest.mark.django_db
@pytest.mark.parametrize("latest, shown", [("9.9.9", "New version 9.9.9 available"),
                                           (None, "No release found on GitHub")])
def test_check_now_button(client, monkeypatch, settings, tmp_path, latest, shown):
    import core.updater

    settings.ICPANEL_STATE_DIR = tmp_path

    monkeypatch.setattr(core.updater, "fetch_latest",
                        lambda timeout=10: latest and {"version": latest, "notes": "", "url": ""})
    _admin(client)
    resp = client.post(reverse("core:update_check"), follow=True)
    assert shown in resp.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("out, shown", [
    ("icpanel-service-control failed (75): icpanel-service-control: an update is already running",
     "An update is already running: Backing up."),
    ("icpanel-service-control failed (65): icpanel-service-control: version 1.1.0 is not newer than the installed "
     "1.1.0", "Version 1.1.0 is not newer than the installed 1.1.0."),
])
def test_update_now_refusals_are_notices(client, settings, tmp_path, out, shown):
    settings.ICPANEL_UPDATE_STATE = tmp_path / "state"
    settings.ICPANEL_UPDATE_STATE.write_text("running Backing up\n", encoding="utf-8")
    _admin(client)
    with mock.patch("core.views.read_status", return_value={"latest": "1.1.0", "available": True}), \
         mock.patch("core.views.service_control", return_value=(False, out)):
        resp = client.post(reverse("core:update_now"))
    assert [(m.level_tag, m.message) for m in get_messages(resp.wsgi_request)] == [("info", shown)]
