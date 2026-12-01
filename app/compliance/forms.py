import ipaddress
import re

from django import forms
from django.utils import timezone

from customers.models import City, Customer
from radius.models import Nas

from .annexa import MAX_WINDOW
from .exports import FORMATS

DT = {"widget": forms.DateTimeInput(attrs={"type": "datetime-local"}), "input_formats": ["%Y-%m-%dT%H:%M"]}
DATE = {"widget": forms.DateInput(attrs={"type": "date"})}


class BootstrapMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            css = "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            field.widget.attrs.setdefault("class", css)


class ConnectionSearchForm(BootstrapMixin, forms.Form):
    KINDS = [
        ("public_ip", "Public IP"),
        ("private_ip", "Private IP"),
        ("username", "Username"),
        ("customer_id", "Customer ID"),
        ("cnic", "CNIC"),
        ("dest_ip", "Destination IP"),
    ]
    kind = forms.ChoiceField(choices=KINDS, label="Search by")
    value = forms.CharField(max_length=64)
    port = forms.IntegerField(required=False, min_value=0, max_value=65535, help_text="Public IP only (optional)")
    start = forms.DateTimeField(label="From (PKT)", **DT)
    end = forms.DateTimeField(label="To (PKT)", **DT)

    PATTERNS = {
        "username": r"[A-Za-z0-9._@-]{1,64}",
        "customer_id": r"[A-Za-z]{2,5}-\d{1,6}",
        "cnic": r"\d{5}-?\d{7}-?\d",
    }

    def clean(self):
        data = super().clean()
        kind, value = data.get("kind"), (data.get("value") or "").strip()
        if kind and value:
            if kind.endswith("_ip"):
                try:
                    value = str(ipaddress.ip_address(value))
                except ValueError:
                    self.add_error("value", "Enter a valid IP address.")
            elif not re.fullmatch(self.PATTERNS[kind], value):
                self.add_error("value", f"Enter a valid {dict(self.KINDS)[kind]}.")
            data["value"] = value.upper() if kind == "customer_id" else value
        if data.get("port") is not None and kind != "public_ip":
            self.add_error("port", "Port is only used with a public IP.")
        start, end = data.get("start"), data.get("end")
        if start and end and not (start < end and end - start <= MAX_WINDOW):
            self.add_error("end", "The window must end after it starts and be at most 24 hours.")
        return data


class AnnexBForm(BootstrapMixin, forms.Form):
    city = forms.ModelChoiceField(queryset=City.objects.all(), required=False)
    status = forms.ChoiceField(choices=[("", "Any")] + Customer.STATUS, required=False)
    created_from = forms.DateField(required=False, **DATE)
    created_to = forms.DateField(required=False, **DATE)

    def queryset(self):
        data = self.cleaned_data
        qs = Customer.objects.select_related("area", "city")
        if data.get("city"):
            qs = qs.filter(city=data["city"])
        if data.get("status"):
            qs = qs.filter(status=data["status"])
        if data.get("created_from"):
            qs = qs.filter(created_at__date__gte=data["created_from"])
        if data.get("created_to"):
            qs = qs.filter(created_at__date__lte=data["created_to"])
        return qs

    def inputs(self):
        return {k: str(v) if v else "" for k, v in self.cleaned_data.items()}


class SessionHistoryForm(BootstrapMixin, forms.Form):
    username = forms.RegexField(regex=r"^[A-Za-z0-9._@-]{1,64}$", max_length=64)


class RouterLogForm(BootstrapMixin, forms.Form):
    router = forms.ModelChoiceField(queryset=Nas.objects.all())
    date = forms.DateField(**DATE)
    q = forms.CharField(required=False, max_length=100, label="Contains")


class ArchiveForm(BootstrapMixin, forms.Form):
    date_from = forms.DateField(**DATE)
    date_to = forms.DateField(**DATE)

    def clean(self):
        data = super().clean()
        a, b = data.get("date_from"), data.get("date_to")
        if a and b and not a <= b <= timezone.localdate():
            self.add_error("date_to", "Pick a range that ends on or after its start and not in the future.")
        return data


def export_format(value):
    return value if value in FORMATS else None
