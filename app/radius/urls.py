from django.urls import path
from django.views.generic import RedirectView

from radius import views

app_name = "radius"

urlpatterns = [
    path("online/", views.online, name="online"),
    path("online/<int:pk>/disconnect/", views.online_disconnect, name="online_disconnect"),
    path("attempts/", views.login_attempts, name="attempts"),
    path("nas/", views.router_list, name="routers"),
    path("nas/add/", views.router_edit, name="router_create"),
    path("nas/<int:pk>/", views.router_edit, name="router_edit"),
    path("nas/<int:pk>/delete/", views.router_delete, name="router_delete"),
    path("nas/<int:pk>/script/", views.router_script, name="router_script"),
    path("nas/<int:pk>/test/", views.nas_test, name="nas_test"),
    path("nas/<int:pk>/secret/", views.nas_secret, name="nas_secret"),
    path("routers/", RedirectView.as_view(pattern_name="radius:routers")),  # old bookmarks
]
