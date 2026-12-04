import io
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from core.models import AuditLog
from core.roles import ADMIN, COMPLIANCE, OPERATOR
from customers.models import Area, City, Customer
from helpdesk.models import Ticket
from helpdesk.services import add_update, report_rows


def make_user(username, role):
    user = User.objects.create_user(username, password="Str0ng-pass-123")
    user.groups.add(Group.objects.get(name=role))
    return user


@pytest.fixture
def op(db):
    return make_user("op1", OPERATOR)


@pytest.fixture
def op_client(client, op):
    client.force_login(op)
    return client


def make_ticket(creator, category="no_internet", status="open", number="TKT-T1", **kw):
    return Ticket.objects.create(number=number, category=category, subject="No signal", created_by=creator,
                                 status=status, **kw)  # fmt: skip


@pytest.mark.django_db
def test_roles(client, op):
    client.force_login(make_user("comp", COMPLIANCE))
    assert client.get(reverse("helpdesk:tickets")).status_code == 403
    client.force_login(op)
    assert client.get(reverse("helpdesk:tickets")).status_code == 200
    client.force_login(make_user("adm", ADMIN))
    assert client.get(reverse("helpdesk:report")).status_code == 200


@pytest.mark.django_db
def test_ticket_numbering_and_customer_lookup(op_client):
    city = City.objects.create(code="FSD", name="Faisalabad")
    customer = Customer.objects.create(
        customer_id="FSD-0001", name="Ahmed", mobile="0300-1234567", cnic="12345-1234567-1", address="x",
        area=Area.objects.create(city=city, name="Main"), city=city,
        latitude=Decimal("31.4"), longitude=Decimal("73.1"),
    )  # fmt: skip
    data = {"category": "no_internet", "priority": "normal", "subject": "Down", "description": ""}
    r = op_client.post(reverse("helpdesk:ticket_new"), {**data, "customer_ref": "FSD-9999"})
    assert "customer_ref" in r.context["form"].errors
    r = op_client.post(reverse("helpdesk:ticket_new"), {**data, "customer_ref": "fsd-0001"}, follow=True)
    assert "TKT-000001" in r.content.decode()
    op_client.post(reverse("helpdesk:ticket_new"), data)
    assert list(Ticket.objects.order_by("number").values_list("number", "customer_id")) == [
        ("TKT-000001", customer.pk), ("TKT-000002", None),
    ]  # fmt: skip
    assert AuditLog.objects.filter(action="ticket.create").count() == 2
    options = op_client.get(reverse("helpdesk:customer_search"), {"customer_ref": "Ahm"}).content.decode()
    assert "FSD-0001" in options


@pytest.mark.django_db
def test_status_flow_and_first_response(op):
    tech = make_user("tech", OPERATOR)
    t = make_ticket(op)
    with transaction.atomic():
        with pytest.raises(ValueError):
            add_update(t, tech, "skip", "resolved")
        add_update(t, op, "creator note")
        assert t.first_response_at is None
        add_update(t, tech, "on it", "in_progress")
        first = t.first_response_at
        assert first is not None
        add_update(t, tech, "fixed", "resolved")
        assert t.resolved_at is not None
        add_update(t, op, "still down", "in_progress")  # reopen
        assert t.resolved_at is None and t.first_response_at == first
        add_update(t, tech, "fixed again", "resolved")
        add_update(t, op, "", "closed")
    t.refresh_from_db()
    assert t.status == "closed" and t.closed_at is not None
    assert t.updates.count() == 6 and t.updates.last().status_change == "Resolved → Closed"
    with pytest.raises(ValueError):
        add_update(t, op, "", "in_progress")


