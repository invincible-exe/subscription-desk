"""Subscriber, plan and subscription entities (see ERD, Table 2.3)."""
import re
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone


def normalize_email(value: str) -> str:
    return (value or "").strip().lower()


def normalize_phone(value: str) -> str:
    """Canonicalise Kenyan numbers so 0712..., +254712... and 712... match."""
    digits = re.sub(r"\D", "", value or "")
    if not digits:
        return ""
    if digits.startswith("0") and len(digits) == 10:
        digits = "254" + digits[1:]
    elif len(digits) == 9 and digits[0] in {"7", "1"}:
        digits = "254" + digits
    elif digits.startswith("254") and len(digits) == 12:
        pass
    return "+" + digits


class Plan(models.Model):
    """A subscription package (monthly, weekly, ...)."""

    name = models.CharField(max_length=80, unique=True)
    slug = models.SlugField(max_length=90, unique=True)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    duration_days = models.PositiveIntegerField(default=30)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["price"]

    @property
    def price_label(self) -> str:
        return f"KES {self.price:,.0f}"

    @property
    def period_label(self) -> str:
        return f"{self.duration_days} days"

    def __str__(self) -> str:
        return f"{self.name} ({self.price_label}/{self.duration_days}d)"


class Subscriber(models.Model):
    """A reader account. Uniqueness of e-mail/phone is enforced at the
    database level, which is what stops duplicate/conflicting records."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="subscriber_profile",
        help_text="Login created for this reader, if any.",
    )
    first_name = models.CharField(max_length=60)
    last_name = models.CharField(max_length=60)
    email = models.EmailField(db_index=True)
    # NULL means "no phone on file"; a unique index treats NULLs as
    # distinct, so any number of phone-less subscribers can coexist.
    phone = models.CharField(max_length=20, blank=True, null=True, db_index=True)
    address = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.ACTIVE
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="subscribers_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["last_name", "first_name"]
        constraints = [
            models.UniqueConstraint(
                Lower("email"),
                name="uniq_subscriber_email_ci",
            ),
            models.UniqueConstraint(
                Lower("phone"),
                name="uniq_subscriber_phone_ci",
            ),
        ]
        indexes = [models.Index(fields=["status", "last_name"])]

    # ------------------------------------------------------ properties
    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def display_status(self) -> str:
        return "Active" if self.status == self.Status.ACTIVE else "Inactive"

    @property
    def current_subscription(self):
        """The subscription that is live right now, if any."""
        today = timezone.localdate()
        return (
            self.subscriptions.filter(
                status=Subscription.Status.ACTIVE, end_date__gte=today
            )
            .order_by("-end_date")
            .first()
        )

    @property
    def has_active_subscription(self) -> bool:
        return self.current_subscription is not None

    @property
    def subscription_status_label(self) -> str:
        if self.status == self.Status.INACTIVE:
            return "Inactive"
        sub = self.current_subscription
        if sub:
            return "Active"
        if self.subscriptions.filter(status=Subscription.Status.EXPIRED).exists():
            return "Expired"
        if self.subscriptions.filter(status=Subscription.Status.PENDING).exists():
            return "Pending"
        return "No subscription"

    # ------------------------------------------------------ lookups
    @classmethod
    def find_duplicates(cls, email="", phone="", exclude_pk=None):
        """Return records that clash on e-mail or phone number."""
        qs = cls.objects.all()
        if exclude_pk:
            qs = qs.exclude(pk=exclude_pk)
        clashes = []
        email_n = normalize_email(email)
        phone_n = normalize_phone(phone)
        if email_n:
            clashes.extend(qs.filter(email__iexact=email_n))
        if phone_n:
            match = Q(phone__iexact=phone_n)
            if len(phone_n) >= 9:
                match |= Q(phone__endswith=phone_n[-9:])
            clashes.extend(qs.filter(match))
        # de-duplicate while preserving order
        seen, unique = set(), []
        for c in clashes:
            if c.pk not in seen:
                seen.add(c.pk)
                unique.append(c)
        return unique

    def save(self, *args, **kwargs):
        self.email = normalize_email(self.email)
        self.phone = normalize_phone(self.phone) or None
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("subscriber_detail", args=[self.pk])

    def __str__(self) -> str:
        return self.full_name


class Subscription(models.Model):
    """A paid period of access to a plan for a subscriber."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACTIVE = "active", "Active"
        EXPIRED = "expired", "Expired"
        CANCELLED = "cancelled", "Cancelled"

    subscriber = models.ForeignKey(
        Subscriber, on_delete=models.CASCADE, related_name="subscriptions"
    )
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="subscriptions")
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    source = models.CharField(
        max_length=20,
        default="paystack",
        choices=[("paystack", "Paystack"), ("manual", "Manual (staff)")],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    # ------------------------------------------------------ properties
    @property
    def is_current(self) -> bool:
        return self.status == self.Status.ACTIVE and self.end_date >= timezone.localdate()

    @property
    def days_left(self) -> int:
        return (self.end_date - timezone.localdate()).days

    @property
    def status_label(self) -> str:
        if self.status == self.Status.ACTIVE and self.end_date < timezone.localdate():
            return "Expired"
        return self.get_status_display()

    @classmethod
    def activate_for(cls, subscriber, plan, *, source="paystack", days=None):
        """Create or extend the live subscription after a confirmed payment.

        Extending starts from the current expiry date so paid-for time is
        never lost (renewal behaviour).
        """
        today = timezone.localdate()
        duration = days or plan.duration_days
        current = (
            cls.objects.filter(
                subscriber=subscriber,
                plan=plan,
                status=cls.Status.ACTIVE,
                end_date__gte=today,
            )
            .order_by("-end_date")
            .first()
        )
        if current:
            current.end_date = current.end_date + timedelta(days=duration)
            current.status = cls.Status.ACTIVE
            current.source = source
            current.save(update_fields=["end_date", "status", "source", "updated_at"])
            return current
        return cls.objects.create(
            subscriber=subscriber,
            plan=plan,
            start_date=today,
            end_date=today + timedelta(days=duration),
            status=cls.Status.ACTIVE,
            source=source,
        )

    @property
    def duration_days(self) -> int:
        return (self.end_date - self.start_date).days + 1

    def __str__(self) -> str:
        return f"{self.subscriber.full_name} - {self.plan.name} ({self.status})"
