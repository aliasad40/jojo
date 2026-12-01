"""Integration smoke test: every screen renders with the real base.html for the role that may open it."""

import pytest
from django.contrib.auth.models import Group, User
from django.urls import reverse

from core.roles import ADMIN, COMPLIANCE, OPERATOR

GET_PAGES = {
    ADMIN: [
        "nms:dashboard", "nms:status", "customers:list", "customers:create", "customers:packages",
        "customers:package_create", "radius:online", "radius:routers", "radius:router_create",
        "billing:invoices", "billing:invoice_create", "billing:payments", "billing:cash_summary",
        "helpdesk:tickets", "helpdesk:ticket_new", "helpdesk:report", "compliance:home",
        "compliance:connection_logs", "compliance:annex_b", "compliance:sessions", "compliance:router_logs",
        "compliance:archive", "core:settings", "core:users", "core:user_new", "core:audit",
    ],
    OPERATOR: [
        "nms:dashboard", "customers:list", "radius:online", "billing:invoices", "helpdesk:tickets", "nms:status",
    ],
    COMPLIANCE: ["nms:dashboard", "customers:list", "compliance:home", "compliance:connection_logs"],
}
FORBIDDEN = {
    OPERATOR: ["core:settings", "core:users", "core:audit", "compliance:home", "customers:packages"],
    COMPLIANCE: ["core:settings", "billing:invoices", "radius:online", "helpdesk:tickets", "customers:create"],
}


def login_as(client, role):
    user = User.objects.create_user(f"u-{role.lower()}", password="Long-enough-pass1")
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    client.force_login(user)


@pytest.mark.django_db
@pytest.mark.parametrize("role", [ADMIN, OPERATOR, COMPLIANCE])
def test_pages_render_for_role(client, role):
    login_as(client, role)
    for name in GET_PAGES[role]:
        response = client.get(reverse(name))
        assert response.status_code == 200, f"{role} {name} -> {response.status_code}"
        assert b"</html>" in response.content
    for name in FORBIDDEN.get(role, []):
        assert client.get(reverse(name)).status_code == 403, f"{role} should not open {name}"


@pytest.mark.django_db
def test_anonymous_is_sent_to_login(client):
    response = client.get(reverse("customers:list"))
    assert response.status_code == 302 and reverse("core:login") in response["Location"]
    assert client.get(reverse("core:login")).status_code == 200
