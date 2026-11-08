"""Audit trail: every record change and payment is written here."""
from django.conf import settings
from django.db import models


class AuditLog(models.Model):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_entries",
    )
    actor_label = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=60, db_index=True)
    entity_type = models.CharField(max_length=40, blank=True, db_index=True)
    entity_id = models.CharField(max_length=40, blank=True)
    message = models.TextField()
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "audit trail"

    @property
    def who(self) -> str:
        return self.actor_label or (self.actor.display_name if self.actor else "System")

    def __str__(self) -> str:
        return f"{self.action}: {self.message[:60]}"
