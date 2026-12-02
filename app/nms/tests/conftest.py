from pathlib import Path
from unittest import mock

import pytest
from django.contrib.auth.models import Group, User
from django.urls import NoReverseMatch, reverse

from core.models import SiteSettings
from radius.models import Nas

BASE_URL_NAMES = ["customers:list", "customers:packages", "radius:online", "radius:routers", "billing:invoices",
                  "helpdesk:tickets", "compliance:home", "core:settings", "core:users", "core:audit"]


@pytest.fixture(autouse=True)
def _base_template(settings):
    """Render with the real base.html once every app provides its URL names; a minimal stand-in until then."""
    try:
        for name in BASE_URL_NAMES:
            reverse(name)
    except NoReverseMatch:
        settings.TEMPLATES = [{**settings.TEMPLATES[0], "DIRS": [Path(__file__).parent / "templates"]}]


@pytest.fixture(autouse=True)
def _no_live_router_api():
    """The router page lists interfaces live over the API; tests never reach a real router."""
    with mock.patch("nms.collector.interface_names", return_value=None) as names:
        yield names


@pytest.fixture
def site(db):
    return SiteSettings.load()


@pytest.fixture
def nas(db):
    return Nas.objects.create(name="NAS-1", ip="10.0.0.1", radius_secret="s", monitored_interfaces="ether1")


def make_user(username, role=None, superuser=False):
    user = User.objects.create_user(username, password="pw", is_superuser=superuser)
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user
