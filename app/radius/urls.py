from django.urls import path

from radius import views

app_name = "radius"

urlpatterns = [
    path("online/", views.online, name="online"),
    path("online/<int:pk>/disconnect/", views.online_disconnect, name="online_disconnect"),
    path("routers/", views.router_list, name="routers"),
    path("routers/add/", views.router_edit, name="router_create"),
    path("routers/<int:pk>/", views.router_edit, name="router_edit"),
    path("routers/<int:pk>/delete/", views.router_delete, name="router_delete"),
    path("routers/<int:pk>/script/", views.router_script, name="router_script"),
]
