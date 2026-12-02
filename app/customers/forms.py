
from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse_lazy

from core.models import SiteSettings
from customers.models import ANNEX_B_COLUMNS, NTN_NOT_APPLICABLE, Area, Customer, District, Package, Service
from customers.validators import (
    normalize_mac,
    parse_coordinates,
    validate_cnic,
    validate_kyc_file,
    validate_mobile,
    validate_ntn,
)

KYC_ACCEPT = ".jpg,.jpeg,.png,.pdf,image/jpeg,image/png,application/pdf"


def bootstrap(form):
    """Bootstrap 5 classes on every widget (call at the end of __init__)."""
    for field in form.fields.values():
        widget = field.widget
        css = "form-control"
        if isinstance(widget, (forms.CheckboxInput, forms.RadioSelect)):
            css = "form-check-input"
        elif isinstance(widget, forms.Select):
            css = "form-select"
        widget.attrs.setdefault("class", css)


class BasicForm(forms.ModelForm):
    """Wizard step 1: who the customer is."""

    # Declared (not model-derived): input may carry dashes or +92, longer than the stored value.
    mobile = forms.CharField(label="Mobile", max_length=20, help_text="11 digits, e.g. 03001234567.",
                             widget=forms.TextInput(attrs={"inputmode": "tel", "autocomplete": "off"}))
    cnic = forms.CharField(label="CNIC", max_length=15, help_text="13 digits; dashes are added as you type.",
                           widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}))
    confirm_second_connection = forms.BooleanField(label="Same person, second connection", required=False)

    class Meta:
        model = Customer
        fields = ["name", "mobile", "alt_contact", "email", "cnic", "type", "ntn"]
        help_texts = {"ntn": "Required for Corporate, e.g. 1234567-8."}
        widgets = {"type": forms.RadioSelect(attrs={"class": "form-check-input"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ntn"].required = False
        bootstrap(self)

    def clean_cnic(self):
        return validate_cnic(self.cleaned_data["cnic"])

    def clean_mobile(self):
        return validate_mobile(self.cleaned_data["mobile"])

    def clean(self):
        data = super().clean()
        if data.get("type") == Customer.TYPE_RESIDENTIAL:
            data["ntn"] = NTN_NOT_APPLICABLE
        elif data.get("type") == Customer.TYPE_CORPORATE:
            try:
                validate_ntn(data.get("ntn"))
            except ValidationError as exc:
                self.add_error("ntn", exc)
        return data


COORDS_EXAMPLE = "31.559527677577364, 74.40083746190392"


class AddressForm(forms.ModelForm):
    """Wizard step 2: where the connection is. Areas are filtered by city (htmx).

    One "Coordinates" box takes the text copied from Google Maps; clean() splits it into latitude/longitude.
    """

    coordinates = forms.CharField(
        label="Coordinates", max_length=80,
        help_text="In Google Maps right-click (or long-press) the place, copy the numbers and paste them here.",
        widget=forms.TextInput(attrs={"inputmode": "decimal", "autocomplete": "off", "placeholder": COORDS_EXAMPLE}),
    )

    class Meta:
        model = Customer
        fields = ["district", "city", "area", "address", "coordinates"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.latitude is not None and self.instance.longitude is not None:
            self.initial.setdefault("coordinates", f"{self.instance.latitude}, {self.instance.longitude}")
        site = SiteSettings.load()
        if not self.instance.city_id and site.city_id:
            self.initial["city"] = site.city_id  # model_to_dict already put None there
        districts = list(District.objects.all()[:2])
        district = self.fields["district"]
        district.required = bool(districts)  # Annex-B needs it once Settings has districts
        if not self.instance.district_id:
            self.initial["district"] = site.district_id or (districts[0].pk if len(districts) == 1 else None)
        if len(districts) == 1:
            district.disabled = True  # the only district: shown, nothing to choose
        district.help_text = "" if districts else "Add districts in Settings > Cities, districts & areas."
        if self.is_bound:
            city = self.data.get(self.add_prefix("city"))
        else:
            city = self.instance.city_id or self.initial.get("city")
        self.fields["area"].queryset = Area.objects.filter(city_id=city) if city else Area.objects.none()
        self.fields["city"].widget.attrs.update({
            "hx-get": reverse_lazy("customers:areas"), "hx-target": f"#{self['area'].auto_id}",
            "hx-trigger": "change", "hx-swap": "innerHTML",
        })
        bootstrap(self)

    def clean(self):
        data = super().clean()
        if data.get("area") and data.get("city") and data["area"].city_id != data["city"].pk:
            self.add_error("area", "Area is not in the selected city.")
        if "coordinates" in data:
            try:
                self.instance.latitude, self.instance.longitude = parse_coordinates(data["coordinates"])
            except ValidationError as exc:
                self.add_error("coordinates", exc)
        return data


# Annex-B columns not on the edit form: generated, or entered as one Coordinates box, or fixed (Pakistan).
NOT_EDITABLE = ("customer_id", "latitude", "longitude", "country")


class CustomerForm(BasicForm, AddressForm):
    """Edit an existing customer: every Annex-B field on one form (latitude/longitude as one Coordinates box)."""

    class Meta(BasicForm.Meta):
        fields = [key for key, _label in ANNEX_B_COLUMNS if key not in NOT_EDITABLE]
        fields.insert(fields.index("district") + 1, "coordinates")
        fields.remove("type")
        fields.insert(fields.index("ntn"), "type")  # Type decides whether NTN is needed: keep them together
        widgets = {**BasicForm.Meta.widgets, **AddressForm.Meta.widgets}


class KycForm(forms.ModelForm):
    """CNIC pictures (private). Required in the wizard unless already uploaded; optional on edit."""

    class Meta:
        model = Customer
        fields = ["cnic_front", "cnic_back"]
        help_texts = {"cnic_front": "JPEG, PNG or PDF, up to 5 MB.", "cnic_back": "JPEG, PNG or PDF, up to 5 MB."}

    def __init__(self, *args, required=True, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.required = required and not getattr(self.instance, name)
            field.widget = forms.FileInput(attrs={"accept": KYC_ACCEPT})
        bootstrap(self)

    def _clean_file(self, name):
        upload = self.cleaned_data.get(name)
        if upload and hasattr(upload, "content_type"):  # a new upload, not the stored file
            upload.name = f"cnic{validate_kyc_file(upload)}"  # real name is random (kyc_upload_to)
        return upload

    def clean_cnic_front(self):
        return self._clean_file("cnic_front")

    def clean_cnic_back(self):
        return self._clean_file("cnic_back")


class ServiceForm(forms.ModelForm):
    """Service block. On edit the package changes only through the Change package action."""

    class Meta:
        model = Service
        fields = ["package", "pppoe_password", "mac_binding", "static_ip", "nas"]
        labels = {"pppoe_password": "PPPoE password", "mac_binding": "MAC binding", "nas": "Router"}
        help_texts = {"pppoe_password": "Generated; you may change it.", "mac_binding": "Optional.",
                      "static_ip": "Optional."}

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

    def draft_data(self):
        """JSON-safe copy of the valid data, fed back as `data=` on later steps."""
        data = self.cleaned_data
        return {"package": data["package"].pk, "nas": data["nas"].pk, "pppoe_password": data["pppoe_password"],
                "mac_binding": data["mac_binding"], "static_ip": data["static_ip"] or ""}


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
