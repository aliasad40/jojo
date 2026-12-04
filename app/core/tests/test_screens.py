import io
import os
import sys
from unittest import mock

import pytest
from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import Client
from django.urls import reverse
from PIL import Image

from compliance.models import PortAppMap
from core import views as core_views
from core.crypto import decrypt
from core.models import AuditLog, SiteSettings
from core.roles import ADMIN, OPERATOR
from customers.models import Area, City, Package

SETTINGS = reverse("core:settings")


def make_user(username, role, superuser=False):
    user = User.objects.create_user(username, f"{username}@example.com", "Str0ng-pass-123", is_superuser=superuser)
    user.groups.add(Group.objects.get(name=role))
    return user


@pytest.fixture
def admin(db):
    return make_user("boss", ADMIN)


@pytest.fixture
def admin_client(client, admin):
    client.force_login(admin)
    return client


def image_file(fmt, size=(20, 20), noise=False, name="x"):
    img = Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3)) if noise else Image.new("RGB", size, "red")
    buf = io.BytesIO()
    img.save(buf, fmt)
    return SimpleUploadedFile(f"{name}.{fmt.lower()}", buf.getvalue(), content_type=f"image/{fmt.lower()}")


def company_data(**extra):
    return {"company_name": "XYZ Networks", "short_code": "xyz", "prov_tax_authority": "PRA",
            "contract_term_months": "12", **extra}


# ---- access -------------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_operator_cannot_open_admin_screens(client):
    client.force_login(make_user("op", OPERATOR))
    for name in ("core:settings", "core:users", "core:audit"):
        assert client.get(reverse(name)).status_code == 403


@pytest.mark.django_db
def test_admin_opens_every_settings_tab(admin_client):
    for tab, _ in core_views.TABS:
        assert admin_client.get(SETTINGS, {"tab": tab}).status_code == 200, tab


# ---- settings validation ------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_login_background_upload_and_backup_alerts(admin_client):
    r = admin_client.post(f"{SETTINGS}?tab=company", company_data(login_background=image_file("GIF")))
    assert "login_background" in r.context["form"].errors
    r = admin_client.post(f"{SETTINGS}?tab=company", company_data(login_background=image_file("JPEG", name="../x")))
    assert r.status_code == 302
    bg = SiteSettings.load().login_background.name
    assert bg.startswith("branding/login-bg") and bg.endswith(".jpg")
    page = Client().get(reverse("core:login")).content.decode()
    assert "has-bg" in page and "XYZ Networks" in page
    r = admin_client.post(f"{SETTINGS}?tab=notifications", notif_data(backup_alerts="on"))
    assert r.status_code == 302 and SiteSettings.load().backup_alerts
    assert AuditLog.objects.filter(action="settings.notifications").latest("at").after["backup_alerts"] is True


@pytest.mark.django_db
@pytest.mark.parametrize("code", ["XYZ", "x", "abcdefg", "ab1"])
def test_short_code_rejected(admin_client, code):
    r = admin_client.post(f"{SETTINGS}?tab=company", company_data(short_code=code))
    assert r.status_code == 200 and "short_code" in r.context["form"].errors


@pytest.mark.django_db
def test_company_save_is_audited(admin_client):
    r = admin_client.post(f"{SETTINGS}?tab=company", company_data(ntn="1234567-8"))
    assert r.status_code == 302
    assert SiteSettings.load().short_code == "xyz"
    row = AuditLog.objects.get(action="settings.company")
    assert row.before["company_name"] == "My ISP" and row.after["company_name"] == "XYZ Networks"


@pytest.mark.django_db
def test_logo_type_and_size(admin_client):
    r = admin_client.post(f"{SETTINGS}?tab=company", company_data(logo=image_file("GIF")))
    assert "logo" in r.context["form"].errors
    big = image_file("PNG", size=(700, 700), noise=True)
    assert big.size > 1024 * 1024
    r = admin_client.post(f"{SETTINGS}?tab=company", company_data(logo=big))
    assert "1 MB" in str(r.context["form"].errors["logo"])
    r = admin_client.post(f"{SETTINGS}?tab=company", company_data(logo=image_file("PNG", name="evil")))
    assert r.status_code == 302
    assert SiteSettings.load().logo.name.startswith("branding/logo") and SiteSettings.load().logo.name.endswith(".png")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "allow_list,error",
    [
        ("10.0.0.300", "Not a valid"),
        ("10.0.0.5/24", "Not a valid"),  # host bits set
        ("203.0.113.0/28", "lock yourself out"),  # test client is 127.0.0.1
    ],
)
def test_allow_list_rejected(admin_client, allow_list, error):
    r = admin_client.post(f"{SETTINGS}?tab=offsite", {"offsite_target": "", "admin_allow_list": allow_list})
    assert error in str(r.context["form"].errors["admin_allow_list"])


