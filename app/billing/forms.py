from decimal import Decimal

from django import forms

from billing.models import Invoice, InvoiceItemType, Payment
from billing.reports import AGING_BUCKETS
from customers.models import Customer

STATUS_CHOICES = [("", "Any status"), *Invoice.STATUS]
DATE = forms.DateInput(attrs={"type": "date"})


class InvoiceFilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=80, label="Search")
    status = forms.ChoiceField(required=False, choices=STATUS_CHOICES)
    kind = forms.ChoiceField(required=False, choices=[("", "Any kind"), *Invoice.KINDS])
    customer = forms.CharField(required=False, max_length=12, label="Customer ID")
    date_from = forms.DateField(required=False, widget=DATE)
    date_to = forms.DateField(required=False, widget=DATE)
    overdue = forms.BooleanField(required=False, label="Overdue only")
    aging = forms.ChoiceField(required=False, choices=[("", "Any age"), *[(b[0], b[1]) for b in AGING_BUCKETS]])


class PaymentFilterForm(forms.Form):
    method = forms.ChoiceField(required=False, choices=[("", "Any method"), *Payment.METHODS])
    date_from = forms.DateField(required=False, widget=DATE)
    date_to = forms.DateField(required=False, widget=DATE)


class CustomerPickForm(forms.Form):
    customer = forms.CharField(max_length=12, label="Customer ID", help_text="e.g. FSD-0001")

    def clean_customer(self):
        value = self.cleaned_data["customer"].strip()
        customer = Customer.objects.filter(customer_id__iexact=value).first()
        if customer is None:
            raise forms.ValidationError("No customer with this ID.")
        return customer


class LineForm(forms.Form):
    item_type = forms.ModelChoiceField(queryset=InvoiceItemType.objects.all())
    description = forms.CharField(max_length=200, required=False)
    qty = forms.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"), initial=1)
    unit_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"))


LineFormSet = forms.formset_factory(LineForm, extra=5)


class PaymentForm(forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    method = forms.ChoiceField(choices=Payment.METHODS)
    reference = forms.CharField(max_length=80, required=False)
