"""Complaints (tickets): what a reader raises from the site and what staff
answer back. This is the "responding to complaints received from the
website" half of the support portal in the project proposal.
"""
from django.conf import settings
from django.db import models
from django.urls import reverse


class Complaint(models.Model):
    """One reported problem, with a thread of replies underneath it."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        IN_PROGRESS = "in_progress", "In progress"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    reference = models.CharField(
        max_length=20,
        unique=True,
        editable=False,
        help_text="Quoted back to the reader, e.g. TKT-00012.",
    )
    subject = models.CharField(max_length=160)
    body = models.TextField(help_text="What the reader reported.")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.OPEN,
        db_index=True,
    )
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="complaints",
        help_text="The account that raised it.",
    )
    subscriber = models.ForeignKey(
        "subscriptions.Subscriber",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="complaints",
        help_text="Reader record this is about, when one is linked.",
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="complaints_assigned",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "-created_at"])]

    def save(self, *args, **kwargs):
        adding = self.pk is None
        super().save(*args, **kwargs)
        if adding and not self.reference:
            # Derived from the primary key so a reference can never be
            # handed out twice; written with update() to stay out of save().
            reference = f"TKT-{self.pk:05d}"
            Complaint.objects.filter(pk=self.pk).update(reference=reference)
            self.reference = reference

    @property
    def is_open(self) -> bool:
        return self.status in {self.Status.OPEN, self.Status.IN_PROGRESS}

    @property
    def status_label(self) -> str:
        return self.get_status_display()

    @property
    def last_reply(self):
        return self.messages.order_by("-created_at").first()

    def get_absolute_url(self):
        return reverse("complaint_detail", args=[self.pk])

    def __str__(self) -> str:
        return f"{self.reference} - {self.subject}"


class ComplaintMessage(models.Model):
    """A single reply on a complaint - from the reader or from staff."""

    complaint = models.ForeignKey(
        Complaint, on_delete=models.CASCADE, related_name="messages"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="complaint_messages",
    )
    author_label = models.CharField(max_length=150, blank=True)
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    @property
    def who(self) -> str:
        return self.author_label or (self.author.display_name if self.author else "System")

    def __str__(self) -> str:
        return f"reply on {self.complaint.reference} by {self.who}"