@pytest.mark.django_db
def test_allow_list_saved_and_nas_sync_runs(admin_client):
    with mock.patch.object(core_views, "run_nas_sync", return_value=(False, "sync failed")) as sync:
        r = admin_client.post(
            f"{SETTINGS}?tab=offsite",
            {"offsite_target": "bk@vault.example.com:/srv/icpanel", "admin_allow_list": "127.0.0.1\n203.0.113.0/28\n"},
            follow=True,
        )
    sync.assert_called_once()
    assert SiteSettings.load().admin_allow_list == "127.0.0.1\n203.0.113.0/28"
    assert any(m.level_tag == "warning" and "sync failed" in m.message for m in r.context["messages"])
    with mock.patch.object(core_views, "run_nas_sync") as sync:  # unchanged list: no firewall reload
        admin_client.post(
            f"{SETTINGS}?tab=offsite", {"offsite_target": "", "admin_allow_list": "127.0.0.1\n203.0.113.0/28"}
        )
    sync.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("target", ["-e sh@host:/x", "host:/x", "user@host", "user@host:/x;rm"])
def test_offsite_target_rejected(admin_client, target):
    r = admin_client.post(f"{SETTINGS}?tab=offsite", {"offsite_target": target, "admin_allow_list": ""})
    assert "offsite_target" in r.context["form"].errors


def notif_data(**extra):
    data = {"smtp_port": 587, "smtp_tls": "on"}
    data.update({f"rule_{k}": v for k, v in SiteSettings().alert_rules.items()})
    data.update(extra)
    return data


WEBHOOK = "https://discord.com/api/webhooks/123/SECRET-tok"


@pytest.mark.django_db
def test_secrets_write_only_and_encrypted(admin_client):
    data = notif_data(discord_webhook=WEBHOOK, rule_high_cpu_percent=90)
    r = admin_client.post(f"{SETTINGS}?tab=notifications", data)
    assert r.status_code == 302
    site = SiteSettings.load()
    assert "SECRET" not in site.discord_webhook_enc and decrypt(site.discord_webhook_enc) == WEBHOOK
    assert site.rule("high_cpu_percent") == 90
    page = admin_client.get(SETTINGS, {"tab": "notifications"}).content.decode()
    assert "SECRET" not in page and "Discord webhook: <strong>set" in page
    assert "Integrations &gt; Webhooks" in page and reverse("nms:discord_test") in page
    assert "SECRET" not in str(AuditLog.objects.get(action="settings.notifications").after)
    admin_client.post(f"{SETTINGS}?tab=notifications", notif_data())  # empty field keeps the webhook
    assert SiteSettings.load().discord_webhook == WEBHOOK
    admin_client.post(f"{SETTINGS}?tab=notifications", notif_data(clear_discord_webhook="on"))
    assert SiteSettings.load().discord_webhook_enc == ""


@pytest.mark.django_db
@pytest.mark.parametrize("url", [
    "https://canary.discord.com/api/webhooks/1/a_b-C",
    "https://ptb.discordapp.com/api/webhooks/987654321/tok",
])
def test_discord_webhook_accepted(admin_client, url):
    assert admin_client.post(f"{SETTINGS}?tab=notifications", notif_data(discord_webhook=url)).status_code == 302
    assert SiteSettings.load().discord_webhook == url


@pytest.mark.django_db
@pytest.mark.parametrize("url", [
    "http://discord.com/api/webhooks/1/tok",
    "https://evil.com/api/webhooks/1/tok",
    "https://discord.com.evil.com/api/webhooks/1/tok",
    "https://discord.com@evil.com/api/webhooks/1/tok",
    "https://discord.com:8443/api/webhooks/1/tok",
    "https://discord.com/api/webhooks/abc/tok",
    "https://discord.com/api/webhooks/1/tok/extra",
    "https://www.discord.com/api/webhooks/1/tok",
])
def test_discord_webhook_rejected(admin_client, url):
    r = admin_client.post(f"{SETTINGS}?tab=notifications", notif_data(discord_webhook=url))
    assert "discord_webhook" in r.context["form"].errors and SiteSettings.load().discord_webhook_enc == ""


@pytest.mark.django_db
def test_alert_rule_percent_bounds(admin_client):
    r = admin_client.post(f"{SETTINGS}?tab=notifications", notif_data(rule_disk_warning_percent=150))
    assert "rule_disk_warning_percent" in r.context["form"].errors


@pytest.mark.django_db
def test_city_code_and_protected_delete(admin_client):
    admin_client.post(reverse("core:crud_new", args=["city"]), {"code": "fsd", "name": "Faisalabad"})
    city = City.objects.get(code="FSD")
    r = admin_client.post(reverse("core:crud_new", args=["city"]), {"code": "F1", "name": "Bad"})
    assert "code" in r.context["form"].errors
    Area.objects.create(city=city, name="Main")
    admin_client.post(reverse("core:crud_delete", args=["city", city.pk]))
    assert City.objects.filter(pk=city.pk).exists()
    assert AuditLog.objects.filter(action="city.create").exists()


