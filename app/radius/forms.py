from django import forms
from django.core.validators import RegexValidator

from customers.forms import bootstrap
from radius.models import Nas

# Values below end up inside a RouterOS script, so keep them to plain characters.
_plain = RegexValidator(r"^[A-Za-z0-9._-]+$", "Letters, digits, dot, dash and underscore only.")
_interfaces = RegexValidator(r"^[A-Za-z0-9._\-, ]*$", "Comma-separated interface names.")


class NasForm(forms.ModelForm):
    class Meta:
        model = Nas
        fields = [
            "name", "ip", "routeros_version", "annex_a_source", "api_user", "api_port", "api_tls",
            "monitored_interfaces", "location", "is_active",
        ]
        labels = {"ip": "IP address", "routeros_version": "RouterOS version", "annex_a_source": "Annex-A source",
                  "api_user": "API user", "api_port": "API port", "api_tls": "API over TLS (api-ssl)"}
        help_texts = {"annex_a_source": "Leave empty for the default: IPFIX on v7, syslog on v6."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].validators.append(_plain)
        self.fields["api_user"].validators.append(_plain)
        self.fields["monitored_interfaces"].validators.append(_interfaces)
        bootstrap(self)

    def clean_api_port(self):
        port = self.cleaned_data["api_port"]
        if not 1 <= port <= 65535:
            raise forms.ValidationError("Port must be 1-65535.")
        return port
