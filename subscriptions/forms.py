"""Subscriber forms. Duplicate detection lives here so no screen that
writes a subscriber can bypass it (the DB constraints are the backstop)."""
import secrets

from django import forms
from django.contrib.auth import get_user_model

from .models import Subscriber, normalize_email, normalize_phone

User = get_user_model()


def generate_password() -> str:
    """Temporary password that clears Django's validators."""
    return secrets.token_urlsafe(9)


class DuplicateAwareMixin:
    """Rejects submissions that clash with an existing e-mail or phone."""

    def clean(self):
        cleaned = super().clean()
        email = cleaned.get("email") or ""
        phone = cleaned.get("phone") or ""
        exclude_pk = getattr(self.instance, "pk", None)
        duplicates = Subscriber.find_duplicates(email, phone, exclude_pk=exclude_pk)
        if duplicates:
            clash = duplicates[0]
            self.duplicates = duplicates
            field = "email" if email and clash.email.lower() == email.lower() else "phone"
            self.add_error(
                field,
                forms.ValidationError(
                    (
                        f"Conflict: this contact already exists as record "
                        f"#{clash.pk} - {clash.full_name} ({clash.email}"
                        f"{', ' + clash.phone if clash.phone else ''}). "
                        f"Update that record instead of creating a duplicate."
                    ),
                    code="duplicate",
                ),
            )
        return cleaned


class SubscriberBaseForm(DuplicateAwareMixin, forms.ModelForm):
    class Meta:
        model = Subscriber
        fields = [
            "first_name",
            "last_name",
            "email",
            "phone",
            "address",
            "notes",
        ]
        widgets = {
            "first_name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "First name"}
            ),
            "last_name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Last name"}
            ),
            "email": forms.EmailInput(
                attrs={"class": "form-control", "placeholder": "reader@example.com"}
            ),
            "phone": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "0712 345 678",
                    "inputmode": "tel",
                }
            ),
            "address": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "P.O. Box, Nairobi"}
            ),
            "notes": forms.Textarea(
                attrs={"class": "form-control", "rows": 3, "placeholder": "Optional notes"}
            ),
        }

    def clean_email(self):
        return normalize_email(self.cleaned_data["email"])

    def clean_phone(self):
        phone = normalize_phone(self.cleaned_data.get("phone", ""))
        if phone and not phone.startswith("+254"):
            raise forms.ValidationError(
                "Enter a Kenyan number, e.g. 0712 345 678 or +254 712 345 678."
            )
        return phone


class SubscriberForm(SubscriberBaseForm):
    """Add a subscriber, optionally creating login credentials too."""

    create_login = forms.BooleanField(
        required=False,
        initial=False,
        label="Create a login for this reader",
        help_text="Sends them to their own subscriber dashboard.",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    password = forms.CharField(
        required=False,
        label="Password",
        widget=forms.PasswordInput(
            attrs={"class": "form-control", "placeholder": "At least 8 characters"}
        ),
        help_text="Leave blank to generate a temporary password.",
    )

    class Meta(SubscriberBaseForm.Meta):
        fields = SubscriberBaseForm.Meta.fields

    def clean_password(self):
        password = self.cleaned_data.get("password", "")
        create_login = self.cleaned_data.get("create_login")
        if create_login and password and len(password) < 8:
            raise forms.ValidationError("Password must be at least 8 characters.")
        return password

    def save(self, commit=True):
        subscriber = super().save(commit=False)
        if commit:
            subscriber.save()
            if self.cleaned_data.get("create_login"):
                self._create_login(subscriber)
        return subscriber

    def _create_login(self, subscriber: Subscriber):
        password = self.cleaned_data.get("password") or generate_password()
        username = subscriber.email
        if User.objects.filter(username__iexact=username).exists():
            username = f"{subscriber.email.split('@')[0]}-{subscriber.pk}"
        # No role is passed: User.save() fills in whichever Role row is
        # marked is_default, so who a new login becomes is configuration.
        user = User.objects.create_user(
            username=username,
            email=subscriber.email,
            password=password,
            first_name=subscriber.first_name,
            last_name=subscriber.last_name,
            phone=subscriber.phone,
        )
        subscriber.user = user
        subscriber.save(update_fields=["user"])
        self.generated_password = None if self.cleaned_data.get("password") else password


class SubscriberUpdateForm(SubscriberBaseForm):
    """Staff edit form: same contacts plus lifecycle status."""

    status = forms.ChoiceField(
        choices=Subscriber.Status.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="Account status",
    )

    class Meta(SubscriberBaseForm.Meta):
        fields = SubscriberBaseForm.Meta.fields + ["status"]
