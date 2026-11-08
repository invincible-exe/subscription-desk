from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordResetForm,
    SetPasswordForm,
)
from django.contrib.auth.password_validation import validate_password
from django.db.models import Q

from subscriptions.models import Subscriber, normalize_email, normalize_phone

from . import throttle

User = get_user_model()


class LoginForm(AuthenticationForm):
    """Login form: email/username + password + remember me."""

    username = forms.CharField(
        label="Email or username",
        max_length=254,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "you@media.co.ke",
                "autocomplete": "username",
                "autofocus": True,
            }
        ),
    )
    password = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Your password",
                "autocomplete": "current-password",
            }
        ),
    )
    remember = forms.BooleanField(
        required=False,
        initial=True,
        label="Keep me signed in on this device",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    error_messages = {
        "invalid_login": "Those credentials do not match an account. Check them and try again.",
        "inactive": "This account has been deactivated. Contact an administrator.",
    }

    def clean(self):
        # Refuse a locked-out attempt *before* the password is checked, so a
        # throttled caller learns nothing about whether the account exists.
        if self.request is not None:
            remaining = throttle.lockout_remaining(
                self.request, self.cleaned_data.get("username", "")
            )
            if remaining:
                raise forms.ValidationError(
                    throttle.lockout_message(remaining), code="throttled"
                )
        return super().clean()


class PasswordResetEmailForm(PasswordResetForm):
    """Account recovery: ask for the address on the account.

    Only the widget differs from Django's form - the built-in ``clean_email``
    behaviour is kept, so a reset link is never sent for an address that has
    no account.
    """

    email = forms.EmailField(
        label="Email address",
        max_length=254,
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "you@media.co.ke",
                "autocomplete": "email",
                "autofocus": True,
            }
        ),
    )


class PasswordResetConfirmForm(SetPasswordForm):
    """New-password step of the recovery flow, styled like the rest."""

    new_password1 = forms.CharField(
        label="New password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "At least 8 characters",
                "autocomplete": "new-password",
                "autofocus": True,
            }
        ),
    )
    new_password2 = forms.CharField(
        label="Confirm new password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Repeat the new password",
                "autocomplete": "new-password",
            }
        ),
    )


class RegisterForm(forms.ModelForm):
    """Self-service sign-up.

    Creates the login *and* the reader record it belongs to, so a new
    visitor lands on the subscriber dashboard already linked. The role is
    hard-wired to ``subscriber``: nothing here accepts a role from input,
    so the form cannot be used to mint an administrator.
    """

    first_name = forms.CharField(
        label="First name",
        max_length=60,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "First name",
                "autocomplete": "given-name",
                "autofocus": True,
            }
        ),
    )
    last_name = forms.CharField(
        label="Last name",
        max_length=60,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Last name",
                "autocomplete": "family-name",
            }
        ),
    )
    email = forms.EmailField(
        label="Email address",
        max_length=254,
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "you@media.co.ke",
                "autocomplete": "email",
            }
        ),
    )
    phone = forms.CharField(
        label="Phone",
        required=False,
        max_length=20,
        help_text="Used for M-Pesa receipts. Leave blank if you have no number on file.",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "0712 345 678",
                "inputmode": "tel",
                "autocomplete": "tel",
            }
        ),
    )
    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "At least 8 characters",
                "autocomplete": "new-password",
            }
        ),
    )
    password2 = forms.CharField(
        label="Confirm password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Repeat the password",
                "autocomplete": "new-password",
            }
        ),
    )

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "phone"]

    # ---------------------------------------------------------- validation
    def clean_email(self):
        email = normalize_email(self.cleaned_data["email"])
        if User.objects.filter(
            Q(username__iexact=email) | Q(email__iexact=email)
        ).exists():
            raise forms.ValidationError(
                "An account already exists for this address. "
                "Sign in instead, or use a different email.",
                code="unique",
            )
        return email

    def clean_phone(self):
        phone = normalize_phone(self.cleaned_data.get("phone", ""))
        if not phone:
            return ""
        if not phone.startswith("+254"):
            raise forms.ValidationError(
                "Enter a Kenyan number, e.g. 0712 345 678 or +254 712 345 678."
            )
        return phone

    def clean_password1(self):
        password1 = self.cleaned_data.get("password1")
        if password1:
            # Validate against the identity being created so a password
            # equal to the e-mail address is rejected too.
            candidate = User(
                username=self.cleaned_data.get("email", ""),
                email=self.cleaned_data.get("email", ""),
                first_name=self.cleaned_data.get("first_name", ""),
                last_name=self.cleaned_data.get("last_name", ""),
            )
            validate_password(password1, user=candidate)
        return password1

    def clean_password2(self):
        password1 = self.cleaned_data.get("password1")
        password2 = self.cleaned_data.get("password2")
        if password1 and password2 and password1 != password2:
            raise forms.ValidationError("The two passwords do not match.")
        return password2

    def clean(self):
        cleaned = super().clean()
        if not self.has_relevant_errors():
            email = cleaned.get("email") or ""
            phone = cleaned.get("phone") or ""
            clash = Subscriber.find_duplicates(email=email, phone=phone)
            if clash:
                record = clash[0]
                field = (
                    "email"
                    if email and record.email.lower() == email.lower()
                    else "phone"
                )
                self.add_error(
                    field,
                    forms.ValidationError(
                        f"This contact already exists as record #{record.pk} - "
                        f"{record.full_name}. Sign in instead, or ask the support "
                        "desk to activate a login for it.",
                        code="duplicate",
                    ),
                )
        return cleaned

    def has_relevant_errors(self) -> bool:
        """True once e-mail/phone have been rejected - the duplicate check
        would only repeat a message the user has already seen."""
        return bool(self.errors.get("email") or self.errors.get("phone"))

    # ---------------------------------------------------------------- save
    def save(self, commit=True):
        user = super().save(commit=False)
        email = normalize_email(self.cleaned_data["email"])
        # The e-mail doubles as the username, which is what the login form
        # accepts alongside the seeded staff usernames.
        user.username = email
        user.email = email
        # No role is written here: User.save() fills in whichever Role row is
        # marked is_default, so who new accounts become is configuration.
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
            self.subscriber = Subscriber.objects.create(
                user=user,
                first_name=user.first_name,
                last_name=user.last_name,
                email=email,
                phone=normalize_phone(self.cleaned_data.get("phone")) or None,
            )
        return user
