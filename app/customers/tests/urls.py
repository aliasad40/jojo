"""Test URLconf: this app's real URLs plus stubs for the names base.html needs from other apps."""

from django.http import HttpResponse
from django.urls import include, path


def _stub(request):
    return HttpResponse("stub")


def _namespace(name, *url_names):
    return path(f"_{name}/", include(([path(f"{n}/", _stub, name=n) for n in url_names], name)))


urlpatterns = [
    path("customers/", include("customers.urls")),
    path("radius/", include("radius.urls")),
    _namespace("nms", "dashboard", "status"),
    _namespace("billing", "invoices"),
    _namespace("helpdesk", "tickets"),
    _namespace("compliance", "home"),
    _namespace("core", "settings", "users", "audit", "login", "logout"),
]
