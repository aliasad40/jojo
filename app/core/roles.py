"""Three roles (design v2, Users and roles). Admin can do everything."""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

ADMIN = "Admin"
OPERATOR = "Operator"
COMPLIANCE = "Compliance"
ALL_ROLES = (ADMIN, OPERATOR, COMPLIANCE)


def user_roles(user):
    if not user.is_authenticated:
        return set()
    if user.is_superuser:
        return {ADMIN}
    return set(user.groups.values_list("name", flat=True)) & set(ALL_ROLES)


def has_role(user, *roles):
    held = user_roles(user)
    return ADMIN in held or bool(held & set(roles))


def role_required(*roles):
    """View decorator: login, then one of `roles` (Admin always passes)."""

    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(request, *args, **kwargs):
            if not has_role(request.user, *roles):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapped

    return decorator
