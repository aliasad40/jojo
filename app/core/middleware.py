import time

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponse
from django.shortcuts import resolve_url
from django.utils import timezone

POLL_HEADER = "HTTP_X_ICPANEL_POLL"  # auto-refresh requests send "X-Icpanel-Poll: 1"


def activate_site_timezone(tz):
    """Activate the saved panel timezone for this thread (web request or NMS poll cycle)."""
    if tz:
        try:
            timezone.activate(tz)
        except Exception:  # noqa: BLE001 - an invalid saved zone must never break the caller
            timezone.deactivate()


class TimezoneMiddleware:
    """Show every time in the panel's configured timezone (Settings > Date & time)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from core.models import SiteSettings

        activate_site_timezone(SiteSettings.objects.values_list("timezone", flat=True).first())
        return self.get_response(request)


class IdleTimeoutMiddleware:
    """Log out after IDLE_TIMEOUT_SECONDS without a real user action. Polling does not count as activity."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return _htmx_login_redirect(request, self._handle(request))

    def _handle(self, request):
        if request.user.is_authenticated:
            now = int(time.time())
            last = request.session.get("last_activity", now)
            if now - last > settings.IDLE_TIMEOUT_SECONDS:
                logout(request)
                return redirect_to_login(request.get_full_path())
            if not request.META.get(POLL_HEADER):
                request.session["last_activity"] = now
        return self.get_response(request)


def _htmx_login_redirect(request, response):
    """htmx follows a 302 itself and would swap the login page into the auto-refresh box (blank screen).
    HX-Redirect makes htmx load the login page as a full page instead."""
    if (request.headers.get("HX-Request") and response.status_code == 302
            and response.get("Location", "").split("?")[0] == resolve_url(settings.LOGIN_URL)):
        redirect = HttpResponse()
        redirect["HX-Redirect"] = response["Location"]
        return redirect
    return response