@pytest.mark.django_db
def test_port_map_crud(admin_client):
    admin_client.post(reverse("core:crud_new", args=["port"]), {"protocol": "tcp", "port": 8291, "label": "Winbox"})
    port = PortAppMap.objects.get(port=8291)
    r = admin_client.post(reverse("core:crud_new", args=["port"]), {"protocol": "tcp", "port": 70000, "label": "x"})
    assert "port" in r.context["form"].errors
    admin_client.post(reverse("core:crud_delete", args=["port", port.pk]))
    assert not PortAppMap.objects.filter(pk=port.pk).exists()
    assert AuditLog.objects.filter(action="portappmap.delete", object_id=str(port.pk)).exists()


@pytest.mark.django_db
def test_backup_status(tmp_path, settings, monkeypatch):
    settings.ICPANEL_BACKUP_DIR = tmp_path
    (tmp_path / "db-2026-12-01.age").write_text("x")
    key = tmp_path / "key.txt"
    key.write_text("k")
    monkeypatch.setattr(core_views, "BACKUP_KEY_FILE", key)
    monkeypatch.setattr(core_views, "OFFSITE_STAMP", tmp_path / "missing.stamp")
    status = core_views.backup_status()
    assert status["last_backup"] is not None and status["last_offsite"] is None and status["key_present"] is True


# ---- users --------------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_user_with_role_and_validators(admin_client):
    data = {"username": "ali", "first_name": "Ali", "email": "ali@example.com", "role": OPERATOR}
    r = admin_client.post(reverse("core:user_new"), {**data, "password1": "short", "password2": "short"})
    assert "password2" in r.context["form"].errors
    admin_client.post(reverse("core:user_new"), {**data, "password1": "Long-enough-99", "password2": "Long-enough-99"})
    user = User.objects.get(username="ali")
    assert list(user.groups.values_list("name", flat=True)) == [OPERATOR]
    row = AuditLog.objects.get(action="user.create")
    assert "Long-enough" not in str(row.after)


@pytest.mark.django_db
def test_last_admin_protection(admin_client, admin):
    assert core_views.is_last_admin(admin)
    admin_client.post(reverse("core:user_toggle", args=[admin.pk]))
    admin.refresh_from_db()
    assert admin.is_active
    r = admin_client.post(reverse("core:user_edit", args=[admin.pk]), {"first_name": "", "email": "", "role": OPERATOR})
    assert "role" in r.context["form"].errors
    other = make_user("second", ADMIN)
    assert not core_views.is_last_admin(admin)
    admin_client.post(reverse("core:user_edit", args=[other.pk]), {"first_name": "", "email": "", "role": OPERATOR})
    other.refresh_from_db()
    assert not other.is_superuser and list(other.groups.values_list("name", flat=True)) == [OPERATOR]
    admin_client.post(reverse("core:user_toggle", args=[other.pk]))
    other.refresh_from_db()
    assert not other.is_active and AuditLog.objects.filter(action="user.deactivate").exists()


@pytest.mark.django_db
def test_admin_cannot_touch_superuser(admin_client, admin):
    boss = make_user("root2", ADMIN, superuser=True)
    pw = "Brand-new-pass-42"
    urls = [("core:user_password", {"new_password1": pw, "new_password2": pw}),
            ("core:user_edit", {"first_name": "", "email": "", "role": OPERATOR}), ("core:user_toggle", {})]
    for name, data in urls:
        assert admin_client.post(reverse(name, args=[boss.pk]), data).status_code == 403
    boss.refresh_from_db()
    assert boss.is_superuser and boss.is_active and not boss.check_password(pw)
    admin.is_superuser = True
    admin.save()
    admin_client.post(reverse("core:user_password", args=[boss.pk]), {"new_password1": pw, "new_password2": pw})
    boss.refresh_from_db()
    assert boss.check_password(pw)


@pytest.mark.django_db
def test_reset_password(admin_client):
    op = make_user("op", OPERATOR)
    pw = "Brand-new-pass-42"
    admin_client.post(reverse("core:user_password", args=[op.pk]), {"new_password1": pw, "new_password2": pw})
    op.refresh_from_db()
    assert op.check_password(pw)
    assert AuditLog.objects.filter(action="user.password_reset", object_id=str(op.pk)).exists()


# ---- audit log & login -------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_audit_log_filters_and_pretty_json(admin_client):
    AuditLog.objects.create(username="boss", action="customer.update", object_type="customers.Customer",
                            before={"name": "A"}, after={"name": "B"})  # fmt: skip
    r = admin_client.get(reverse("core:audit"), {"action": "customer", "user": "boss"})
    assert r.status_code == 200 and len(r.context["page"]) == 1
    assert '&quot;name&quot;: &quot;B&quot;' in r.content.decode()
    assert len(admin_client.get(reverse("core:audit"), {"action": "nothing"}).context["page"]) == 0