@pytest.mark.django_db
def test_detail_update_assign_and_status(op_client, op):
    tech = make_user("tech", OPERATOR)
    t = make_ticket(op)
    url = reverse("helpdesk:ticket", args=[t.pk])
    r = op_client.post(url, {"note": "", "status": "", "assigned_to": ""})
    assert r.status_code == 200 and r.context["form"].errors
    op_client.post(url, {"note": "checking", "status": "in_progress", "assigned_to": tech.pk})
    t.refresh_from_db()
    assert t.status == "in_progress" and t.assigned_to == tech
    assert t.updates.get().note.startswith("Assigned to tech.")
    row = AuditLog.objects.get(action="ticket.update")
    assert row.before["status"] == "open" and row.after["status"] == "in_progress"
    r = op_client.post(url, {"note": "", "status": "closed", "assigned_to": tech.pk})  # not allowed from In progress
    assert "status" in r.context["form"].errors


@pytest.mark.django_db
def test_autoclose(op):
    now = timezone.now()
    old = make_ticket(op, status="resolved", number="TKT-A", resolved_at=now - timedelta(days=4))
    fresh = make_ticket(op, status="resolved", number="TKT-B", resolved_at=now - timedelta(days=1))
    call_command("helpdesk_autoclose", stdout=io.StringIO())
    old.refresh_from_db()
    fresh.refresh_from_db()
    assert old.status == "closed" and old.closed_at is not None and old.updates.get().author is None
    assert fresh.status == "resolved"
    assert AuditLog.objects.filter(action="ticket.autoclose", object_id=str(old.pk)).count() == 1


@pytest.mark.django_db
def test_report_counts_average_and_excel(op_client, op):
    now = timezone.now()
    ago = now - timedelta(hours=10)
    make_ticket(op, number="T1", created_at=ago, status="resolved", resolved_at=now - timedelta(hours=8))
    make_ticket(op, number="T2", created_at=ago, status="closed", resolved_at=now - timedelta(hours=6), closed_at=now)
    make_ticket(op, number="T3", status="in_progress")
    make_ticket(op, number="T4", category="billing")
    make_ticket(op, number="T5", created_at=now - timedelta(days=90))  # outside the default 30-day range
    rows = {r["label"]: r for r in report_rows(Ticket.objects.filter(created_at__gte=now - timedelta(days=30)))}
    net = rows["No internet"]
    assert (net["open"], net["resolved"], net["avg_hours"]) == (1, 2, 3.0)
    assert rows["Billing"]["open"] == 1 and rows["Billing"]["avg_hours"] is None

    r = op_client.get(reverse("helpdesk:report"))
    page_rows = {x["label"]: x for x in r.context["rows"]}
    assert page_rows["No internet"]["total"] == 3
    r = op_client.get(reverse("helpdesk:report"), {"export": "xlsx"})
    ws = load_workbook(io.BytesIO(r.content)).active
    assert ws["A3"].value == "No internet" and ws["E3"].value == 3.0
    assert AuditLog.objects.filter(action="ticket.report_export").exists()


@pytest.mark.django_db
def test_deactivated_assignee_kept_on_note_only_save(op_client, op):
    tech = make_user("gone", OPERATOR)
    t = make_ticket(op, assigned_to=tech)
    tech.is_active = False
    tech.save()
    url = reverse("helpdesk:ticket", args=[t.pk])
    assert f'value="{tech.pk}" selected' in op_client.get(url).content.decode()
    op_client.post(url, {"note": "called customer", "status": "", "assigned_to": tech.pk})
    t.refresh_from_db()
    assert t.assigned_to == tech and t.updates.get().note == "called customer"


@pytest.mark.django_db
def test_report_shows_zero_average_and_empty_state(op_client, op):
    html = op_client.get(reverse("helpdesk:report")).content.decode()
    assert "No tickets in this period." in html
    now = timezone.now()
    make_ticket(op, created_at=now - timedelta(minutes=1), status="resolved", resolved_at=now)
    html = op_client.get(reverse("helpdesk:report")).content.decode()
    assert "No tickets in this period." not in html and ">0.0<" in html
