from core.models import SiteSettings
from core.roles import ADMIN, COMPLIANCE, OPERATOR, user_roles


def panel(request):
    roles = user_roles(request.user) if hasattr(request, "user") else set()
    is_admin = ADMIN in roles
    site = SiteSettings.load()
    return {
        "site": site,
        "site_settings": site,  # LoginView puts its own `site` (the Sites framework) into the context
        "is_admin": is_admin,
        "is_operator": is_admin or OPERATOR in roles,
        "is_compliance": is_admin or COMPLIANCE in roles,
    }