@pytest.mark.django_db
def test_login_and_failure_are_audited(client):
    make_user("staff1", OPERATOR)
    client.post(reverse("core:login"), {"username": "staff1", "password": "wrong-password-1"})
    row = AuditLog.objects.get(action="auth.login_failed")
    assert row.after == {"username": "staff1"} and row.ip == "127.0.0.1"
    assert "wrong-password" not in str(list(AuditLog.objects.values()))
    client.post(reverse("core:login"), {"username": "staff1", "password": "Str0ng-pass-123"})
    assert AuditLog.objects.filter(action="auth.login", username="staff1").exists()
    client.post(reverse("core:logout"))
    assert AuditLog.objects.filter(action="auth.logout", username="staff1").exists()


@pytest.mark.django_db
def test_lockout_shows_locked_page(client, settings):
    settings.AXES_LOCKOUT_TEMPLATE = "registration/locked.html"
    make_user("staff2", OPERATOR)
    for _ in range(5):
        r = client.post(reverse("core:login"), {"username": "staff2", "password": "bad-password-x"})
    assert r.status_code == 429 and "Login locked" in r.content.decode()


# ---- seed_initial -------------------------------------------------------------------------------------------------

SEED_ARGS = [
    "--company", "XYZ Networks", "--short-code", "xyz", "--city-code", "fsd", "--city-name", "Faisalabad",
    "--admin-user", "admin", "--admin-email", "admin@example.com", "--router-name", "NAS-1",
    "--router-ip", "10.0.0.1", "--router-version", "7",
]  # fmt: skip


@pytest.fixture
def other_apps():
    fakes = {name: mock.MagicMock() for name in ("billing.seed", "compliance.seed", "radius.services")}
    with mock.patch.dict(sys.modules, fakes):
        yield fakes


@pytest.mark.django_db
def test_seed_initial_idempotent_keeps_admin_password(other_apps, monkeypatch):
    from radius.models import Nas

    monkeypatch.delenv("ICPANEL_ADMIN_PASSWORD", raising=False)
    with pytest.raises(CommandError):
        call_command("seed_initial", *SEED_ARGS, stdout=io.StringIO())
    monkeypatch.setenv("ICPANEL_ADMIN_PASSWORD", "First-admin-pass-1")
    call_command("seed_initial", *SEED_ARGS, stdout=io.StringIO())
    nas = Nas.objects.get(name="NAS-1")
    secret, api_enc = nas.radius_secret, nas.api_password_enc

    monkeypatch.setenv("ICPANEL_ADMIN_PASSWORD", "Other-pass-2222")
    call_command("seed_initial", *SEED_ARGS, stdout=io.StringIO())

    admin = User.objects.get(username="admin")
    assert admin.is_superuser and admin.check_password("First-admin-pass-1")
    assert admin.groups.filter(name=ADMIN).exists()
    site = SiteSettings.load()
    assert (site.company_name, site.short_code) == ("XYZ Networks", "xyz")
    assert City.objects.get(code="FSD").areas.filter(name="Main").count() == 1
    assert Package.objects.count() == 5 and Package.objects.get(name="Ultra").price == 5000
    nas = Nas.objects.get()
    assert (nas.radius_secret, nas.api_password_enc) == (secret, api_enc) and len(secret) == 32
    assert nas.api_password
    assert other_apps["billing.seed"].seed_item_types.call_count == 2
    assert other_apps["compliance.seed"].seed_port_map.call_count == 2
    assert other_apps["radius.services"].ensure_selftest_user.call_count == 2


@pytest.mark.django_db
def test_seed_initial_rejects_bad_short_code(other_apps):
    args = list(SEED_ARGS)
    args[args.index("xyz")] = "XYZ"
    with pytest.raises(CommandError):
        call_command("seed_initial", *args, stdout=io.StringIO())


@pytest.mark.django_db
def test_seed_initial_without_router(other_apps, monkeypatch):
    from radius.models import Nas

    monkeypatch.setenv("ICPANEL_ADMIN_PASSWORD", "First-admin-pass-1")
    no_router = SEED_ARGS[: SEED_ARGS.index("--router-name")]
    call_command("seed_initial", *no_router, stdout=io.StringIO())
    assert not Nas.objects.exists() and User.objects.filter(username="admin").exists()
    with pytest.raises(CommandError):  # all three router options or none
        call_command("seed_initial", *no_router, "--router-ip", "10.0.0.1", stdout=io.StringIO())


