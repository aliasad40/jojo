from django.urls import path

from customers import views

app_name = "customers"

urlpatterns = [
    path("", views.customer_list, name="list"),
    path("add/", views.customer_create, name="create"),
    path("<int:pk>/", views.customer_profile, name="profile"),
    path("<int:pk>/edit/", views.customer_edit, name="edit"),
    path("<int:pk>/action/<slug:action>/", views.customer_action, name="action"),
    path("packages/", views.package_list, name="packages"),
    path("packages/add/", views.package_edit, name="package_create"),
    path("packages/<int:pk>/", views.package_edit, name="package_edit"),
]
