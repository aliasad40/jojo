import ipaddress
import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile

from compliance.models import PortAppMap
from core.models import DISCORD_WEBHOOK_RE, SiteSettings, StaffProfile, default_alert_rules
from core.roles import ALL_ROLES
from customers.models import Area, City, Customer
from customers.validators import validate_cnic, validate_mobile

ROLE_CHOICES = [(r, r) for r in ALL_ROLES]
LOGO_MAX_BYTES = 1024 * 1024
LOGIN_BG_MAX_BYTES = 3 * 1024 * 1024
# First character alphanumeric so the value can never be read as an rsync/ssh option.
OFFSITE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*:/[A-Za-z0-9._/-]*")


class BootstrapMixin:
    """Adds Bootstrap 5 classes to every widget."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.bootstrap()

    def bootstrap(self):
        for field in self.fields.values():
            w = field.widget
            if isinstance(w, forms.CheckboxInput):
                css = "form-check-input"
            elif isinstance(w, forms.Select):
                css = "form-select"
            else:
                css = "form-control"
            if css not in w.attrs.get("class", ""):
                w.attrs["class"] = f"{w.attrs.get('class', '')} {css}".strip()


class CompanyForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = [
            "company_name", "short_code", "logo", "login_background", "ntn", "strn",
            "prov_tax_authority", "prov_tax_reg_no", "address", "phone", "email",
        ]  # fmt: skip
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}
        help_texts = {
            "short_code": "2 to 6 lowercase letters, used in PPPoE usernames.",
            "logo": "PNG or JPEG, 1 MB max.",
            "login_background": "Picture behind the login box. PNG or JPEG, 3 MB max. A dark shade is added on top.",
        }

    def clean_short_code(self):
        value = self.cleaned_data["short_code"].strip()
        if not re.fullmatch(r"[a-z]{2,6}", value):
            raise ValidationError("Use 2 to 6 lowercase letters (a-z).")
        return value

    def clean_ntn(self):
        value = self.cleaned_data["ntn"].strip()
        if value and not re.fullmatch(r"\d{7}-\d", value):
            raise ValidationError("NTN format is 1234567-8.")
        return value

    def clean_logo(self):
        return clean_image(self.cleaned_data.get("logo"), LOGO_MAX_BYTES, "The logo", "logo")

    def clean_login_background(self):
        upload = self.cleaned_data.get("login_background")
        return clean_image(upload, LOGIN_BG_MAX_BYTES, "The login picture", "login-bg")


def clean_image(upload, max_bytes, what, stem):
    """Size and Pillow-verified type check for a new upload; stores it under a fixed safe name."""
    if isinstance(upload, UploadedFile):
        if upload.size > max_bytes:
            raise ValidationError(f"{what} must be {max_bytes // (1024 * 1024)} MB or smaller.")
        fmt = getattr(getattr(upload, "image", None), "format", None)  # set by forms.ImageField after Pillow check
        if fmt not in ("PNG", "JPEG"):
            raise ValidationError(f"{what} must be a PNG or JPEG image.")
        upload.name = f"{stem}.png" if fmt == "PNG" else f"{stem}.jpg"
    return upload


class TaxBillingForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = [
            "invoice_prefix", "prices_include_tax", "grace_days", "invoice_days_before_expiry",
            "late_fine_amount", "payment_instructions",
        ]  # fmt: skip
        widgets = {"payment_instructions": forms.Textarea(attrs={"rows": 3})}

    def clean_invoice_prefix(self):
        value = self.cleaned_data["invoice_prefix"].strip().upper()
        if not re.fullmatch(r"[A-Z0-9-]{1,10}", value):
            raise ValidationError("Use 1 to 10 letters, digits or dashes.")
        return value

    def clean_late_fine_amount(self):
        value = self.cleaned_data["late_fine_amount"]
        if value < 0:
            raise ValidationError("Cannot be negative.")
        return value


class NotificationsForm(BootstrapMixin, forms.ModelForm):
    """Secrets are write-only: empty keeps the stored value, the checkbox removes it."""

    SECRETS = ("discord_webhook", "smtp_password")

    discord_webhook = forms.CharField(
        label="Discord webhook URL", required=False, max_length=300, widget=forms.PasswordInput(render_value=False),
        help_text="In Discord: Server Settings > Integrations > Webhooks > New Webhook > Copy Webhook URL. "
        "Leave empty to keep the current one.",
    )  # fmt: skip
    clear_discord_webhook = forms.BooleanField(required=False, label="Remove the Discord webhook")
    smtp_password = forms.CharField(
        label="SMTP password", required=False, widget=forms.PasswordInput(render_value=False),
        help_text="Leave empty to keep the current one.",
    )  # fmt: skip
    clear_smtp_password = forms.BooleanField(required=False, label="Remove the SMTP password")

    class Meta:
        model = SiteSettings
        fields = [
            "smtp_host", "smtp_port", "smtp_user", "smtp_from", "smtp_tls", "alert_email_to",
            "backup_alerts",
        ]  # fmt: skip
        widgets = {"backup_alerts": forms.CheckboxInput(attrs={"role": "switch"})}
        labels = {"backup_alerts": "Backup alerts"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        rules = {**default_alert_rules(), **(self.instance.alert_rules or {})}
        for key in default_alert_rules():
            self.fields[f"rule_{key}"] = forms.IntegerField(
                label=key.replace("_", " ").capitalize(),
                min_value=1,
                max_value=100 if key.endswith("_percent") else None,
                initial=rules[key],
            )
        self.bootstrap()

    def main_fields(self):
        return [f for f in self.visible_fields() if not f.name.startswith("rule_") and f.name != "backup_alerts"]

    def backup_fields(self):
        return [self["backup_alerts"]]

    def rule_fields(self):
        return [self[f"rule_{key}"] for key in default_alert_rules()]

    def clean_discord_webhook(self):
        value = self.cleaned_data["discord_webhook"].strip()
        if value and not DISCORD_WEBHOOK_RE.fullmatch(value):
            raise ValidationError("Paste the full https://discord.com/api/webhooks/<id>/<token> URL.")
        return value

    def clean_smtp_port(self):
        port = self.cleaned_data["smtp_port"]
        if not 1 <= port <= 65535:
            raise ValidationError("Port must be 1 to 65535.")
        return port

    def save(self, commit=True):
        site = super().save(commit=False)
        for name in self.SECRETS:
            if self.cleaned_data.get(f"clear_{name}"):
                setattr(site, name, "")
            elif self.cleaned_data.get(name):
                setattr(site, name, self.cleaned_data[name])  # property setter encrypts
        site.alert_rules = {
            **(site.alert_rules or {}),
            **{key: self.cleaned_data[f"rule_{key}"] for key in default_alert_rules()},
        }
        if commit:
            site.save()
        return site


class OffsiteForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = ["offsite_target", "admin_allow_list"]
        widgets = {"admin_allow_list": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, client_ip=None, **kwargs):
        self.client_ip = client_ip
        super().__init__(*args, **kwargs)

    def clean_offsite_target(self):
        value = self.cleaned_data["offsite_target"].strip()
        if value and not OFFSITE_RE.fullmatch(value):
            raise ValidationError("Use user@host:/path (letters, digits, . _ - and / only).")
        return value

    def clean_admin_allow_list(self):
        nets, bad = [], []
        for line in self.cleaned_data["admin_allow_list"].splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                nets.append(ipaddress.ip_network(line))  # strict: host bits must be zero
            except ValueError:
                bad.append(line)
        if bad:
            raise ValidationError(f"Not a valid IP address or network: {', '.join(bad)}")
        if nets:
            try:
                current = ipaddress.ip_address(self.client_ip or "")
            except ValueError:
                current = None
            if current is None or not any(current in net for net in nets):
                raise ValidationError(
                    f"Your current address ({self.client_ip or 'unknown'}) is not in the list. "
                    "Add it first, or you will lock yourself out."
                )
        lines = [str(n.network_address) if n.prefixlen == n.max_prefixlen else str(n) for n in nets]
        return "\n".join(dict.fromkeys(lines))


class CityForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = City
        fields = ["code", "name"]
        help_texts = {"code": "2 to 5 letters, e.g. FSD. Used in Customer IDs."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and Customer.objects.filter(city=self.instance).exists():
            self.fields["code"].disabled = True
            self.fields["code"].help_text = "Cannot change: customers already use this code."

    def clean_code(self):
        value = self.cleaned_data["code"].strip().upper()
        if not re.fullmatch(r"[A-Z]{2,5}", value):
            raise ValidationError("Use 2 to 5 letters.")
        return value


class AreaForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Area
        fields = ["city", "name"]


class PortAppMapForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = PortAppMap
        fields = ["protocol", "port", "label"]

    def clean_port(self):
        port = self.cleaned_data["port"]
        if not 1 <= port <= 65535:
            raise ValidationError("Port must be 1 to 65535.")
        return port


class UserCreateForm(BootstrapMixin, UserCreationForm):
    role = forms.ChoiceField(choices=ROLE_CHOICES)

    class Meta(UserCreationForm.Meta):
        model = get_user_model()
        fields = ("username", "first_name", "email")
        labels = {"first_name": "Name"}


class UserEditForm(BootstrapMixin, forms.ModelForm):
    role = forms.ChoiceField(choices=ROLE_CHOICES)

    class Meta:
        model = get_user_model()
        fields = ("first_name", "email")
        labels = {"first_name": "Name"}


class UserPasswordForm(BootstrapMixin, SetPasswordForm):
    pass


class StaffProfileForm(BootstrapMixin, forms.ModelForm):
    """HR block on the user form: designation, contact, joining date and shift."""

    class Meta:
        model = StaffProfile
        fields = ("designation", "department", "mobile", "cnic", "joining_date", "shift_start", "shift_end",
                  "weekly_off")
        widgets = {
            "joining_date": forms.DateInput(attrs={"type": "date"}),
            "shift_start": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "shift_end": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        }
        help_texts = {"mobile": "e.g. 03001234567", "cnic": "13 digits, dashes optional",
                      "shift_end": "Earlier than the start means the shift ends the next day (night shift)."}

    def clean_mobile(self):
        value = self.cleaned_data["mobile"]
        return validate_mobile(value) if value else ""

    def clean_cnic(self):
        value = self.cleaned_data["cnic"]
        return validate_cnic(value) if value else ""

    def clean(self):
        data = super().clean()
        if bool(data.get("shift_start")) != bool(data.get("shift_end")):
            raise ValidationError("Give both shift start and shift end, or neither.")
        return data