@pytest.mark.django_db
def test_seed_initial_rerun_keeps_admin_changes(other_apps, monkeypatch):
    monkeypatch.setenv("ICPANEL_ADMIN_PASSWORD", "First-admin-pass-1")
    call_command("seed_initial", *SEED_ARGS, stdout=io.StringIO())
    site = SiteSettings.load()
    site.company_name, site.short_code = "KK Networks", "kkn"
    site.save()
    Package.objects.filter(name="Lite").delete()
    City.objects.filter(code="FSD").update(name="Faisalabad City")

    call_command("seed_initial", *SEED_ARGS, stdout=io.StringIO())  # repair re-run of install.sh

    site = SiteSettings.load()
    assert (site.company_name, site.short_code) == ("KK Networks", "kkn")
    assert not Package.objects.filter(name="Lite").exists() and Package.objects.count() == 4
    assert City.objects.get(code="FSD").name == "Faisalabad City"


# ---- System tab (services and reboot) -----------------------------------------------------------------------------

HELPER = ["sudo", "-n", "/usr/local/sbin/icpanel-service-control"]


def done(stdout="", returncode=0, stderr=""):
    import subprocess

    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def actions(run):
    """Helper calls other than the status read done by the redirected Settings page."""
    return [c.args[0] for c in run.call_args_list if c.args[0][3:] != ["status"]]


def test_status_parsing_tolerates_noise_and_failure():
    from core import utils

    with mock.patch("subprocess.run", return_value=done("freeradius=active\nnginx = failed\nevil=active\njunk\n"
                                                         "postgresql=\n")) as run:
        states, error = utils.service_states()
    assert run.call_args.args[0] == [*HELPER, "status"] and run.call_args.kwargs["timeout"] == 30
    assert "shell" not in run.call_args.kwargs
    assert error == "" and states["freeradius"] == "active" and states["nginx"] == "failed"
    assert "evil" not in states and states["postgresql"] == "unknown" and states["chrony"] == "unknown"
    assert set(states) == set(utils.SERVICES)
    with mock.patch("subprocess.run", side_effect=FileNotFoundError):
        states, error = utils.service_states()
    assert set(states.values()) == {"unknown"} and "not installed" in error


@pytest.mark.django_db
def test_system_tab_role_and_status(admin_client):
    client = Client()
    client.force_login(make_user("op2", OPERATOR))
    for name in ("core:system_restart", "core:system_reboot", "core:system_cancel_reboot"):
        assert client.post(reverse(name), {"service": "nginx", "confirm": "REBOOT"}).status_code == 403
    assert client.get(SETTINGS, {"tab": "system"}).status_code == 403
    with mock.patch("subprocess.run", side_effect=FileNotFoundError):
        page = admin_client.get(SETTINGS, {"tab": "system"})
    body = page.content.decode()
    assert "not installed on this server" in body and "clickhouse-server" in body
    assert "This page will disconnect for a few seconds." in body and "cannot log in for ~5 s" in body


@pytest.mark.django_db
def test_restart_runs_exact_argv_and_audits(admin_client):
    with mock.patch("subprocess.run", return_value=done()) as run:
        r = admin_client.post(reverse("core:system_restart"), {"service": "freeradius"}, follow=True)
    assert actions(run) == [[*HELPER, "restart", "freeradius"]]
    assert run.call_args_list[0].kwargs["timeout"] == 30
    assert AuditLog.objects.get(action="system.restart").after == {"service": "freeradius", "ok": True}
    assert any("restarted" in m.message for m in r.context["messages"])
    with mock.patch("subprocess.run") as run:
        assert admin_client.post(reverse("core:system_restart"), {"service": "sshd; reboot"}).status_code == 404
        assert admin_client.get(reverse("core:system_restart")).status_code == 405
    run.assert_not_called()
    with mock.patch("subprocess.run", return_value=done(returncode=1, stderr="unit failed")):
        r = admin_client.post(reverse("core:system_restart"), {"service": "nginx"}, follow=True)
    row = AuditLog.objects.filter(action="system.restart").latest("at")
    assert row.after["ok"] is False and "unit failed" in row.after["error"]
    assert any(m.level_tag == "error" and "unit failed" in m.message for m in r.context["messages"])


@pytest.mark.django_db
def test_reboot_needs_typed_confirmation_and_can_be_cancelled(admin_client):
    with mock.patch("subprocess.run", return_value=done()) as run:
        for bad in ("", "reboot", "yes"):
            r = admin_client.post(reverse("core:system_reboot"), {"confirm": bad}, follow=True)
            assert any("Type REBOOT" in m.message for m in r.context["messages"])
        assert actions(run) == []
        assert not AuditLog.objects.filter(action="system.reboot").exists()
        admin_client.post(reverse("core:system_reboot"), {"confirm": "REBOOT"})
        admin_client.post(reverse("core:system_cancel_reboot"))
    assert actions(run) == [[*HELPER, "reboot"], [*HELPER, "cancel-reboot"]]
    assert AuditLog.objects.get(action="system.reboot").after == {"ok": True}
    assert AuditLog.objects.get(action="system.cancel_reboot").after == {"ok": True}


