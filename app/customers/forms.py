from django import forms
from django.core.exceptions import ValidationError

from customers.models import ANNEX_B_COLUMNS, NTN_NOT_APPLICABLE, Area, Customer, Package, Service
from customers.validators import (
    normalize_mac,
    parse_maps_link,
    validate_cnic,
    validate_latitude,
    validate_longitude,
    validate_mobile,
    validate_ntn,
)


def bootstrap(form):
    """Bootstrap 5 classes on every widget (call at the end of __init__)."""
    for field in form.fields.values():
        widget = field.widget
        css = "form-control"
        if isinstance(widget, forms.CheckboxInput):
            css = "form-check-input"
        elif isinstance(widget, forms.Select):
            css = "form-select"
        widget.attrs.setdefault("class", css)


class CustomerForm(forms.ModelForm):
    maps_link = forms.CharField(
        label="Google Maps link", required=False, help_text="Paste a full Google Maps link to fill latitude/longitude."
    )
    confirm_second_connection = forms.BooleanField(label="Same person, second connection", required=False)

    class Meta:
        model = Customer
        fields = [key for key, _label in ANNEX_B_COLUMNS if key != "customer_id"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["latitude"].required = False
        self.fields["longitude"].required = False
        self.fields["ntn"].required = False
        self.fields["area"].queryset = Area.objects.select_related("city")
        bootstrap(self)

    def clean_cnic(self):
        return validate_cnic(self.cleaned_data["cnic"])

    def clean_mobile(self):
        return validate_mobile(self.cleaned_data["mobile"])

    def clean(self):
        data = super().clean()
        if data.get("maps_link"):
            coords = parse_maps_link(data["maps_link"])
            if coords is None:
                self.add_error("maps_link", "No coordinates found. Paste the full link (not a maps.app.goo.gl link).")
            else:
                data["latitude"], data["longitude"] = coords
        for field, check in (("latitude", validate_latitude), ("longitude", validate_longitude)):
            if field in self.errors:
                continue
            if data.get(field) is None:
                self.add_error(field, "Required (or paste a Google Maps link).")
            else:
                try:
                    check(data[field])
                except ValidationError as exc:
                    self.add_error(field, exc)
        if data.get("type") == Customer.TYPE_RESIDENTIAL:
            data["ntn"] = NTN_NOT_APPLICABLE
        elif data.get("type") == Customer.TYPE_CORPORATE:
            try:
                validate_ntn(data.get("ntn"))
            except ValidationError as exc:
                self.add_error("ntn", exc)
        if data.get("area") and data.get("city") and data["area"].city_id != data["city"].pk:
            self.add_error("area", "Area is not in the selected city.")
        return data


class ServiceForm(forms.ModelForm):
    """Service block. On edit the package changes only through the Change package action."""

    class Meta:
        model = Service
        fields = ["package", "pppoe_password", "mac_binding", "static_ip", "nas"]
        labels = {"pppoe_password": "PPPoE password", "mac_binding": "MAC binding", "nas": "Router"}

    def __init__(self, *args, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["package"].queryset = Package.objects.filter(is_active=True)
        if editing:
            del self.fields["package"]
            # Password is shown to Admin only (profile); here blank keeps the current one.
            self.fields["pppoe_password"] = forms.CharField(
                label="New PPPoE password", required=False, widget=forms.PasswordInput,
                help_text="Leave blank to keep the current password.",
            )
        bootstrap(self)

    def clean_pppoe_password(self):
        value = self.cleaned_data.get("pppoe_password") or ""
        if not value and self.instance.pk:
            return self.instance.pppoe_password
        if len(value) < 6 or any(c in value for c in "\"\\ "):
            raise ValidationError("At least 6 characters, no spaces, quotes or backslashes.")
        return value

    def clean_mac_binding(self):
        return normalize_mac(self.cleaned_data.get("mac_binding"))


class PackageForm(forms.ModelForm):
    class Meta:
        model = Package
        fields = ["name", "download_mbps", "upload_mbps", "price", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        bootstrap(self)

    def clean(self):
        data = super().clean()
        for field in ("download_mbps", "upload_mbps"):
            if data.get(field) == 0:
                self.add_error(field, "Must be at least 1 Mbps.")
        return data
