"""Support portal: record updates, conflicts, manual payments,
complaints and management reports."""
import csv
import io
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from audit.models import AuditLog
from payments.models import Payment
from subscriptions.models import Plan, Subscriber, Subscription

from .models import Complaint


class SupportPortalTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username="support",
            password="SecretPass123!",
            role=Role.objects.get(name="staff"),
        )
        self.reader_user = User.objects.create_user(
            username="reader",
            password="SecretPass123!",
            role=Role.objects.get(name="subscriber"),
        )
        self.subscriber = Subscriber.objects.create(
            first_name="Cynthia",
            last_name="Njeri",
            email="cynthia@example.com",
            phone="+254733345678",
        )
        self.plan = Plan.objects.create(
            name="Monthly", slug="monthly", price=1200, duration_days=30
        )
        self.client.force_login(self.staff)

    def test_manual_payment_extends_access_and_is_audited(self):
        Subscription.objects.create(
            subscriber=self.subscriber,
            plan=self.plan,
            start_date=timezone.localdate() - timedelta(days=10),
            end_date=timezone.localdate() + timedelta(days=20),
            status=Subscription.Status.ACTIVE,
        )
        existing_end = self.subscriber.current_subscription.end_date

        response = self.client.post(
            reverse("support_record_payment", args=[self.subscriber.pk]),
            {
                "plan": self.plan.pk,
                "amount": "",
                "payment_ref": "SGH4K2LM9P",
                "note": "Cash at the counter",
            },
        )
        self.assertEqual(response.status_code, 302)

        self.subscriber.refresh_from_db()
        current = self.subscriber.current_subscription
        self.assertEqual(current.end_date, existing_end + timedelta(days=30))
        self.assertEqual(
            Payment.objects.filter(
                channel=Payment.Channel.MANUAL, status=Payment.Status.SUCCESS
            ).count(),
            1,
        )
        self.assertTrue(AuditLog.objects.filter(action="payment.manual").exists())

    def test_record_update_is_written_to_the_audit_trail(self):
        response = self.client.post(
            reverse("support_record_update", args=[self.subscriber.pk]),
            {
                "first_name": "Cynthia",
                "last_name": "Njeri",
                "email": "cynthia@example.com",
                "phone": "+254733345678",
                "address": "Kilimani, Nairobi",
                "notes": "Asked for the weekend edition",
                "status": Subscriber.Status.ACTIVE,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.subscriber.refresh_from_db()
        self.assertEqual(self.subscriber.address, "Kilimani, Nairobi")
        entry = AuditLog.objects.filter(action="subscriber.update").first()
        self.assertIsNotNone(entry)
        self.assertIn("Kilimani", entry.message)

    def test_conflicting_update_is_rejected_and_record_kept(self):
        Subscriber.objects.create(
            first_name="Other",
            last_name="Reader",
            email="taken@example.com",
            phone="+254711111111",
        )
        response = self.client.post(
            reverse("support_record_update", args=[self.subscriber.pk]),
            {
                "first_name": "Cynthia",
                "last_name": "Njeri",
                "email": "taken@example.com",
                "phone": "+254733345678",
                "address": "",
                "notes": "",
                "status": Subscriber.Status.ACTIVE,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already exists")
        self.subscriber.refresh_from_db()
        self.assertEqual(self.subscriber.email, "cynthia@example.com")
        self.assertFalse(AuditLog.objects.filter(action="subscriber.update").exists())

    def test_records_are_normalised_on_save(self):
        self.client.post(
            reverse("support_record_update", args=[self.subscriber.pk]),
            {
                "first_name": "Cynthia",
                "last_name": "Njeri",
                "email": "  Cynthia@Example.com ",
                "phone": "0733 345 678",
                "address": "",
                "notes": "",
                "status": Subscriber.Status.ACTIVE,
            },
        )
        self.subscriber.refresh_from_db()
        self.assertEqual(self.subscriber.email, "cynthia@example.com")
        self.assertEqual(self.subscriber.phone, "+254733345678")

    def test_readers_cannot_use_the_portal(self):
        self.client.force_login(self.reader_user)
        self.assertEqual(self.client.get(reverse("support_portal")).status_code, 302)
        self.assertEqual(
            self.client.get(
                reverse("support_record", args=[self.subscriber.pk])
            ).status_code,
            302,
        )


class ComplaintTests(TestCase):
    """The complaint desk: readers raise tickets, staff answer them."""

    def setUp(self):
        self.staff = User.objects.create_user(
            username="support",
            password="SecretPass123!",
            role=Role.objects.get(name="staff"),
        )
        self.reader = User.objects.create_user(
            username="reader@example.com",
            email="reader@example.com",
            password="SecretPass123!",
            role=Role.objects.get(name="subscriber"),
        )
        self.other = User.objects.create_user(
            username="other@example.com",
            email="other@example.com",
            password="SecretPass123!",
            role=Role.objects.get(name="subscriber"),
        )
        self.subscriber = Subscriber.objects.create(
            first_name="Cynthia",
            last_name="Njeri",
            email="cynthia@example.com",
            user=self.reader,
        )
        self.payload = {
            "subject": "Paid but still locked out",
            "body": "I paid KES 1200 on Friday and my access stopped.",
        }

    def _raise(self):
        self.client.force_login(self.reader)
        return self.client.post(reverse("complaint_create"), self.payload)

    def test_reader_raises_a_ticket_that_is_audited(self):
        response = self._raise()
        complaint = Complaint.objects.get()
        self.assertRedirects(response, reverse("complaint_detail", args=[complaint.pk]))
        self.assertTrue(complaint.reference.startswith("TKT-"))
        self.assertEqual(complaint.reporter, self.reader)
        self.assertEqual(complaint.subscriber, self.subscriber)
        self.assertEqual(complaint.status, Complaint.Status.OPEN)
        self.assertTrue(
            AuditLog.objects.filter(
                action="complaint.create", entity_id=str(complaint.pk)
            ).exists()
        )

    def test_ticket_is_audited_and_readers_see_only_their_own(self):
        self._raise()
        self.client.force_login(self.other)
        self.assertEqual(Complaint.objects.count(), 1)
        response = self.client.get(reverse("complaint_list"))
        self.assertNotContains(response, "Paid but still locked out")

        complaint = Complaint.objects.get()
        # A reader cannot open someone else's ticket either.
        response = self.client.get(reverse("complaint_detail", args=[complaint.pk]))
        self.assertRedirects(response, reverse("complaint_list"))

    def test_staff_see_every_ticket_and_can_move_it_along(self):
        self._raise()
        complaint = Complaint.objects.get()

        self.client.force_login(self.staff)
        response = self.client.get(reverse("complaint_list"))
        self.assertContains(response, "Paid but still locked out")

        response = self.client.post(
            reverse("complaint_detail", args=[complaint.pk]),
            {"body": "We can see the payment - reactivating now."},
        )
        self.assertEqual(response.status_code, 302)
        complaint.refresh_from_db()
        self.assertEqual(complaint.messages.count(), 1)
        self.assertEqual(complaint.status, Complaint.Status.IN_PROGRESS)
        self.assertEqual(complaint.assigned_to, self.staff)

        response = self.client.post(
            reverse("complaint_status", args=[complaint.pk]),
            {"status": Complaint.Status.RESOLVED},
        )
        self.assertEqual(response.status_code, 302)
        complaint.refresh_from_db()
        self.assertEqual(complaint.status, Complaint.Status.RESOLVED)
        self.assertIsNotNone(complaint.resolved_at)
        self.assertTrue(
            AuditLog.objects.filter(action="complaint.status").exists()
        )

    def test_readers_can_reply_but_not_change_status(self):
        self._raise()
        complaint = Complaint.objects.get()
        self.client.force_login(self.reader)

        response = self.client.post(
            reverse("complaint_detail", args=[complaint.pk]),
            {"body": "My payment reference is SGH4K2LM9P."},
        )
        self.assertEqual(response.status_code, 302)
        complaint.refresh_from_db()
        self.assertEqual(complaint.messages.count(), 1)
        # Replying as a reader must not pick the ticket up.
        self.assertEqual(complaint.status, Complaint.Status.OPEN)

        self.client.post(
            reverse("complaint_status", args=[complaint.pk]),
            {"status": Complaint.Status.CLOSED},
        )
        complaint.refresh_from_db()
        self.assertEqual(complaint.status, Complaint.Status.OPEN)

    def test_anonymous_visitors_are_sent_to_login(self):
        response = self.client.get(reverse("complaint_list"))
        self.assertEqual(response.status_code, 302)


class ReportTests(TestCase):
    """Period summary and CSV exports - staff only."""

    def setUp(self):
        self.staff = User.objects.create_user(
            username="support",
            password="SecretPass123!",
            role=Role.objects.get(name="staff"),
        )
        self.reader = User.objects.create_user(
            username="reader@example.com",
            email="reader@example.com",
            password="SecretPass123!",
            role=Role.objects.get(name="subscriber"),
        )
        self.plan = Plan.objects.create(
            name="Monthly", slug="monthly", price=1200, duration_days=30
        )
        self.subscriber = Subscriber.objects.create(
            first_name="Amina",
            last_name="Wanjiku",
            email="amina@example.com",
        )
        self.payment = Payment.objects.create(
            reference="SMS-REPORT01",
            subscriber=self.subscriber,
            plan=self.plan,
            amount=self.plan.price,
            status=Payment.Status.SUCCESS,
            channel=Payment.Channel.PAYSTACK,
            paid_at=timezone.now(),
        )

    def test_reports_page_is_staff_only(self):
        # Signed out first: these views must bounce, never 500.
        for name in ("reports_index", "export_transactions", "export_subscribers"):
            with self.subTest(anonymous=name):
                self.assertEqual(
                    self.client.get(reverse(name)).status_code, 302
                )

        self.client.force_login(self.reader)
        for name in ("reports_index", "export_transactions", "export_subscribers"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.client.get(reverse(name)).status_code, 302
                )

    def test_reports_page_shows_the_period_totals(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("reports_index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Revenue by plan")
        self.assertEqual(response.context["summary"]["transactions"], 1)
        self.assertEqual(response.context["summary"]["new_subscribers"], 1)

    def test_transactions_csv_lists_the_period(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("export_transactions"))
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertIn("reference", rows[0])
        self.assertIn("SMS-REPORT01", [row[0] for row in rows[1:]])

    def test_subscribers_csv_carries_the_register(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("export_subscribers"))
        body = response.content.decode("utf-8-sig")
        self.assertIn("amina@example.com", body)
        self.assertIn("subscription_status", body)
