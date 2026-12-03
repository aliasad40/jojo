import time

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.views import redirect_to_login
from django.utils import timezone

POLL_HEADER = "HTTP_X_ICPANEL_POLL"  # auto-refresh requests send "X-Icpanel-Poll: 1"


class TimezoneMiddleware:
    """Show every time in the panel's configured timezone (Settings > Date & time)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from core.models import SiteSettings

        tz = SiteSettings.objects.values_list("timezone", flat=True).first()
        if tz:
            try:
                timezone.activate(tz)
            except Exception:  # noqa: BLE001 - an invalid saved zone must never break the request
                timezone.deactivate()
        return self.get_response(request)


class IdleTimeoutMiddleware:
    """Log out after IDLE_TIMEOUT_SECONDS without a real user action. Polling does not count as activity."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            now = int(time.time())
            last = request.session.get("last_activity", now)
            if now - last > settings.IDLE_TIMEOUT_SECONDS:
                logout(request)
                return redirect_to_login(request.get_full_path())
            if not request.META.get(POLL_HEADER):
                request.session["last_activity"] = now
        return self.get_response(request)
