from django.urls import path

from . import views

app_name = "compliance"

urlpatterns = [
    path("", views.home, name="home"),
    path("connection-logs/", views.connection_logs, name="connection_logs"),
    path("annex-b/", views.annex_b, name="annex_b"),
    path("sessions/", views.session_history, name="sessions"),
    path("router-logs/", views.router_logs, name="router_logs"),
    path("archive/", views.archive, name="archive"),
    path("archive/<int:pk>/download/", views.archive_download, name="archive_download"),
]
