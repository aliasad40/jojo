from django.urls import path

from billing import views

app_name = "billing"

urlpatterns = [
    path("", views.invoices, name="invoices"),
    path("new/", views.invoice_create, name="invoice_create"),
    path("<int:pk>/", views.invoice_detail, name="invoice_detail"),
    path("<int:pk>/pay/", views.invoice_pay, name="invoice_pay"),
    path("<int:pk>/void/", views.invoice_void, name="invoice_void"),
    path("<int:pk>/print/", views.invoice_print, name="invoice_print"),
    path("<int:pk>/pdf/", views.invoice_pdf, name="invoice_pdf"),
    path("payments/", views.payments, name="payments"),
    path("cash/", views.cash_summary, name="cash_summary"),
    path("finance/", views.finance, name="finance"),
]
