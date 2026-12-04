import json
import os
import re
import secrets
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.paginator import Paginator
from django.db import DatabaseError, transaction
from django.db.models import ProtectedError, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from billing.models import InvoiceItemType
from compliance.models import PortAppMap
from core import updater
from core.audit import audit, snapshot
from core.forms import (
    UPLOADED,
    AreaForm,
    CityForm,
    CompanyForm,
    DateTimeForm,
    DistrictForm,
    NotificationsForm,
    OffsiteForm,
    PortAppMapForm,
    RestoreForm,
    StaffProfileForm,
    TaxBillingForm,
    TaxItemForm,
    UserCreateForm,
    UserEditForm,
    UserPasswordForm,
)
from core.management.commands.cleanup_data import CATEGORIES, CATEGORY_LABELS
from core.models import THEMES, AuditLog, SiteSettings, StaffProfile
from core.roles import ADMIN, ALL_ROLES, role_required
from core.updater import read_status
from core.utils import SERVICES, client_ip, run_nas_sync, service_control, service_states
from core.version import current_version
from customers.models import Area, City, District
from customers.services import fill_district
from radius.views import nas_rows

User = get_user_model()

TABS = [
    ("company", "Company & branding"),
    ("tax", "Tax & billing"),
    ("taxrates", "Tax rates"),
    ("cities", "Cities, districts & areas"),
    ("nas", "NAS"),
    ("notifications", "Notifications"),
    ("portmap", "Port-to-app map"),
    ("offsite", "Off-site & allow-list"),
    ("backup", "Backup status"),
    ("datetime", "Date & time"),
    ("system", "System"),
]
TAB_ICONS = {
    "company": "bi-building",
    "tax": "bi-percent",
    "taxrates": "bi-calculator",
    "cities": "bi-geo-alt",
    "nas": "bi-router",
    "notifications": "bi-bell",
    "portmap": "bi-diagram-3",
    "offsite": "bi-cloud-arrow-up",
    "backup": "bi-database-check",
    "datetime": "bi-clock",
    "system": "bi-hdd-rack",
    "cleanup": "bi-eraser",
}
SETTINGS_FORMS = {
    "company": CompanyForm,
    "tax": TaxBillingForm,
    "notifications": NotificationsForm,
    "offsite": OffsiteForm,
    "datetime": DateTimeForm,
}

# Simple CRUD lists shown inside Settings tabs: kind -> (model, form, tab)
CRUD = {
    "city": (City, CityForm, "cities"),
    "district": (District, DistrictForm, "cities"),
    "area": (Area, AreaForm, "cities"),
    "port": (PortAppMap, PortAppMapForm, "portmap"),
    "taxitem": (InvoiceItemType, TaxItemForm, "taxrates"),
}

OFFSITE_STAMP = Path("/var/lib/icpanel/offsite.stamp")
BACKUP_KEY_FILE = Path("/root/icpanel-backup-key.txt")
USER_FIELDS = ["username", "first_name", "email", "is_active", "is_superuser", "groups"]


def _settings_snapshot(site):
    return snapshot(site, [f.name for f in site._meta.fields if f.name != "id"])