@pytest.mark.django_db
def test_staff_profile_shift_and_theme(admin_client):
    import datetime as dt
    from unittest import mock as _mock

    from core.models import StaffProfile

    data = {"username": "ayesha", "first_name": "Ayesha", "email": "", "role": "Operator",
            "password1": "Long-enough-pass1", "password2": "Long-enough-pass1",
            "hr-designation": "Support officer", "hr-department": "Helpdesk", "hr-mobile": "0300-1234567",
            "hr-cnic": "3520212345671", "hr-joining_date": "2026-12-01", "hr-shift_start": "22:00",
            "hr-shift_end": "06:00", "hr-weekly_off": "4"}
    assert admin_client.post(reverse("core:user_new"), data).status_code == 302
    hr = StaffProfile.objects.get(user__username="ayesha")
    assert (hr.mobile, hr.cnic) == ("03001234567", "35202-1234567-1")
    tz = dt.timezone(dt.timedelta(hours=5))
    with _mock.patch("django.utils.timezone.localtime", side_effect=lambda m=None: m):
        assert hr.on_shift(dt.datetime(2026, 12, 2, 23, 30, tzinfo=tz))      # Wednesday night
        assert hr.on_shift(dt.datetime(2026, 12, 3, 5, 59, tzinfo=tz))       # Thursday early morning
        assert not hr.on_shift(dt.datetime(2026, 12, 3, 12, 0, tzinfo=tz))   # midday
        assert not hr.on_shift(dt.datetime(2026, 12, 4, 23, 0, tzinfo=tz))   # Friday = weekly off
    bad = {**data, "username": "x2", "hr-shift_end": ""}
    assert admin_client.post(reverse("core:user_new"), bad).status_code == 200  # start without end

    assert admin_client.post(reverse("core:set_theme"), {"theme": "midnight", "next": "/"}).status_code == 302
    assert 'data-theme="midnight"' in admin_client.get(reverse("core:about")).content.decode()
    assert admin_client.post(reverse("core:set_theme"), {"theme": "neon"}).status_code == 404


@pytest.mark.django_db
def test_about_page_has_credits_disclaimer_and_urdu(client):
    from django.contrib.auth.models import User as U

    client.force_login(U.objects.create_user("viewer", password="Long-enough-pass1"))
    html = client.get(reverse("core:about")).content.decode()
    for text in ("ali.asad@kknetworks.com.pk", "free of cost", "offence under the laws of Pakistan",
                 "not developed, approved or endorsed", "2026–2027", 'lang="ur"', "اعلانِ دستبرداری",
                 "genuine customer data", "cancellation of the licence", "about-urdu.png",
                 "لائسنس معطل یا منسوخ"):
        assert text in html
    assert "Rendered in Nastaleeq" not in html  # template comments must not reach the page


@pytest.mark.django_db
def test_staff_directory(admin_client, client):
    from django.contrib.auth.models import User as U

    from core.models import StaffProfile

    tech = U.objects.create_user("bilal", first_name="Bilal Tech", password="Long-enough-pass1")
    StaffProfile.objects.create(user=tech, designation="Field technician", department="Operations",
                                mobile="03001112222")
    html = admin_client.get(reverse("core:staff")).content.decode()
    assert "Bilal Tech" in html and "Field technician" in html and "Staff (HR)" in html
    assert "Bilal" in admin_client.get(reverse("core:staff"), {"q": "technician"}).content.decode()
    assert "Bilal" not in admin_client.get(reverse("core:staff"), {"q": "accounts"}).content.decode()
    client.force_login(tech)  # no role: not an admin
    assert client.get(reverse("core:staff")).status_code == 403


@pytest.mark.django_db
def test_tax_rates_editable_in_percent_and_old_invoices_keep_rates(admin_client):
    from decimal import Decimal

    from billing.models import InvoiceItemType

    item = InvoiceItemType.objects.create(code="PKG", name="Internet package", prov_tax_rate=Decimal("0.1950"),
                                          adv_tax_rate=Decimal("0.15"), adv_tax_on_prov=True, recurring=True)
    page = admin_client.get(reverse("core:settings"), {"tab": "taxrates"}).content.decode()
    assert "Internet package" in page and "19.5" in page
    form = admin_client.get(reverse("core:crud_edit", args=["taxitem", item.pk])).content.decode()
    assert 'value="19.5' in form  # shown as a percentage
    data = {"code": "XXX", "name": "Internet package", "prov_tax_rate": "16", "fbr_gst_rate": "0",
            "adv_tax_rate": "12.5", "adv_tax_on_prov": "on", "recurring": "on", "sort_order": "60"}
    assert admin_client.post(reverse("core:crud_edit", args=["taxitem", item.pk]), data).status_code == 302
    item.refresh_from_db()
    assert (item.code, item.prov_tax_rate, item.adv_tax_rate) == ("PKG", Decimal("0.1600"), Decimal("0.1250"))
    assert AuditLog.objects.filter(action="invoiceitemtype.update").exists()
    bad = {**data, "prov_tax_rate": "120"}
    assert admin_client.post(reverse("core:crud_edit", args=["taxitem", item.pk]), bad).status_code == 200


