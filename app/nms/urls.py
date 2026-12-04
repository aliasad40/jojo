from django.urls import path

from nms import views

app_name = "nms"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("nms/", views.status, name="status"),
    path("nms/router/<int:pk>/", views.router_detail, name="router"),
    path("nms/router/<int:pk>/traffic/add/", views.traffic_add, name="traffic_add"),
    path("nms/traffic/<int:pk>/", views.traffic_view, name="traffic"),
    path("nms/traffic/<int:pk>/remove/", views.traffic_remove, name="traffic_remove"),
    path("nms/alerts/<int:pk>/ack/", views.acknowledge, name="acknowledge"),
    path("nms/alerts/<int:pk>/resolve/", views.resolve, name="resolve"),
    path("nms/discord-test/", views.discord_test, name="discord_test"),
]
