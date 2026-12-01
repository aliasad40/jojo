from django.urls import path

from nms import views

app_name = "nms"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("nms/", views.status, name="status"),
    path("nms/router/<int:pk>/", views.router_detail, name="router"),
    path("nms/alerts/<int:pk>/ack/", views.acknowledge, name="acknowledge"),
    path("nms/telegram-test/", views.telegram_test, name="telegram_test"),
]
