"""Custom user model, plus the Role rows that decide what a user may do.

Roles are data, not code: add one in the database and every screen that
checks capabilities picks it up without a redeploy. Nothing here hard-codes
which role a new account receives -- that comes from whichever row is
marked ``is_default``.
"""
import logging

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import models
from django.urls import NoReverseMatch, reverse

logger = logging.getLogger(__name__)


class Role(models.Model):
    """A role: its display name, where it lands after login, and which
    capability flags it carries."""

    name = models.SlugField(
        max_length=40,
        unique=True,
        help_text="Stable key referenced by code and tests, e.g. administrator.",
    )
    label = models.CharField(
        max_length=60,
        help_text="Shown to people, e.g. Administrator.",
    )
    dashboard = models.CharField(
        max_length=200,
        help_text=(
            "URL name opened after login, e.g. dashboard_admin. "
            "Leave pointing at an existing dashboard when adding a role."
        ),
    )
    is_administrator = models.BooleanField(
        default=False,
        help_text="Opens administrator-only screens (user roles, dashboards).",
    )
    is_support_staff = models.BooleanField(
        default=False,
        help_text="Opens the subscriber register and the support portal.",
    )
    is_reader = models.BooleanField(
        default=False,
        help_text="A reading subscriber: plans, payments and receipts.",
    )
    is_default = models.BooleanField(
        default=False,
        help_text="Role given to accounts that do not name one (signup, staff-created logins).",
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Retired roles stay on existing accounts but can no longer be assigned.",
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.label

    # -------------------------------------------------------- lifecycle
    def save(self, *args, **kwargs):
        # Exactly one default: making this one the default clears the rest.
        # MySQL has no partial indexes, so the rule lives here.
        if self.is_default:
            others = Role.objects.filter(is_default=True)
            if self.pk:
                others = others.exclude(pk=self.pk)
            others.update(is_default=False)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.dashboard:
            try:
                reverse(self.dashboard)
            except NoReverseMatch:
                raise ValidationError(
                    {"dashboard": f"No route named {self.dashboard!r} exists."}
                )

    # ------------------------------------------------------------ lookup
    @classmethod
    def get_default(cls) -> "Role":
        """The role new accounts receive -- configuration, not a constant."""
        role = cls.objects.filter(is_active=True, is_default=True).first()
        if role is None:
            raise ImproperlyConfigured(
                "No active role is marked is_default. Set it on exactly one "
                "Role row (Django admin -> Accounts -> Roles) before creating accounts."
            )
        return role


class User(AbstractUser):
    role = models.ForeignKey(
        Role,
        on_delete=models.PROTECT,
        related_name="users",
        help_text="Decides which dashboard the user lands on and which screens they may open.",
    )
    phone = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ["username"]

    def save(self, *args, **kwargs):
        """Fill in the configured default role for accounts that do not name one.

        This lives here rather than in the field's ``default`` because Django
        instantiates a bare user during its system checks, before the Role
        table necessarily exists - a query in ``default`` breaks ``migrate``.
        """
        if not self.role_id:
            self.role = Role.get_default()
        super().save(*args, **kwargs)

    # -------------------------------------------------------- helpers
    @property
    def is_admin_role(self) -> bool:
        return bool(self.role_id and self.role.is_administrator) or self.is_superuser

    @property
    def is_staff_role(self) -> bool:
        return bool(self.role_id and self.role.is_support_staff)

    @property
    def is_subscriber_role(self) -> bool:
        return bool(self.role_id and self.role.is_reader)

    @property
    def role_label(self) -> str:
        return self.role.label if self.role_id else "-"

    @property
    def dashboard_url(self) -> str:
        """Where this user lands after signing in.

        The role row says where. If it names a route that does not exist we
        fall back to the capability flags, so a bad data row cannot lock
        anyone out of the site.
        """
        if self.role_id and self.role.dashboard:
            try:
                return reverse(self.role.dashboard)
            except NoReverseMatch:
                logger.warning(
                    "Role %r names unknown dashboard %r; using capabilities instead.",
                    self.role.name,
                    self.role.dashboard,
                )
        if self.is_admin_role:
            return reverse("dashboard_admin")
        if self.is_staff_role:
            return reverse("dashboard_staff")
        return reverse("dashboard_subscriber")

    @property
    def display_name(self) -> str:
        return self.get_full_name() or self.username

    def __str__(self) -> str:
        return f"{self.username} ({self.role_label})"
