"""Login, logout and failed-login audit rows. The password is never recorded."""

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from core.audit import audit


@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    audit(request, "auth.login", user=user, object_type="auth")


@receiver(user_logged_out)
def on_logout(sender, request, user, **kwargs):
    if user is not None:
        audit(request, "auth.logout", user=user, object_type="auth")


@receiver(user_login_failed)
def on_login_failed(sender, credentials, request=None, **kwargs):
    attempted = str(credentials.get("username", ""))[:150]
    audit(request, "auth.login_failed", object_type="auth", after={"username": attempted})
