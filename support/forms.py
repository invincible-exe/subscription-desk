from django import forms

from subscriptions.models import Plan

from .models import Complaint, ComplaintMessage


class SupportSearchForm(forms.Form):
    q = forms.CharField(
        required=False,
        label="Search",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Name, e-mail or phone number",
                "autocomplete": "off",
            }
        ),
    )


class ManualPaymentForm(forms.Form):
    """Staff confirms an offline payment (cash, M-Pesa till, bank transfer)."""

    plan = forms.ModelChoiceField(
        queryset=Plan.objects.filter(is_active=True),
        widget=forms.Select(attrs={"class": "form-select"}),
        label="Plan",
    )
    amount = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        widget=forms.NumberInput(
            attrs={"class": "form-control", "placeholder": "Defaults to plan price"}
        ),
        label="Amount received (KES)",
    )
    payment_ref = forms.CharField(
        required=False,
        max_length=40,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g. SGH4K2LM9P (M-Pesa)"}
        ),
        label="M-Pesa / receipt reference",
    )
    note = forms.CharField(
        required=False,
        max_length=200,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Optional note"}
        ),
        label="Note",
    )

    def clean(self):
        cleaned = super().clean()
        plan = cleaned.get("plan")
        amount = cleaned.get("amount")
        if plan and amount is not None and amount < plan.price:
            raise forms.ValidationError(
                f"Received amount is below the {plan.name} price of {plan.price_label}."
            )
        return cleaned


class ComplaintForm(forms.ModelForm):
    """What a reader reports: a short subject plus the detail."""

    class Meta:
        model = Complaint
        fields = ["subject", "body"]
        widgets = {
            "subject": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g. Payment taken but my access stopped",
                    "autofocus": True,
                }
            ),
            "body": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 6,
                    "placeholder": "Tell us what happened, and any reference you have...",
                }
            ),
        }


class ComplaintReplyForm(forms.ModelForm):
    """One message on the ticket thread - used by readers and staff."""

    class Meta:
        model = ComplaintMessage
        fields = ["body"]
        widgets = {
            "body": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Write a reply...",
                }
            ),
        }

    def clean_body(self):
        body = (self.cleaned_data.get("body") or "").strip()
        if not body:
            raise forms.ValidationError("Write something before posting a reply.")
        return body


class ComplaintStatusForm(forms.ModelForm):
    """Staff-only status change on a ticket."""

    class Meta:
        model = Complaint
        fields = ["status"]
        widgets = {
            "status": forms.Select(attrs={"class": "form-select"}),
        }
