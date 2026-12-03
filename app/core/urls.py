from django.contrib.auth import views as auth_views
from django.urls import path

from core import views

app_name = "core"

urlpatterns = [
    path("login/", auth_views.LoginView.as_view(redirect_authenticated_user=True), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("settings/", views.settings_view, name="settings"),
    path("settings/system/restart/", views.system_restart, name="system_restart"),
    path("settings/system/reboot/", views.system_reboot, name="system_reboot"),
    path("settings/system/cancel-reboot/", views.system_cancel_reboot, name="system_cancel_reboot"),
    path("settings/system/update/", views.update_now, name="update_now"),
    path("settings/system/check-update/", views.update_check, name="update_check"),
    path("settings/system/auto-update/", views.update_auto, name="update_auto"),
    path("settings/backup/now/", views.backup_now, name="backup_now"),
    path("settings/backup/restore/", views.backup_restore, name="backup_restore"),
    path("settings/backup/restore/progress/", views.backup_restore_progress, name="backup_restore_progress"),
    path("settings/backup/restore/auth/", views.restore_upload_auth, name="restore_upload_auth"),
    path("restore-state/", views.restore_state, name="restore_state"),
    path("settings/backup/<str:name>/", views.backup_download, name="backup_download"),
    path("settings/<str:kind>/new/", views.crud_edit, name="crud_new"),
    path("settings/<str:kind>/<int:pk>/", views.crud_edit, name="crud_edit"),
    path("settings/<str:kind>/<int:pk>/delete/", views.crud_delete, name="crud_delete"),
    path("staff/", views.staff, name="staff"),
    path("users/", views.users, name="users"),
    path("users/new/", views.user_new, name="user_new"),
    path("users/<int:pk>/", views.user_edit, name="user_edit"),
    path("users/<int:pk>/toggle/", views.user_toggle, name="user_toggle"),
    path("users/<int:pk>/password/", views.user_password, name="user_password"),
    path("audit/", views.audit_log, name="audit"),
    path("theme/", views.set_theme, name="set_theme"),
    path("about/", views.about, name="about"),
]
