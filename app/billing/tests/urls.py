"""Test URLconf: real billing URLs plus stubs for the names base.html links to (other apps are built separately)."""

from django.http import HttpResponse
from django.urls import include, path


def _stub(request):
    return HttpResponse()


def _ns(app, *names):
    return path(f"{app}/", include(([path(f"{n}/", _stub, name=n) for n in names], app)))


urlpatterns = [
    path("billing/", include("billing.urls")),
    _ns("nms", "dashboard", "status"),
    _ns("customers", "list", "packages"),
    _ns("radius", "online", "routers"),
    _ns("helpdesk", "tickets"),
    _ns("compliance", "home"),
    _ns("core", "settings", "users", "audit", "login", "logout"),
]