def _mtime(path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    except OSError:
        return None


def backup_status():
    """Newest backup file, last off-site sync and whether the backup private key is still on the server."""
    newest = None
    try:
        for entry in Path(settings.ICPANEL_BACKUP_DIR).iterdir():
            mtime = _mtime(entry) if entry.is_file() else None
            if mtime and (newest is None or mtime > newest):
                newest = mtime
    except OSError:
        pass
    try:
        key_present = BACKUP_KEY_FILE.exists()
    except OSError:  # /root not readable by the panel user: unknown
        key_present = None
    return {"last_backup": newest, "last_offsite": _mtime(OFFSITE_STAMP), "key_present": key_present}


def _apply_time_settings(request, site):
    """Push the chosen timezone (and NTP server) to the server OS; routers get it on the next NAS-script apply."""
    ok, msg = service_control("set-timezone", site.timezone)
    (messages.success if ok else messages.warning)(request, f"Server timezone: {msg}")
    if site.ntp_server:
        ok, msg = service_control("set-ntp", site.ntp_server)
        (messages.success if ok else messages.warning)(request, f"Server NTP: {msg}")
    messages.info(request, "Re-apply the NAS script on each router to push this timezone to them.")


def _run_cleanup(request):
    """Superuser-gated (the tab is only reachable by superusers); runs the cleanup_data command."""
    if request.POST.get("confirm") != "CLEAN":
        messages.error(request, "Type CLEAN to confirm. Nothing was deleted.")
        return redirect(f"{reverse('core:settings')}?tab=cleanup")
    cats = [c for c in request.POST.getlist("categories") if c in CATEGORIES]
    if not cats:
        messages.error(request, "Select at least one category to clear.")
        return redirect(f"{reverse('core:settings')}?tab=cleanup")
    if "ipdr" in cats and request.POST.get("confirm_ipdr") != "IPDR":
        messages.error(request, "IPDR logs are PTA records: type IPDR in the second box. Nothing was deleted.")
        return redirect(f"{reverse('core:settings')}?tab=cleanup")
    backup = bool(request.POST.get("backup"))
    out = StringIO()
    try:
        call_command("cleanup_data", categories=",".join(cats), yes=True, backup=backup, stdout=out)
    except (CommandError, DatabaseError) as exc:
        messages.error(request, f"Cleanup failed, nothing deleted: {exc}")
        return redirect(f"{reverse('core:settings')}?tab=cleanup")
    audit(request, "data.cleanup", after={"categories": sorted(cats), "backup": backup})
    lines = out.getvalue().strip().splitlines()
    messages.success(request, lines[-1] if lines else "Cleanup complete.")
    return redirect(f"{reverse('core:settings')}?tab=cleanup")


@role_required(ADMIN)
def settings_view(request):
    # Go-live cleanup wipes data, so it is superuser-only and hidden from other admins.
    visible = list(TABS) + ([("cleanup", "Go-live cleanup")] if request.user.is_superuser else [])
    tab = request.GET.get("tab", "company")
    if tab not in dict(visible):
        tab = "company"
    site = SiteSettings.load()
    tabs = [(key, label, TAB_ICONS[key]) for key, label in visible]
    ctx = {"tabs": tabs, "tab": tab, "tab_label": dict(visible)[tab], "site_obj": site}
    if tab == "cleanup":
        if request.method == "POST":
            return _run_cleanup(request)
        ctx["cleanup_categories"] = [(key, CATEGORY_LABELS[key]) for key in CATEGORIES]
        return render(request, "core/settings.html", ctx)
    form_class = SETTINGS_FORMS.get(tab)
    if form_class:
        kwargs = {"client_ip": client_ip(request)} if tab == "offsite" else {}
        if request.method == "POST":
            before = _settings_snapshot(site)
            form = form_class(request.POST, request.FILES, instance=site, **kwargs)
            if form.is_valid():
                with transaction.atomic():
                    site = form.save()
                    audit(request, f"settings.{tab}", site, before, _settings_snapshot(site))
                    filled = 0
                    if tab == "company" and site.district:
                        filled = fill_district(site.district, request.user, request=request)
                messages.success(request, "Settings saved.")
                if filled:
                    messages.info(request, f"District {site.district} set on {filled} customer(s) that had none.")
                if tab == "offsite" and "admin_allow_list" in form.changed_data:
                    ok, msg = run_nas_sync()
                    (messages.success if ok else messages.warning)(request, msg)
                if tab == "datetime":
                    _apply_time_settings(request, site)
                return redirect(f"{reverse('core:settings')}?tab={tab}")
        else:
            form = form_class(instance=site, **kwargs)
        ctx["form"] = form
    elif request.method == "POST":
        raise Http404
    if tab == "cities":
        ctx["cities"] = City.objects.prefetch_related("areas")
        ctx["districts"] = District.objects.all()
    elif tab == "nas":
        ctx["routers"] = nas_rows()
    elif tab == "portmap":
        ctx["ports"] = PortAppMap.objects.all()
    elif tab == "taxrates":
        ctx["tax_items"] = InvoiceItemType.objects.order_by("sort_order", "code")
    elif tab == "backup":
        status = backup_status()
        now = timezone.now()
        status["backup_stale"] = not status["last_backup"] or now - status["last_backup"] > timedelta(
            hours=site.rule("backup_stale_hours")
        )
        offsite_limit = timedelta(hours=site.rule("offsite_stale_hours"))
        status["offsite_stale"] = bool(site.offsite_target) and (
            not status["last_offsite"] or now - status["last_offsite"] > offsite_limit
        )
        ctx["backup"] = status
        ctx["backup_files"] = backup_files()
    elif tab == "system":
        states, ctx["status_error"] = service_states()
        ctx["services"] = [(key, label, warning, states[key]) for key, (label, warning) in SERVICES.items()]
        ctx["update"] = read_status()
        ctx["current_version"] = current_version()
    return render(request, "core/settings.html", ctx)


# ---- System (services and reboot) ---------------------------------------------------------------------------------

SYSTEM_TAB = "?tab=system"


def _system_action(request, action, args, details, done, back=SYSTEM_TAB):
    ok, out = service_control(*args)
    audit(request, action, after={**details, "ok": ok, **({} if ok else {"error": out})})
    (messages.success if ok else messages.error)(request, done if ok else out)
    return redirect(reverse("core:settings") + back)


@role_required(ADMIN)
@require_POST
def system_restart(request):
    key = request.POST.get("service", "")
    if key not in SERVICES:
        raise Http404
    return _system_action(request, "system.restart", ["restart", key], {"service": key},
                          f"{SERVICES[key][0]} restarted.")


@role_required(ADMIN)
@require_POST
def system_reboot(request):
    if request.POST.get("confirm", "").strip() != "REBOOT":
        messages.error(request, "Type REBOOT to confirm.")
        return redirect(reverse("core:settings") + SYSTEM_TAB)
    return _system_action(request, "system.reboot", ["reboot"], {},
                          "Server reboot scheduled in 1 minute. Use Cancel reboot to stop it.")


def _update_refused(request, out):
    """Show the helper's "already running" (exit 75) and "not newer" (exit 65) refusals as plain notices.
    Returns False for any other error, which the caller shows as an error."""
    detail = out.rpartition("icpanel-service-control: ")[2].strip()
    if "failed (75)" in out and "update is already running" in out:
        try:  # selfupdate.sh writes "<state> <progress message>"
            progress = settings.ICPANEL_UPDATE_STATE.read_text(encoding="utf-8").partition(" ")[2].strip()[:200]
        except OSError:
            progress = ""
        messages.info(request, "An update is already running" + (f": {progress}." if progress else "."))
    elif "failed (65)" in out:
        messages.info(request, detail[:1].upper() + detail[1:] + ".")
    else:
        return False
    return True


@role_required(ADMIN)
@require_POST
def update_now(request):
    status = read_status()
    version = status.get("latest")
    if not status.get("available"):
        messages.error(request, "No update available to apply.")
        return redirect(reverse("core:settings") + SYSTEM_TAB)
    ok, out = service_control("self-update", version)
    audit(request, "system.update", after={"version": version, "ok": ok, **({} if ok else {"error": out})})
    if ok:
        messages.success(request, f"Update to {version} started; the panel will back up and restart shortly.")
    elif not _update_refused(request, out):
        messages.error(request, out)
    return redirect(reverse("core:settings") + SYSTEM_TAB)


@role_required(ADMIN)
@require_POST
def update_check(request):
    """The hourly check, run now: refreshes the status the System tab and login banner read."""
    status = updater.check()
    if status.get("apply_triggered") is False and _update_refused(request, status.get("apply_message", "")):
        return redirect(reverse("core:settings") + SYSTEM_TAB)  # auto-update is on and the helper refused
    if status["available"]:
        messages.info(request, f"New version {status['latest']} available.")
    elif status["latest"]:
        messages.success(request, f"You are on the latest version ({status['current']}).")
    else:
        messages.warning(request, "No release found on GitHub (none published yet, or GitHub unreachable).")
    return redirect(reverse("core:settings") + SYSTEM_TAB)


@role_required(ADMIN)
@require_POST
def update_auto(request):
    site = SiteSettings.load()
    site.auto_update = bool(request.POST.get("auto_update"))
    site.save(update_fields=["auto_update"])
    audit(request, "settings.auto_update", after={"auto_update": site.auto_update})
    messages.success(request, "Auto-update turned on." if site.auto_update else "Auto-update turned off.")
    return redirect(reverse("core:settings") + SYSTEM_TAB)


# ---- Backups (Settings > Backup) ----------------------------------------------------------------------------------

BACKUP_NAME = re.compile(r"\Aicpanel-\d{8}-\d{4}\.tar\.age\Z")  # what installer/backup.sh writes


def backup_files():
    """[(name, size, mtime)] newest first. Encrypted files from icpanel-backup (02:00 daily, kept 14 days)."""
    files = []
    try:
        for entry in Path(settings.ICPANEL_BACKUP_DIR).iterdir():
            if BACKUP_NAME.match(entry.name) and entry.is_file():
                stat = entry.stat()
                files.append((entry.name, stat.st_size, datetime.fromtimestamp(stat.st_mtime, tz=UTC)))
    except OSError:
        pass
    return sorted(files, key=lambda f: f[2], reverse=True)


@role_required(ADMIN)
@require_POST
def backup_now(request):
    return _system_action(request, "backup.start", ["backup"], {},
                          "Backup started. It appears in the list below in a minute or two (refresh the page).",
                          back="?tab=backup")


@role_required(ADMIN)
def backup_download(request, name):
    if not BACKUP_NAME.match(name) or name not in {f[0] for f in backup_files()}:
        raise Http404
    audit(request, "backup.download", after={"file": name})
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if settings.DEBUG:  # dev server: no nginx in front
        return FileResponse(open(Path(settings.ICPANEL_BACKUP_DIR) / name, "rb"), as_attachment=True, filename=name)
    # nginx sends the file (location /protected-backups/, internal): no gunicorn timeout on multi-GB files.
    return HttpResponse(headers={**headers, "X-Accel-Redirect": f"/protected-backups/{name}",
                                 "Content-Type": "application/octet-stream"})


def _save_restore_upload(form):
    """Write the key (and an uploaded backup) into the upload dir under random names. Returns (backup, key) names."""
    upload_dir = Path(settings.ICPANEL_RESTORE_UPLOAD_DIR)
    upload_dir.mkdir(mode=0o700, exist_ok=True)
    token = secrets.token_hex(16)
    key_name = f"key-{token}.txt"
    fd = os.open(upload_dir / key_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(form.cleaned_data["key_file"])
    backup = form.cleaned_data["source"]
    if backup == UPLOADED:
        backup = f"upload-{token}.tar.age"
        upload, dest = form.cleaned_data["backup_file"], upload_dir / backup
        temp = getattr(upload, "temporary_file_path", None)
        if temp and Path(temp()).parent == upload_dir:
            os.replace(temp(), dest)  # already on disk in this directory: a rename, not a multi-GB copy
            os.chmod(dest, 0o600)
        else:
            with open(dest, "xb") as fh:
                for chunk in upload.chunks():
                    fh.write(chunk)
    return backup, key_name


@role_required(ADMIN)
def backup_restore(request):
    if not request.user.is_superuser:  # a restore replaces users and the audit log
        raise PermissionDenied
    backups = backup_files()
    form = RestoreForm(request.POST or None, request.FILES or None, user=request.user, backups=backups)
    if request.method == "POST" and form.is_valid():
        backup, key_name = _save_restore_upload(form)
        # Written before the restore, so it is in the safety backup; restore_note records it in the restored database.
        audit(request, "backup.restore_start", after={"file": backup})
        ok, out = service_control("restore", backup, key_name, request.user.get_username())
        if ok:
            return redirect("core:backup_restore_progress")
        for name in (key_name, backup if backup.startswith("upload-") else None):
            if name:
                (Path(settings.ICPANEL_RESTORE_UPLOAD_DIR) / name).unlink(missing_ok=True)
        messages.error(request, out)
    return render(request, "core/form.html", {
        "form": form, "title": "Restore from a backup", "icon": "bi-database-up", "submit": "Restore",
        "back": reverse("core:settings") + "?tab=backup",
        "subtitle": "Replaces the whole database, the settings, the logo and the CNIC pictures with the backup's. "
                    "A backup of the current state is made first. Everyone is logged out; afterwards log in with "
                    "the accounts from the backup. This server keeps its own address, certificate and database "
                    "password. NAT logs (Annex-A) are not part of a backup. Uploads up to 5 GB; for a larger file "
                    "copy it to /var/backups/icpanel/ (WinSCP) and pick it in the list."})


@role_required(ADMIN)
def backup_restore_progress(request):
    return render(request, "core/restore_progress.html")


def restore_upload_auth(request):
    """nginx auth_request for the restore URL: a POST (up to 5 GB) is read only for a superuser session.

    Without it nginx buffers the whole body to disk before Django sees the request, for anyone.
    """
    if request.headers.get("X-Original-Method") != "POST" or request.user.is_superuser:
        return HttpResponse(status=204)
    return HttpResponse(status=403)


def restore_state(request):
    """{"state": none|running|done|failed, "step": text}. No login and no database: the restore replaces both."""
    try:
        state, _, step = settings.ICPANEL_RESTORE_STATE.read_text().strip().partition(" ")
    except OSError:
        state, step = "none", ""
    return JsonResponse({"state": state if state in ("running", "done", "failed") else "none", "step": step[:200]})


@role_required(ADMIN)
@require_POST
def system_cancel_reboot(request):
    return _system_action(request, "system.cancel_reboot", ["cancel-reboot"], {}, "Scheduled reboot cancelled.")


def _crud(kind):
    if kind not in CRUD:
        raise Http404
    return CRUD[kind]


@role_required(ADMIN)
def crud_edit(request, kind, pk=None):
    model, form_class, tab = _crud(kind)
    obj = get_object_or_404(model, pk=pk) if pk else None
    before = snapshot(obj) if obj else None
    initial = {"city": request.GET.get("city")} if kind == "area" and not obj else None
    form = form_class(request.POST or None, instance=obj, initial=initial)
    back = f"{reverse('core:settings')}?tab={tab}"
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            obj = form.save()
            audit(request, f"{model._meta.model_name}.{'update' if before else 'create'}", obj, before, snapshot(obj))
        messages.success(request, f"Saved {obj}.")
        return redirect(back)
    title = f"{'Edit' if obj else 'Add'} {model._meta.verbose_name}"
    ctx = {"form": form, "title": title, "back": back, "icon": TAB_ICONS[tab]}
    return render(request, "core/form.html", ctx)


@role_required(ADMIN)
@require_POST
def crud_delete(request, kind, pk):
    model, _, tab = _crud(kind)
    obj = get_object_or_404(model, pk=pk)
    before, label = snapshot(obj), str(obj)
    try:
        with transaction.atomic():
            obj.delete()
            name = model._meta.model_name
            audit(request, f"{name}.delete", before=before, object_type=model._meta.label, object_id=pk)
    except ProtectedError:
        messages.error(request, f"Cannot delete {label}: it is in use.")
    else:
        messages.success(request, f"Deleted {label}.")
    return redirect(f"{reverse('core:settings')}?tab={tab}")


# ---- Users -------------------------------------------------------------------------------------------------------


def _active_admins():
    return User.objects.filter(is_active=True).filter(Q(is_superuser=True) | Q(groups__name=ADMIN)).distinct()


def role_of(user):
    if user.is_superuser:
        return ADMIN
    names = {g.name for g in user.groups.all()}
    return next((r for r in ALL_ROLES if r in names), "")


def is_last_admin(user):
    return user.is_active and role_of(user) == ADMIN and not _active_admins().exclude(pk=user.pk).exists()


def set_role(user, role):
    user.groups.remove(*Group.objects.filter(name__in=ALL_ROLES))
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    if role != ADMIN and user.is_superuser:
        user.is_superuser = False
        user.save(update_fields=["is_superuser"])


def _user_form(request, form, title, hform):
    ctx = {"form": form, "hform": hform, "title": title, "back": reverse("core:users"), "icon": "bi-person-badge"}
    return render(request, "core/user_form.html", ctx)


def _superuser_gate(request, form):
    """Only a superuser may grant or revoke superuser; for anyone else the field is not on the form."""
    if not request.user.is_superuser:
        form.fields.pop("is_superuser")
    return form


def _hr_form(request, user=None):
    profile = (StaffProfile.objects.filter(user=user).first() if user else None) or StaffProfile()
    return StaffProfileForm(request.POST or None, instance=profile, prefix="hr")


def _save_hr(hform, user):
    profile = hform.save(commit=False)
    profile.user = user
    profile.save()


def _user_snapshot(user):
    return snapshot(user, USER_FIELDS)


def _managed_user(request, pk):
    """The target user; only a superuser may change a superuser (else an Admin could reset its password and log in)."""
    user = get_object_or_404(User, pk=pk)
    if user.is_superuser and not request.user.is_superuser:
        raise PermissionDenied
    return user


@role_required(ADMIN)
def users(request):
    rows = User.objects.prefetch_related("groups").select_related("staff").order_by("username")
    return render(request, "core/users.html", {"rows": [(u, role_of(u), getattr(u, "staff", None)) for u in rows]})


@role_required(ADMIN)
def user_new(request):
    form = _superuser_gate(request, UserCreateForm(request.POST or None))
    hform = _hr_form(request)
    if request.method == "POST" and form.is_valid() & hform.is_valid():  # bitwise: show every error
        with transaction.atomic():
            user = form.save()
            set_role(user, form.cleaned_data["role"])
            _save_hr(hform, user)
            audit(request, "user.create", user, after={**_user_snapshot(user), **snapshot(user.staff)})
        messages.success(request, f"User {user.username} created.")
        return redirect("core:users")
    return _user_form(request, form, "Add user", hform)


@role_required(ADMIN)
def user_edit(request, pk):
    user = _managed_user(request, pk)
    was_superuser = user.is_superuser  # is_valid() copies the posted value onto the instance
    form = _superuser_gate(request, UserEditForm(request.POST or None, instance=user, initial={"role": role_of(user)}))
    hform = _hr_form(request, user)
    if request.method == "POST" and form.is_valid() & hform.is_valid():
        role = form.cleaned_data["role"]
        if role != role_of(user) and user == request.user:
            form.add_error("role", "You cannot change your own role.")
        elif user == request.user and user.is_superuser != was_superuser:
            form.add_error("is_superuser", "You cannot change your own superuser status.")
        elif role != ADMIN and is_last_admin(user):
            form.add_error("role", "This is the last active Admin.")
        else:
            before = _user_snapshot(user)
            with transaction.atomic():
                user = form.save()
                set_role(user, role)
                _save_hr(hform, user)
                audit(request, "user.update", user, before, _user_snapshot(user))
            messages.success(request, f"User {user.username} saved.")
            return redirect("core:users")
    title = f"Edit user {user.username}"
    return _user_form(request, form, title, hform)


@role_required(ADMIN)
@require_POST
def user_toggle(request, pk):
    user = _managed_user(request, pk)
    if user == request.user:
        messages.error(request, "You cannot deactivate yourself.")
    elif is_last_admin(user):
        messages.error(request, "You cannot deactivate the last active Admin.")
    else:
        before = _user_snapshot(user)
        user.is_active = not user.is_active
        with transaction.atomic():
            user.save(update_fields=["is_active"])
            audit(request, "user.activate" if user.is_active else "user.deactivate", user, before, _user_snapshot(user))
        messages.success(request, f"User {user.username} {'activated' if user.is_active else 'deactivated'}.")
    return redirect("core:users")


@role_required(ADMIN)
def user_password(request, pk):
    user = _managed_user(request, pk)
    form = UserPasswordForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            form.save()
            audit(request, "user.password_reset", user)
        messages.success(request, f"Password for {user.username} changed.")
        return redirect("core:users")
    title = f"Reset password for {user.username}"
    ctx = {"form": form, "title": title, "back": reverse("core:users"), "icon": "bi-key"}
    return render(request, "core/form.html", ctx)


# ---- Audit log ---------------------------------------------------------------------------------------------------


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


@role_required(ADMIN)
def audit_log(request):
    g = request.GET
    rows = AuditLog.objects.all()
    if g.get("user"):
        rows = rows.filter(username__icontains=g["user"].strip())
    if g.get("action"):
        rows = rows.filter(action__icontains=g["action"].strip())
    if g.get("object_type"):
        rows = rows.filter(object_type__icontains=g["object_type"].strip())
    if d := _parse_date(g.get("date_from")):
        rows = rows.filter(at__date__gte=d)
    if d := _parse_date(g.get("date_to")):
        rows = rows.filter(at__date__lte=d)
    page = Paginator(rows, 50).get_page(g.get("page"))
    for row in page:
        row.before_json = "" if row.before is None else json.dumps(row.before, indent=2, ensure_ascii=False)
        row.after_json = "" if row.after is None else json.dumps(row.after, indent=2, ensure_ascii=False)
    query = g.copy()
    query.pop("page", None)
    return render(request, "core/audit.html", {"page": page, "f": g, "query": query.urlencode()})



@login_required
@require_POST
def set_theme(request):
    """Any staff user picks their own colour theme (stored on their staff profile)."""
    theme = request.POST.get("theme", "")
    if theme not in dict(THEMES):
        raise Http404
    profile, _ = StaffProfile.objects.get_or_create(user=request.user)
    profile.theme = theme
    profile.save(update_fields=["theme"])
    back = request.POST.get("next") or request.META.get("HTTP_REFERER", "")
    if url_has_allowed_host_and_scheme(back, {request.get_host()}, require_https=request.is_secure()):
        return redirect(back)
    return redirect("nms:dashboard")


@login_required
def about(request):
    return render(request, "core/about.html", {"version": current_version()})


@role_required(ADMIN)
def staff(request):
    """HR directory: every staff account with designation, contact, shift and who is on shift now."""
    q = request.GET.get("q", "").strip()
    rows = User.objects.select_related("staff").prefetch_related("groups").order_by("first_name", "username")
    if request.GET.get("status") != "all":
        rows = rows.filter(is_active=True)
    if q:
        rows = rows.filter(Q(username__icontains=q) | Q(first_name__icontains=q) | Q(staff__designation__icontains=q)
                           | Q(staff__department__icontains=q) | Q(staff__mobile__icontains=q))
    people = [(u, role_of(u), getattr(u, "staff", None)) for u in rows]
    on_shift = sum(1 for _u, _r, hr in people if hr and hr.on_shift())
    return render(request, "core/staff.html", {"people": people, "q": q, "on_shift": on_shift,
                                               "status": request.GET.get("status", "")})
