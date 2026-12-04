from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.urls import reverse_lazy

from core.forms import BootstrapMixin
from core.roles import ADMIN, OPERATOR
from customers.models import Customer
from helpdesk.models import Ticket
from helpdesk.services import STATUS_LABELS, TRANSITIONS


def staff_users(include=None):
    """Active users who can work tickets (Admin or Operator), plus user pk `include` (the current assignee, even if
    deactivated or role-less, so saving the ticket form does not silently unassign it)."""
    staff = Q(is_active=True) & (Q(is_superuser=True) | Q(groups__name__in=[ADMIN, OPERATOR]))
    if include:
        staff |= Q(pk=include)
    return (
        get_user_model()
        .objects.filter(staff)
        .distinct()
        .select_related("staff")
        .order_by("username")
    )


class StaffChoiceField(forms.ModelChoiceField):
    """Staff picker that marks who is on shift right now (StaffProfile shift timing)."""

    def label_from_instance(self, user):
        name = user.get_full_name() or user.get_username()
        staff = getattr(user, "staff", None)
        return f"{name} (on shift)" if staff is not None and staff.on_shift() else name


class TicketForm(BootstrapMixin, forms.ModelForm):
    customer_ref = forms.CharField(
        label="Customer ID",
        required=False,
        help_text="Optional. Type a Customer ID, name or mobile to search.",
        widget=forms.TextInput(
            attrs={
                "list": "customer-options",
                "autocomplete": "off",
                "hx-get": reverse_lazy("helpdesk:customer_search"),
                "hx-trigger": "keyup changed delay:300ms",
                "hx-target": "#customer-options",
            }
        ),
    )

    class Meta:
        model = Ticket
        fields = ["category", "priority", "subject", "description", "assigned_to"]
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned_to"] = StaffChoiceField(
            queryset=staff_users(), required=False, label="Assigned to",
            widget=forms.Select(attrs={"class": "form-select"}))
        self.order_fields(["customer_ref"])

    def clean_customer_ref(self):
        ref = self.cleaned_data["customer_ref"].strip()
        if not ref:
            return None
        customer = Customer.objects.filter(customer_id__iexact=ref).first()
        if customer is None:
            raise ValidationError("No customer with this Customer ID.")
        return customer


class TicketUpdateForm(BootstrapMixin, forms.Form):
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))
    status = forms.ChoiceField(required=False, label="Change status")
    assigned_to = StaffChoiceField(queryset=None, required=False, label="Assigned to")

    def __init__(self, *args, ticket, **kwargs):
        super().__init__(*args, **kwargs)
        self.ticket = ticket
        next_statuses = [(s, STATUS_LABELS[s]) for s in TRANSITIONS[ticket.status]]
        self.fields["status"].choices = [("", "No change"), *next_statuses]
        self.fields["assigned_to"].queryset = staff_users(include=ticket.assigned_to_id)
        self.fields["assigned_to"].initial = ticket.assigned_to_id

    def clean(self):
        data = super().clean()
        reassigned = data.get("assigned_to") != self.ticket.assigned_to
        if not (data.get("note", "").strip() or data.get("status") or reassigned):
            raise ValidationError("Nothing to update: add a note, change the status or the assignment.")
        return data
