from django.utils import timezone

from helpdesk.models import Ticket, TicketUpdate

# Open -> In progress -> Resolved -> Closed; a resolved ticket can be reopened to In progress.
TRANSITIONS = {
    "open": ("in_progress",),
    "in_progress": ("resolved",),
    "resolved": ("closed", "in_progress"),
    "closed": (),
}
STATUS_LABELS = dict(Ticket.STATUS)
AUTOCLOSE_DAYS = 3


def add_update(ticket, author, note="", new_status=None, now=None):
    """Add a timeline entry, apply a status change and stamp first response / resolved / closed times.

    Call inside transaction.atomic(). Raises ValueError for a transition the flow does not allow.
    `author=None` means the system (auto-close).
    """
    now = now or timezone.now()
    change = ""
    if new_status and new_status != ticket.status:
        if new_status not in TRANSITIONS[ticket.status]:
            raise ValueError(f"Cannot move a ticket from {ticket.get_status_display()} to {new_status}.")
        change = f"{STATUS_LABELS[ticket.status]} → {STATUS_LABELS[new_status]}"
        if new_status == "resolved":
            ticket.resolved_at = now
        elif new_status == "closed":
            ticket.closed_at = now
        elif ticket.status == "resolved":  # reopened
            ticket.resolved_at = None
        ticket.status = new_status
    if author is not None and ticket.first_response_at is None and author.pk != ticket.created_by_id:
        ticket.first_response_at = now
    ticket.save()
    return TicketUpdate.objects.create(ticket=ticket, author=author, note=note, status_change=change, created_at=now)


def report_rows(tickets):
    """Per category: open, resolved and average resolution hours, for the given tickets."""
    stats = {
        key: {"label": label, "total": 0, "open": 0, "resolved": 0, "seconds": 0.0} for key, label in Ticket.CATEGORIES
    }
    # shortcut: aggregates in Python over one values_list query; fine for an ISP's ticket volume, move to SQL if slow.
    for category, status, created, resolved in tickets.values_list("category", "status", "created_at", "resolved_at"):
        row = stats[category]
        row["total"] += 1
        if status in ("open", "in_progress"):
            row["open"] += 1
        if resolved:
            row["resolved"] += 1
            row["seconds"] += (resolved - created).total_seconds()
    for row in stats.values():
        row["avg_hours"] = round(row["seconds"] / row["resolved"] / 3600, 1) if row["resolved"] else None
    return list(stats.values())
