from core.models import THEMES, SiteSettings
from core.roles import ADMIN, COMPLIANCE, OPERATOR, user_roles
from core.updater import read_status


def panel(request):
    roles = user_roles(request.user) if hasattr(request, "user") else set()
    is_admin = ADMIN in roles
    site = SiteSettings.load()
    user = getattr(request, "user", None)
    staff = getattr(user, "staff", None) if user is not None and user.is_authenticated else None
    return {
        "theme": (staff.theme if staff and staff.theme else site.default_theme) or "ocean",
        "themes": THEMES,
        "site": site,
        "site_settings": site,  # LoginView puts its own `site` (the Sites framework) into the context
        "is_admin": is_admin,
        "is_operator": is_admin or OPERATOR in roles,
        "is_compliance": is_admin or COMPLIANCE in roles,
        "update_status": read_status() if is_admin else {},
    }