@pytest.mark.django_db
def test_audit_fixes_password_page_allow_list_v6_masking_and_night_off_day(admin_client):
    import datetime as dt
    from unittest import mock as _mock

    from django.contrib.auth.models import User as U

    from core.audit import mask
    from core.models import StaffProfile

    other = U.objects.create_user("zara", password="Long-enough-pass1")
    assert admin_client.get(reverse("core:user_password", args=[other.pk])).status_code == 200  # was a 500
    assert mask({"discord_webhook_enc": "gAAA", "name": "x"}) == {"discord_webhook_enc": "***", "name": "x"}

    hr = StaffProfile.objects.create(user=other, shift_start=dt.time(22), shift_end=dt.time(6), weekly_off=6)
    tz = dt.timezone(dt.timedelta(hours=5))
    with _mock.patch("django.utils.timezone.localtime", side_effect=lambda m=None: m):
        # 2026-12-06 is a Sunday: Sunday's night shift is off, Saturday's night shift runs into Sunday morning.
        assert hr.on_shift(dt.datetime(2026, 12, 6, 2, 0, tzinfo=tz)) is True     # tail of Saturday's shift
        assert hr.on_shift(dt.datetime(2026, 12, 6, 23, 0, tzinfo=tz)) is False   # Sunday's shift: off
        assert hr.on_shift(dt.datetime(2026, 12, 7, 2, 0, tzinfo=tz)) is False    # tail of Sunday's shift: off
        assert hr.on_shift(dt.datetime(2026, 12, 7, 23, 0, tzinfo=tz)) is True    # Monday night


def test_allow_list_rejects_ipv6():
    from core.forms import OffsiteForm
    from core.models import SiteSettings

    form = OffsiteForm({"offsite_target": "", "admin_allow_list": "2001:db8::/32"},
                       instance=SiteSettings(), client_ip="2001:db8::1")
    assert not form.is_valid() and "IPv6 is not supported" in str(form.errors)


@pytest.mark.django_db
def test_backup_list_download_and_backup_now(admin_client, settings, tmp_path):
    settings.ICPANEL_BACKUP_DIR = tmp_path
    (tmp_path / "icpanel-20261201-0200.tar.age").write_bytes(b"old")
    (tmp_path / "icpanel-20261202-0200.tar.age").write_bytes(b"encrypted-bytes")
    (tmp_path / "notes.txt").write_text("not a backup")
    os.utime(tmp_path / "icpanel-20261201-0200.tar.age", (1, 1))
    body = admin_client.get(SETTINGS, {"tab": "backup"}).content.decode()
    assert body.index("icpanel-20261202-0200") < body.index("icpanel-20261201-0200") and "notes.txt" not in body

    url = reverse("core:backup_download", args=["icpanel-20261202-0200.tar.age"])
    settings.DEBUG = True  # dev server: Django sends the file itself (pytest-django runs with DEBUG off)
    resp = admin_client.get(url)
    assert b"".join(resp.streaming_content) == b"encrypted-bytes" and "attachment" in resp["Content-Disposition"]
    assert AuditLog.objects.get(action="backup.download").after == {"file": "icpanel-20261202-0200.tar.age"}
    settings.DEBUG = False
    resp = admin_client.get(url)  # production: nginx sends it
    assert resp["X-Accel-Redirect"] == "/protected-backups/icpanel-20261202-0200.tar.age" and resp.content == b""
    for bad in ("notes.txt", "icpanel-20261203-0200.tar.age", "..%2Fetc%2Fpasswd"):
        assert admin_client.get(reverse("core:backup_download", args=[bad])).status_code == 404

    operator = Client()
    operator.force_login(make_user("op3", OPERATOR))
    assert operator.get(url).status_code == 403
    assert operator.post(reverse("core:backup_now")).status_code == 403
    with mock.patch.object(core_views, "service_control", return_value=(True, "backup started")) as run:
        resp = admin_client.post(reverse("core:backup_now"))
    run.assert_called_once_with("backup")
    assert resp.url.endswith("?tab=backup") and AuditLog.objects.filter(action="backup.start").exists()


KEY = b"# created: 2026-12-01\n# public key: age1xyz\nAGE-SECRET-KEY-1" + b"Q" * 58 + b"\n"


@pytest.fixture
def restore_dirs(settings, tmp_path):
    settings.ICPANEL_BACKUP_DIR = tmp_path / "backups"
    settings.ICPANEL_RESTORE_UPLOAD_DIR = tmp_path / "upload"
    settings.ICPANEL_RESTORE_STATE = tmp_path / "state"
    settings.ICPANEL_BACKUP_DIR.mkdir()
    (settings.ICPANEL_BACKUP_DIR / "icpanel-20261202-0200.tar.age").write_bytes(b"age-encryption.org/v1\nx")
    return settings


