from datetime import date, timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from openpyxl import Workbook

from core.audit import audit, snapshot
from core.counters import next_number
from core.roles import OPERATOR, role_required
from customers.models import Customer
from helpdesk.forms import TicketForm, TicketUpdateForm, staff_users
from helpdesk.models import Ticket
from helpdesk.services import add_update, report_rows


def _ticket_snapshot(ticket):
    return {**snapshot(ticket), "number": ticket.number, "status": ticket.status}


@role_required(OPERATOR)
def tickets(request):
    g = request.GET
    rows = Ticket.objects.select_related("customer", "assigned_to")
    if g.get("status"):
        rows = rows.filter(status=g["status"])
    if g.get("category"):
        rows = rows.filter(category=g["category"])
    assigned = g.get("assigned", "")
    if assigned == "me":
        rows = rows.filter(assigned_to=request.user)
    elif assigned == "none":
        rows = rows.filter(assigned_to__isnull=True)
    elif assigned.isdigit():
        rows = rows.filter(assigned_to_id=int(assigned))
    if q := g.get("q", "").strip():
        rows = rows.filter(
            Q(number__icontains=q) | Q(subject__icontains=q) | Q(customer__customer_id__icontains=q)
            | Q(customer__name__icontains=q)
        )  # fmt: skip
    page = Paginator(rows, 50).get_page(g.get("page"))
    query = g.copy()
    query.pop("page", None)
    ctx = {
        "page": page, "f": g, "query": query.urlencode(), "statuses": Ticket.STATUS,
        "categories": Ticket.CATEGORIES, "staff": staff_users(),
    }  # fmt: skip
    return render(request, "helpdesk/tickets.html", ctx)


@role_required(OPERATOR)
def ticket_new(request):
    form = TicketForm(request.POST or None, initial={"customer_ref": request.GET.get("customer", "")})
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            ticket = form.save(commit=False)
            ticket.customer = form.cleaned_data["customer_ref"]
            ticket.created_by = request.user
            ticket.number = f"TKT-{next_number('ticket'):06d}"
            ticket.save()
            audit(request, "ticket.create", ticket, after=_ticket_snapshot(ticket))
        messages.success(request, f"Ticket {ticket.number} created. Give this number to the customer.")
        return redirect("helpdesk:ticket", pk=ticket.pk)
    return render(request, "helpdesk/ticket_form.html", {"form": form, "title": "New ticket"})


@role_required(OPERATOR)
def ticket_detail(request, pk):
    ticket = get_object_or_404(Ticket.objects.select_related("customer", "assigned_to", "created_by"), pk=pk)
    form = None
    if ticket.status != "closed":
        form = TicketUpdateForm(request.POST or None, ticket=ticket)
        if request.method == "POST" and form.is_valid():
            try:
                with transaction.atomic():
                    locked = Ticket.objects.select_for_update().get(pk=pk)
                    before = _ticket_snapshot(locked)
                    note = form.cleaned_data["note"].strip()
                    assignee = form.cleaned_data["assigned_to"]
                    if assignee != locked.assigned_to:
                        locked.assigned_to = assignee
                        who = assignee.get_username() if assignee else "nobody"
                        note = f"Assigned to {who}." + (f"\n{note}" if note else "")
                    add_update(locked, request.user, note, form.cleaned_data["status"] or None)
                    audit(request, "ticket.update", locked, before, _ticket_snapshot(locked))
            except ValueError as exc:
                form.add_error("status", str(exc))
            else:
                messages.success(request, f"Ticket {locked.number} updated.")
                return redirect("helpdesk:ticket", pk=pk)
    timeline = ticket.updates.select_related("author")
    return render(request, "helpdesk/ticket_detail.html", {"ticket": ticket, "form": form, "timeline": timeline})


@role_required(OPERATOR)
def customer_search(request):
    q = (request.GET.get("customer_ref") or request.GET.get("q") or "").strip()
    rows = []
    if len(q) >= 2:
        rows = Customer.registered.filter(
            Q(customer_id__icontains=q) | Q(name__icontains=q) | Q(mobile__icontains=q)
        ).only("customer_id", "name", "mobile")[:10]
    return render(request, "helpdesk/_customer_options.html", {"rows": rows})


def _date(value, default):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return default


@role_required(OPERATOR)
def report(request):
    today = timezone.localdate()
    date_from = _date(request.GET.get("from"), today - timedelta(days=30))
    date_to = _date(request.GET.get("to"), today)
    tickets_in_range = Ticket.objects.filter(created_at__date__gte=date_from, created_at__date__lte=date_to)
    rows = report_rows(tickets_in_range)
    if request.GET.get("export") == "xlsx":
        period = {"from": str(date_from), "to": str(date_to)}
        audit(request, "ticket.report_export", object_type="helpdesk.report", after=period)
        wb = Workbook()
        ws = wb.active
        ws.title = "Tickets by category"
        ws.append([f"Tickets created {date_from} to {date_to}"])
        ws.append(["Category", "Total", "Open", "Resolved", "Avg resolution (hours)"])
        for r in rows:
            ws.append([r["label"], r["total"], r["open"], r["resolved"], r["avg_hours"]])
        response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="tickets-{date_from}-{date_to}.xlsx"'
        wb.save(response)
        return response
    ctx = {"rows": rows, "date_from": date_from, "date_to": date_to, "total": sum(r["total"] for r in rows)}
    return render(request, "helpdesk/report.html", ctx)
