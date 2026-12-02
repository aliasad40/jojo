from datetime import timedelta

from django import forms
from django.db.models import Q
from django.utils import timezone

from customers.models import City, Customer, District
from customers.validators import CNIC_RE, validate_cnic
from radius.models import Nas

from .annexa import IDENTITY_KINDS, MAX_WINDOW, PKT, Filters
from .exports import FORMATS
from .models import PortAppMap

DT = {"widget": forms.DateTimeInput(attrs={"type": "datetime-local"}), "input_formats": ["%Y-%m-%dT%H:%M"]}
DATE = {"widget": forms.DateInput(attrs={"type": "date"})}


class BootstrapMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                css = "form-check-input"
            else:
                css = "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            field.widget.attrs.setdefault("class", css)


WINDOWS = [("15m", "Last 15 minutes"), ("1h", "Last hour"), ("6h", "Last 6 hours"), ("today", "Today"),
           ("custom", "Custom (max 24 h)")]
PRESETS = {"15m": timedelta(minutes=15), "1h": timedelta(hours=1), "6h": timedelta(hours=6)}


def _port_field(label):
    return forms.IntegerField(required=False, min_value=1, max_value=65535, label=label)


class ConnectionSearchForm(BootstrapMixin, forms.Form):
    """Annex-A filters; every field is optional and they combine with AND."""

    window = forms.ChoiceField(choices=WINDOWS, required=False, initial="1h", label="Time")
    start = forms.DateTimeField(label="From (PKT)", required=False, help_text="Custom only", **DT)
    end = forms.DateTimeField(label="To (PKT)", required=False, help_text="Custom only", **DT)
    router = forms.ModelChoiceField(queryset=Nas.objects.all(), required=False, empty_label="All routers")
    protocol = forms.ChoiceField(choices=[("", "Any"), ("TCP", "TCP"), ("UDP", "UDP")], required=False)
    app = forms.ChoiceField(required=False, label="App")
    private_ip = forms.GenericIPAddressField(required=False, label="Private IP")
    private_port = _port_field("Private port")
    public_ip = forms.GenericIPAddressField(required=False, label="Public IP")
    public_port = _port_field("Public port")
    dest_ip = forms.GenericIPAddressField(required=False, label="Destination IP")
    dest_port = _port_field("Destination port")
    username = forms.RegexField(regex=r"\A[A-Za-z0-9._@-]{1,64}\Z", required=False, max_length=64)
    customer_id = forms.RegexField(regex=r"\A[A-Za-z]{2,5}-\d{1,6}\Z", required=False, max_length=12,
                                   label="Customer ID")
    cnic = forms.RegexField(regex=r"\A\d{5}-?\d{7}-?\d\Z", required=False, max_length=15, label="CNIC")
    unattributed = forms.BooleanField(required=False, label="Only unattributed (Not found)")
    sort = forms.ChoiceField(choices=[("desc", "Newest first"), ("asc", "Oldest first")], required=False,
                             initial="desc")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        labels = PortAppMap.objects.order_by("label").values_list("label", flat=True).distinct()
        self.fields["app"].choices = [("", "Any"), *((label, label) for label in labels)]

    def clean_customer_id(self):
        return self.cleaned_data["customer_id"].upper()

    def clean(self):
        data = super().clean()
        window = data.get("window") or ("custom" if data.get("start") or data.get("end") else "1h")
        now = timezone.now()
        start, end = data.get("start"), data.get("end")
        if window == "custom":
            if not (start and end):
                self.add_error("end", "Custom needs both From and To.")
            elif not (start < end and end - start <= MAX_WINDOW):
                self.add_error("end", "The window must end after it starts and be at most 24 hours.")
        elif window == "today":
            start, end = timezone.localtime(now, PKT).replace(hour=0, minute=0, second=0, microsecond=0), now
        else:
            start, end = now - PRESETS[window], now
        data.update(window=window, start=start, end=end, sort=data.get("sort") or "desc")
        apps = PortAppMap.objects.filter(label=data["app"]).values_list("protocol", "port") if data.get("app") else ()
        try:
            data["filters"] = Filters(
                proto=data.get("protocol") or "", private_ip=data.get("private_ip") or "",
                private_port=data.get("private_port"), public_ip=data.get("public_ip") or "",
                public_port=data.get("public_port"), dest_ip=data.get("dest_ip") or "",
                dest_port=data.get("dest_port"), apps=frozenset(apps), unattributed=bool(data.get("unattributed")),
            )
        except ValueError:
            self.add_error(None, "One of the filter values is not valid.")
        return data

    def identity(self):
        return {k: self.cleaned_data[k] for k in IDENTITY_KINDS if self.cleaned_data.get(k)}

    def inputs(self):
        """Audit copy of what was searched (non-empty fields only)."""
        d = self.cleaned_data
        out = {k: str(d[k]) for k in self.fields if k not in ("start", "end") and d.get(k) not in (None, "", False)}
        out.update(start=d["start"].isoformat(), end=d["end"].isoformat())
        return out


DRAFT = "draft"


def registered_customers():
    """Annex-B lists registered customers only: drafts (not yet submitted) are not reported."""
    return Customer.objects.exclude(status=DRAFT)


class AnnexBForm(BootstrapMixin, forms.Form):
    q = forms.CharField(required=False, max_length=120, label="Name, CNIC or Customer ID")
    customer = forms.IntegerField(required=False, widget=forms.HiddenInput)  # from an Annex-A subscriber link
    city = forms.ModelChoiceField(queryset=City.objects.all(), required=False)
    district = forms.ModelChoiceField(queryset=District.objects.all(), required=False)
    status = forms.ChoiceField(choices=[("", "Any")] + [s for s in Customer.STATUS if s[0] != DRAFT], required=False)
    created_from = forms.DateField(required=False, **DATE)
    created_to = forms.DateField(required=False, **DATE)

    def queryset(self):
        data = self.cleaned_data
        qs = registered_customers().select_related("area", "city", "district")
        if q := (data.get("q") or "").strip():
            match = Q(name__icontains=q) | Q(customer_id__iexact=q)
            if CNIC_RE.fullmatch(q):
                match |= Q(cnic=validate_cnic(q))
            qs = qs.filter(match)
        if data.get("customer"):
            qs = qs.filter(pk=data["customer"])
        if data.get("city"):
            qs = qs.filter(city=data["city"])
        if data.get("district"):
            qs = qs.filter(district=data["district"])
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
    username = forms.RegexField(
        regex=r"^[A-Za-z0-9._@-]{1,64}$", max_length=64, label="User",
        # Browser-native searchable list (template's <datalist>): matches username, name or customer ID.
        widget=forms.TextInput(attrs={"list": "session-users", "autocomplete": "off",
                                      "placeholder": "Type a name, customer ID or username"}))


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
