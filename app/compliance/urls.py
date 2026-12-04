from django.urls import path

from . import views

app_name = "compliance"

urlpatterns = [
    path("", views.home, name="home"),
    path("connection-logs/", views.connection_logs, name="connection_logs"),
    path("annex-b/", views.annex_b, name="annex_b"),
    path("sessions/", views.session_history, name="sessions"),
    path("inspection-report/", views.inspection_report, name="inspection_report"),
    path("inspection-report/fill/", views.inspection_report_fill, name="inspection_report_fill"),
    path("inspection-report/pdf/", views.inspection_report_pdf, name="inspection_report_pdf"),
    path("archive/", views.archive, name="archive"),
    path("archive/<int:pk>/download/", views.archive_download, name="archive_download"),
]
