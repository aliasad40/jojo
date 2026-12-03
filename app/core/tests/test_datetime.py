"""C2/C3: Settings > Date & time — panel display timezone (middleware), and apply to server OS."""

from unittest import mock

import pytest
from django.contrib.auth.models import Group, User
from django.urls import reverse
from django.utils import timezone

from core.middleware import TimezoneMiddleware
from core.models import SiteSettings
from core.roles import ADMIN

SETTINGS = reverse("core:settings")


def _admin(client):
    u = User.objects.create_user("adm", "a@e.com", "Str0ng-pass-123")
    u.groups.add(Group.objects.get(name=ADMIN))
    client.force_login(u)


@pytest.mark.django_db
def test_middleware_activates_configured_timezone(rf):
    SiteSettings.objects.update_or_create(pk=1, defaults={"timezone": "Asia/Dubai"})
    seen = {}

    def get_response(_request):
        seen["tz"] = timezone.get_current_timezone_name()
        return "ok"

    TimezoneMiddleware(get_response)(rf.get("/"))
    assert seen["tz"] == "Asia/Dubai"


@pytest.mark.django_db
def test_datetime_saved_and_applied_to_os(client):
    _admin(client)
    with mock.patch("core.views.service_control", return_value=(True, "ok")) as sc:
        client.post(SETTINGS + "?tab=datetime", {"timezone": "Asia/Dubai", "ntp_server": "pool.ntp.org"})
    site = SiteSettings.load()
    assert site.timezone == "Asia/Dubai" and site.ntp_server == "pool.ntp.org"
    assert ("set-timezone", "Asia/Dubai") in [c.args for c in sc.call_args_list]
    assert ("set-ntp", "pool.ntp.org") in [c.args for c in sc.call_args_list]


@pytest.mark.django_db
def test_invalid_timezone_rejected(client):
    _admin(client)
    r = client.post(SETTINGS + "?tab=datetime", {"timezone": "Mars/Phobos", "ntp_server": ""})
    assert r.status_code == 200 and "timezone" in r.context["form"].errors
