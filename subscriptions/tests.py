"""Duplicate prevention, phone/e-mail normalisation, access extension,
and the expiry reminder mailer."""
from datetime import timedelta

from django.core import mail
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from .forms import SubscriberForm, SubscriberUpdateForm
from .models import Plan, Subscriber, Subscription, normalize_email, normalize_phone


class NormalisationTests(TestCase):
    def test_email_is_lowercased(self):
        self.assertEqual(normalize_email("  Amina.Wanjiku@Example.com "), "amina.wanjiku@example.com")

    def test_phone_formats_match(self):
        self.assertEqual(normalize_phone("0712 345 678"), "+254712345678")
        self.assertEqual(normalize_phone("+254 712 345 678"), "+254712345678")
        self.assertEqual(normalize_phone("712345678"), "+254712345678")
        self.assertEqual(normalize_phone(""), "")


class DuplicateDetectionTests(TestCase):
    def setUp(self):
        self.existing = Subscriber.objects.create(
            first_name="Amina",
            last_name="Wanjiku",
            email="amina@example.com",
            phone="0712345678",
        )

    def test_form_rejects_same_email_different_case(self):
        form = SubscriberForm(
            data={
                "first_name": "Amina",
                "last_name": "Wanjiku",
                "email": "AMINA@EXAMPLE.COM",
                "phone": "0799999999",
                "address": "",
                "notes": "",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)
        self.assertIn("already exists", form.errors["email"][0])

    def test_form_rejects_same_phone_in_another_format(self):
        form = SubscriberForm(
            data={
                "first_name": "Someone",
                "last_name": "Else",
                "email": "other@example.com",
                "phone": "+254 712 345 678",
                "address": "",
                "notes": "",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("phone", form.errors)

    def test_editing_the_same_record_is_not_a_conflict(self):
        form = SubscriberUpdateForm(
            data={
                "first_name": "Amina",
                "last_name": "Wanjiku",
                "email": self.existing.email,
                "phone": self.existing.phone,
                "address": "Nairobi",
                "notes": "",
                "status": Subscriber.Status.ACTIVE,
            },
            instance=self.existing,
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_database_rejects_duplicate_email_even_bypassing_forms(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Subscriber.objects.create(
                    first_name="Twin",
                    last_name="Record",
                    email="AMINA@example.com",
                    phone="0755555555",
                )

    def test_find_duplicates_returns_matching_record(self):
        clashes = Subscriber.find_duplicates(
            email="amina@example.com", phone="0712345678"
        )
        self.assertEqual([c.pk for c in clashes], [self.existing.pk])
        self.assertEqual(Subscriber.find_duplicates(email="nobody@example.com"), [])


class SubscriptionActivationTests(TestCase):
    def setUp(self):
        self.plan = Plan.objects.create(
            name="Monthly", slug="monthly", price=1000, duration_days=30
        )
        self.subscriber = Subscriber.objects.create(
            first_name="Brian", last_name="Otieno", email="brian@example.com"
        )

    def test_first_payment_creates_access_from_today(self):
        today = timezone.localdate()
        subscription = Subscription.activate_for(self.subscriber, self.plan)
        self.assertEqual(subscription.status, Subscription.Status.ACTIVE)
        self.assertEqual(subscription.start_date, today)
        self.assertEqual(subscription.end_date, today + timedelta(days=30))

    def test_renewal_extends_from_the_current_expiry(self):
        first = Subscription.activate_for(self.subscriber, self.plan)
        expected_end = first.end_date + timedelta(days=30)
        second = Subscription.activate_for(self.subscriber, self.plan)
        self.assertEqual(second.pk, first.pk)
        self.assertEqual(second.end_date, expected_end)
        self.assertEqual(self.subscriber.subscriptions.count(), 1)

    def test_expired_record_gets_a_fresh_period(self):
        Subscription.objects.create(
            subscriber=self.subscriber,
            plan=self.plan,
            start_date=timezone.localdate() - timedelta(days=60),
            end_date=timezone.localdate() - timedelta(days=30),
            status=Subscription.Status.EXPIRED,
        )
        subscription = Subscription.activate_for(self.subscriber, self.plan)
        self.assertEqual(
            subscription.start_date, timezone.localdate()
        )
        self.assertEqual(self.subscriber.subscriptions.filter(status="active").count(), 1)


class ExpiryReminderTests(TestCase):
    """manage.py remind_expiring - one e-mail per subscription per day."""

    def setUp(self):
        self.plan = Plan.objects.create(
            name="Monthly", slug="monthly", price=1200, duration_days=30
        )
        self.subscriber = Subscriber.objects.create(
            first_name="Amina",
            last_name="Wanjiku",
            email="amina@example.com",
        )
        self.subscription = Subscription.objects.create(
            subscriber=self.subscriber,
            plan=self.plan,
            start_date=timezone.localdate() - timedelta(days=27),
            end_date=timezone.localdate() + timedelta(days=3),
            status=Subscription.Status.ACTIVE,
        )

    def test_sends_a_reminder_for_a_subscription_about_to_end(self):
        call_command("remind_expiring", days=7)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("amina@example.com", mail.outbox[0].to)
        self.assertIn("ends", mail.outbox[0].subject)

    def test_a_second_run_the_same_day_sends_nothing(self):
        call_command("remind_expiring", days=7)
        call_command("remind_expiring", days=7)
        self.assertEqual(len(mail.outbox), 1)

    def test_expired_and_distant_subscriptions_are_left_alone(self):
        Subscription.objects.filter(pk=self.subscription.pk).update(
            status=Subscription.Status.EXPIRED
        )
        call_command("remind_expiring", days=7)
        self.assertEqual(len(mail.outbox), 0)

    def test_dry_run_reports_without_sending(self):
        call_command("remind_expiring", days=7, dry_run=True)
        self.assertEqual(len(mail.outbox), 0)
