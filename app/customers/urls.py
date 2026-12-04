from django.urls import path

from customers import views

app_name = "customers"

urlpatterns = [
    path("", views.customer_list, name="list"),
    path("add/", views.customer_create, name="create"),
    path("areas/", views.area_options, name="areas"),
    path("draft/<int:pk>/", views.draft_resume, name="draft_resume"),
    path("draft/<int:pk>/step/<int:step>/", views.draft_step, name="draft_step"),
    path("draft/<int:pk>/discard/", views.draft_discard, name="draft_discard"),
    path("<int:pk>/", views.customer_profile, name="profile"),
    path("<int:pk>/edit/", views.customer_edit, name="edit"),
    path("<int:pk>/kyc/<slug:side>/", views.kyc_file, name="kyc"),
    path("<int:pk>/contract/", views.contract_print, name="contract"),
    path("<int:pk>/contract/pdf/", views.contract_pdf, name="contract_pdf"),
    path("<int:pk>/action/<slug:action>/", views.customer_action, name="action"),
    path("<int:pk>/reopen/", views.customer_reopen, name="reopen"),
    path("packages/", views.package_list, name="packages"),
    path("packages/add/", views.package_edit, name="package_create"),
    path("packages/<int:pk>/", views.package_edit, name="package_edit"),
]
