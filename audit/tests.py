from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from audit.models import AuditLog
from subscriptions.models import Subscriber


class AuditTrailViewTests(TestCase):
    """Role-scoped access to /audit/."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(
            username="admin2",
            password="Demo@1234",
            role=Role.objects.get(name="admin"),
        )
        cls.reader_user = User.objects.create_user(
            username="reader2",
            password="Demo@1234",
            role=Role.objects.get(name="subscriber"),
            email="reader2@example.com",
        )
        cls.subscriber = Subscriber.objects.create(
            first_name="Amina",
            last_name="Wanjiku",
            email="reader2@example.com",
            phone="+254712000111",
            user=cls.reader_user,
        )
        cls.other = Subscriber.objects.create(
            first_name="Other",
            last_name="Reader",
            email="other@example.com",
            phone="+254712000222",
        )
        AuditLog.objects.create(
            actor=cls.admin,
            actor_label="Administrator",
            action="subscriber.update",
            entity_type="subscriber",
            entity_id=str(cls.subscriber.pk),
            message="Seeded for Amina Wanjiku",
        )
        AuditLog.objects.create(
            actor=cls.admin,
            actor_label="Administrator",
            action="subscriber.update",
            entity_type="subscriber",
            entity_id=str(cls.other.pk),
            message="Unrelated record",
        )

    def test_subscriber_is_refused(self):
        """Readers never open the trail - not even a scoped slice of it."""
        self.client.force_login(self.reader_user)
        response = self.client.get(reverse("audit_trail"))
        self.assertEqual(response.status_code, 403)

    def test_support_staff_sees_every_entry(self):
        staff = User.objects.create_user(
            username="helper2",
            password="Demo@1234",
            role=Role.objects.get(name="staff"),
        )
        self.client.force_login(staff)
        response = self.client.get(reverse("audit_trail"))
        messages = [entry.message for entry in response.context["entries"]]
        self.assertEqual(len(messages), 2)

    def test_admin_sees_every_entry(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("audit_trail"))
        messages = [entry.message for entry in response.context["entries"]]
        self.assertEqual(len(messages), 2)

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(reverse("audit_trail"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)