@pytest.fixture
def super_client(admin_client, admin):
    admin.is_superuser = True
    admin.save()
    return admin_client


def restore_post(client, **extra):
    data = {"source": "icpanel-20261202-0200.tar.age", "password": "Str0ng-pass-123", "confirm": "RESTORE",
            "key_file": SimpleUploadedFile("icpanel-backup-key.txt", KEY), **extra}
    return client.post(reverse("core:backup_restore"), data)


@pytest.mark.django_db
def test_restore_checks_before_starting(admin_client, restore_dirs):
    assert admin_client.get(reverse("core:backup_restore")).status_code == 403  # Admin, not superuser
    admin_client = Client()
    admin_client.force_login(make_user("root3", ADMIN, superuser=True))
    with mock.patch.object(core_views, "service_control") as run:
        errors = restore_post(admin_client, password="wrong", confirm="restore").context["form"].errors
        assert "Wrong password." in errors["password"] and "Type RESTORE in capitals." in errors["confirm"]
        errors = restore_post(admin_client, key_file=SimpleUploadedFile("k.txt", b"hello")).context["form"].errors
        assert "not an age private key" in errors["key_file"][0]
        errors = restore_post(admin_client, source="upload",
                              backup_file=SimpleUploadedFile("b.tar.age", b"PK\x03\x04zip")).context["form"].errors
        assert "not an encrypted icpanel backup" in errors["backup_file"][0]
        assert restore_post(admin_client, source="../../etc/passwd").context["form"].errors["source"]
    run.assert_not_called()
    operator = Client()
    operator.force_login(make_user("op4", OPERATOR))
    assert operator.get(reverse("core:backup_restore")).status_code == 403


@pytest.mark.django_db
def test_restore_starts_helper_with_saved_key(super_client, restore_dirs):
    admin_client = super_client
    upload_dir = restore_dirs.ICPANEL_RESTORE_UPLOAD_DIR
    with mock.patch.object(core_views, "service_control", return_value=(True, "restore started")) as run:
        resp = restore_post(admin_client)
    assert resp.url == reverse("core:backup_restore_progress")
    action, backup, key_name, user = run.call_args.args
    assert (action, backup, user) == ("restore", "icpanel-20261202-0200.tar.age", "boss")
    assert (upload_dir / key_name).read_bytes() == KEY
    assert AuditLog.objects.get(action="backup.restore_start").after == {"file": backup}

    with mock.patch.object(core_views, "service_control", return_value=(True, "restore started")) as run:
        restore_post(admin_client, source="upload",
                     backup_file=SimpleUploadedFile("old.tar.age", b"age-encryption.org/v1\nsecret"))
    backup = run.call_args.args[1]
    assert backup.startswith("upload-") and (upload_dir / backup).read_bytes() == b"age-encryption.org/v1\nsecret"

    with mock.patch.object(core_views, "service_control", return_value=(False, "a restore is already running")):
        before = set(upload_dir.iterdir())
        body = restore_post(admin_client, source="upload",
                            backup_file=SimpleUploadedFile("b.tar.age", b"age-encryption.org/v1\n")).content.decode()
    assert "a restore is already running" in body and set(upload_dir.iterdir()) == before  # its files removed


@pytest.mark.django_db
def test_restore_state_needs_no_login(client, restore_dirs):
    url = reverse("core:restore_state")
    assert client.get(url).json() == {"state": "none", "step": ""}
    restore_dirs.ICPANEL_RESTORE_STATE.write_text("running Restoring the database\n")
    assert client.get(url).json() == {"state": "running", "step": "Restoring the database"}
    restore_dirs.ICPANEL_RESTORE_STATE.write_text("<script> x\n")
    assert client.get(url).json()["state"] == "none"


@pytest.mark.django_db
def test_restore_upload_auth_lets_only_superuser_post(client, admin):
    url = reverse("core:restore_upload_auth")
    assert client.get(url, headers={"X-Original-Method": "POST"}).status_code == 403
    assert client.get(url, headers={"X-Original-Method": "GET"}).status_code == 204  # Django sends it to login
    client.force_login(admin)
    assert client.get(url, headers={"X-Original-Method": "POST"}).status_code == 403
    admin.is_superuser = True
    admin.save()
    assert client.get(url, headers={"X-Original-Method": "POST"}).status_code == 204


@pytest.mark.django_db
def test_restore_note_writes_audit_row(admin):
    call_command("restore_note", "--file", "icpanel-20261202-0200.tar.age", "--user", "boss")
    call_command("restore_note", "--file", "upload-x.tar.age", "--user", "gone-user")
    rows = AuditLog.objects.filter(action="backup.restore").order_by("pk")
    assert [(r.user, r.username) for r in rows] == [(admin, "boss"), (None, "gone-user")]
