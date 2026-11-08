"""Payment transactions."""
from django.conf import settings
from django.db import models
from django.urls import reverse


class Payment(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCESS = "success", "Successful"
        FAILED = "failed", "Failed"
        ABANDONED = "abandoned", "Abandoned"

    class Channel(models.TextChoices):
        PAYSTACK = "paystack", "Paystack"
        MANUAL = "manual", "Manual (staff verified)"

    reference = models.CharField(max_length=64, unique=True, db_index=True)
    subscriber = models.ForeignKey(
        "subscriptions.Subscriber",
        on_delete=models.CASCADE,
        related_name="payments",
    )
    plan = models.ForeignKey(
        "subscriptions.Plan", on_delete=models.PROTECT, related_name="payments"
    )
    subscription = models.ForeignKey(
        "subscriptions.Subscription",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="payments",
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default="KES")
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    channel = models.CharField(max_length=12, choices=Channel.choices, default=Channel.PAYSTACK)
    gateway_response = models.TextField(blank=True)
    gateway_data = models.JSONField(default=dict, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="payments_recorded",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def amount_label(self) -> str:
        return f"{self.currency} {self.amount:,.2f}"

    @property
    def is_successful(self) -> bool:
        return self.status == self.Status.SUCCESS

    @property
    def status_label(self) -> str:
        return self.get_status_display()

    def get_absolute_url(self):
        return reverse("payment_result", args=[self.reference])

    def __str__(self) -> str:
        return f"{self.reference} ({self.status})"
