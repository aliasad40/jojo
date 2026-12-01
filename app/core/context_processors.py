from core.models import SiteSettings
from core.roles import ADMIN, COMPLIANCE, OPERATOR, user_roles


def panel(request):
    roles = user_roles(request.user) if hasattr(request, "user") else set()
    is_admin = ADMIN in roles
    return {
        "site": SiteSettings.load(),
        "is_admin": is_admin,
        "is_operator": is_admin or OPERATOR in roles,
        "is_compliance": is_admin or COMPLIANCE in roles,
    }
