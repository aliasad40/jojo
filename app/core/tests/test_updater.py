"""Auto-update: version comparison, GitHub parsing, and the hourly check (status + auto-apply trigger)."""

import io
import json
from unittest import mock

import pytest

from core import updater
from core.models import SiteSettings


@pytest.mark.parametrize(
    ("latest", "installed", "expected"),
    [("1.0.1", "1.0.0", True), ("1.0.0", "1.0.0", False), ("1.0.0", "1.0.1", False),
     ("1.10.0", "1.2.0", True), ("v2.0", "1.9.9", True)],
)
def test_is_newer(latest, installed, expected):
    assert updater.is_newer(latest, installed) is expected


def test_fetch_latest_parses_release():
    body = io.BytesIO(json.dumps({"tag_name": "v1.4.0", "body": "notes", "html_url": "http://x"}).encode())
    with mock.patch("core.updater.urllib.request.urlopen", return_value=body):
        got = updater.fetch_latest()
    assert got == {"version": "1.4.0", "notes": "notes", "url": "http://x"}


def test_fetch_latest_none_on_error():
    with mock.patch("core.updater.urllib.request.urlopen", side_effect=OSError):
        assert updater.fetch_latest() is None


@pytest.mark.django_db
def test_check_records_available_without_auto_apply(settings, tmp_path):
    settings.ICPANEL_STATE_DIR = tmp_path
    SiteSettings.objects.update_or_create(pk=1, defaults={"auto_update": False})
    with mock.patch("core.updater.current_version", return_value="1.0.0"), \
         mock.patch("core.updater.fetch_latest", return_value={"version": "1.1.0", "notes": "n", "url": "u"}), \
         mock.patch("core.utils.service_control") as sc:
        status = updater.check()
    assert status["available"] is True and status["latest"] == "1.1.0"
    sc.assert_not_called()
    assert updater.read_status()["latest"] == "1.1.0"


@pytest.mark.django_db
def test_check_auto_applies_when_enabled(settings, tmp_path):
    settings.ICPANEL_STATE_DIR = tmp_path
    SiteSettings.objects.update_or_create(pk=1, defaults={"auto_update": True})
    with mock.patch("core.updater.current_version", return_value="1.0.0"), \
         mock.patch("core.updater.fetch_latest", return_value={"version": "1.1.0", "notes": "n", "url": "u"}), \
         mock.patch("core.utils.service_control", return_value=(True, "started")) as sc:
        updater.check()
    assert ("self-update", "1.1.0") in [c.args for c in sc.call_args_list]



@pytest.mark.django_db
def test_auto_apply_skips_a_version_that_failed(settings, tmp_path):
    settings.ICPANEL_STATE_DIR = tmp_path
    settings.ICPANEL_UPDATE_STATE = tmp_path / "update.state"
    settings.ICPANEL_UPDATE_STATE.write_text("failed Update to 1.1.0 failed; rolled back to 1.0.0\n")
    SiteSettings.objects.update_or_create(pk=1, defaults={"auto_update": True})
    with mock.patch("core.updater.current_version", return_value="1.0.0"), \
         mock.patch("core.updater.fetch_latest", return_value={"version": "1.1.0", "notes": "n", "url": "u"}), \
         mock.patch("core.utils.service_control", return_value=(True, "started")) as sc:
        assert updater.check()["available"]
        sc.assert_not_called()
        settings.ICPANEL_UPDATE_STATE.write_text("failed Update to 1.0.9 failed; rolled back\n")
        updater.check()
    assert ("self-update", "1.1.0") in [c.args for c in sc.call_args_list]


def test_read_status_not_stale_after_update(settings, tmp_path, monkeypatch):
    settings.ICPANEL_STATE_DIR = tmp_path
    updater.write_status({"current": "1.0.0", "latest": "1.0.1", "available": True})
    monkeypatch.setattr(updater, "current_version", lambda: "1.0.1")  # the update has since been applied
    assert updater.read_status()["available"] is False
    assert updater.read_status()["current"] == "1.0.1"
