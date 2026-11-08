"""End-to-end payment lifecycle: checkout, verification, webhook, audit."""
import hashlib
import hmac
import json
from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from subscriptions.models import Plan, Subscriber, Subscription

from .models import Payment


def sign(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()


@override_settings(PAYSTACK_MODE="sim")
class SimulatedCheckoutTests(TestCase):
    def setUp(self):
        self.plan = Plan.objects.create(
            name="Monthly Digital",
            slug="monthly-digital",
            price=1200,
            duration_days=30,
        )
        self.subscriber = Subscriber.objects.create(
            first_name="Amina",
            last_name="Wanjiku",
            email="amina@example.com",
            phone="+254712345678",
        )
        from accounts.models import User

        self.user = User.objects.create_user(
            username="amina", email="amina@example.com", password="SecretPass123!"
        )
        self.subscriber.user = self.user
        self.subscriber.save(update_fields=["user"])
        self.client.force_login(self.user)

    def _start_payment(self):
        response = self.client.post(reverse("plan_pay", args=[self.plan.pk]))
        payment = Payment.objects.get(subscriber=self.subscriber)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"], reverse("payment_simulate", args=[payment.reference])
        )
        return payment

    def test_approving_checkout_activates_access_and_writes_audit(self):
        payment = self._start_payment()
        self.assertEqual(payment.status, Payment.Status.PENDING)

        self.client.post(
            reverse("payment_simulate_decision", args=[payment.reference]),
            {"decision": "success"},
        )

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCESS)
        self.assertIsNotNone(payment.paid_at)

        subscription = Subscription.objects.get(subscriber=self.subscriber)
        self.assertEqual(subscription.status, Subscription.Status.ACTIVE)
        self.assertEqual(subscription.plan, self.plan)
        self.assertTrue(subscription.end_date > timezone.localdate())
        self.assertEqual(
            subscription.end_date, timezone.localdate() + timedelta(days=30)
        )
        self.assertEqual(payment.subscription, subscription)

        self.assertTrue(
            AuditLog.objects.filter(action="payment.success").exists()
        )

    def test_declining_checkout_leaves_no_access(self):
        payment = self._start_payment()
        self.client.post(
            reverse("payment_simulate_decision", args=[payment.reference]),
            {"decision": "failure"},
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertFalse(Subscription.objects.exists())
        self.assertTrue(AuditLog.objects.filter(action="payment.failed").exists())

    def test_repeating_approval_does_not_extend_twice(self):
        payment = self._start_payment()
        decision_url = reverse("payment_simulate_decision", args=[payment.reference])
        self.client.post(decision_url, {"decision": "success"})
        first_end = Subscription.objects.get().end_date
        self.client.post(decision_url, {"decision": "success"})
        self.assertEqual(Subscription.objects.get().end_date, first_end)

    def test_callback_routes_to_verification(self):
        payment = self._start_payment()
        response = self.client.get(
            reverse("payment_callback"), {"reference": payment.reference}
        )
        self.assertEqual(
            response["Location"],
            reverse("payment_simulate", args=[payment.reference]),
        )

    def test_callback_rejects_unknown_reference(self):
        response = self.client.get(reverse("payment_callback"), {"reference": "nope"})
        self.assertEqual(response.status_code, 400)

    def test_reader_cannot_open_another_readers_receipt(self):
        payment = self._start_payment()
        from accounts.models import User

        other = User.objects.create_user(
            username="nosy", email="nosy@example.com", password="SecretPass123!"
        )
        self.client.force_login(other)
        response = self.client.get(
            reverse("payment_result", args=[payment.reference])
        )
        self.assertEqual(response.status_code, 302)


@override_settings(PAYSTACK_MODE="sim")
class CheckoutFlowEndToEndTests(TestCase):
    """Walk the plan-pay flow page by page, the way a browser does it.

    ``SimulatedCheckoutTests`` exercises the views in isolation; this class
    asserts every rendered page in the sequence a reader actually sees.
    """

    def setUp(self):
        self.plan = Plan.objects.create(
            name="Weekly Digital", slug="weekly-digital", price=250, duration_days=7
        )
        self.subscriber = Subscriber.objects.create(
            first_name="Amina",
            last_name="Wanjiku",
            email="amina@example.com",
            phone="+254712345678",
        )
        from accounts.models import User

        self.user = User.objects.create_user(
            username="amina", email="amina@example.com", password="SecretPass123!"
        )
        self.subscriber.user = self.user
        self.subscriber.save(update_fields=["user"])
        self.client.force_login(self.user)

    def test_plan_list_offers_the_linked_reader_a_pay_button(self):
        page = self.client.get(reverse("plan_list"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, self.plan.name)
        self.assertContains(
            page, 'action="%s"' % reverse("plan_pay", args=[self.plan.pk])
        )

    def test_full_flow_reaches_the_receipt_and_activates_access(self):
        # 1. plan catalogue -> checkout
        start = self.client.post(
            reverse("plan_pay", args=[self.plan.pk]),
            {"subscriber": self.subscriber.pk},
        )
        payment = Payment.objects.get(subscriber=self.subscriber)
        self.assertRedirects(start, reverse("payment_simulate", args=[payment.reference]))
        self.assertEqual(payment.status, Payment.Status.PENDING)

        # 2. the checkout stand-in renders both decisions
        checkout = self.client.get(
            reverse("payment_simulate", args=[payment.reference])
        )
        self.assertEqual(checkout.status_code, 200)
        self.assertContains(checkout, "Approve payment")
        self.assertContains(checkout, "Decline payment")

        # 3. approving lands on the receipt
        decided = self.client.post(
            reverse("payment_simulate_decision", args=[payment.reference]),
            {"decision": "success"},
        )
        self.assertRedirects(
            decided, reverse("payment_result", args=[payment.reference])
        )

        # 4. the receipt reports the settled payment
        receipt = self.client.get(
            reverse("payment_result", args=[payment.reference])
        )
        self.assertEqual(receipt.status_code, 200)
        self.assertContains(receipt, payment.reference)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCESS)
        self.assertContains(receipt, payment.status_label)

        # 5. access is active for exactly one plan period, and audited
        subscription = Subscription.objects.get(subscriber=self.subscriber)
        self.assertEqual(subscription.status, Subscription.Status.ACTIVE)
        self.assertEqual(subscription.plan, self.plan)
        self.assertEqual(
            subscription.end_date, timezone.localdate() + timedelta(days=7)
        )
        self.assertEqual(payment.subscription, subscription)
        self.assertTrue(
            AuditLog.objects.filter(action="payment.success").exists()
        )

    def test_second_checkout_renews_from_the_current_expiry(self):
        self.client.post(reverse("plan_pay", args=[self.plan.pk]))
        first_payment = Payment.objects.latest("id")
        self.client.post(
            reverse("payment_simulate_decision", args=[first_payment.reference]),
            {"decision": "success"},
        )
        first_end = Subscription.objects.get(subscriber=self.subscriber).end_date

        # buy the same plan again straight from the catalogue
        self.client.post(reverse("plan_pay", args=[self.plan.pk]))
        second_payment = Payment.objects.latest("id")
        self.assertNotEqual(first_payment.reference, second_payment.reference)
        self.client.post(
            reverse("payment_simulate_decision", args=[second_payment.reference]),
            {"decision": "success"},
        )

        renewed = Subscription.objects.get(subscriber=self.subscriber)
        self.assertEqual(renewed.end_date, first_end + timedelta(days=7))
        self.assertEqual(self.subscriber.subscriptions.count(), 1)
        self.assertEqual(Payment.objects.filter(status="success").count(), 2)


@override_settings(PAYSTACK_SECRET_KEY="sk_test_abc123", PAYSTACK_MODE="live")
class WebhookTests(TestCase):
    def setUp(self):
        self.plan = Plan.objects.create(
            name="Weekly", slug="weekly", price=250, duration_days=7
        )
        self.subscriber = Subscriber.objects.create(
            first_name="Brian", last_name="Otieno", email="brian@example.com"
        )
        self.payment = Payment.objects.create(
            reference="SMS-WEBHOOKTEST01",
            subscriber=self.subscriber,
            plan=self.plan,
            amount=self.plan.price,
            status=Payment.Status.PENDING,
        )
        self.url = reverse("payment_webhook")

    def _body(self, event="charge.success"):
        return json.dumps(
            {
                "event": event,
                "data": {"reference": self.payment.reference, "gateway_response": "Approved"},
            }
        ).encode()

    def test_valid_signature_settles_the_payment(self):
        body = self._body()
        response = self.client.post(
            self.url,
            data=body,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE=sign(body, "sk_test_abc123"),
        )
        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.SUCCESS)
        self.assertTrue(Subscription.objects.filter(status="active").exists())

    def test_missing_or_wrong_signature_is_rejected(self):
        body = self._body()
        response = self.client.post(
            self.url,
            data=body,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE="deadbeef",
        )
        self.assertEqual(response.status_code, 400)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.PENDING)

        response = self.client.post(self.url, data=body, content_type="application/json")
        self.assertEqual(response.status_code, 400)

    def test_replayed_webhook_does_not_double_extend(self):
        body = self._body()
        headers = {"HTTP_X_PAYSTACK_SIGNATURE": sign(body, "sk_test_abc123")}
        self.client.post(self.url, data=body, content_type="application/json", **headers)
        end_after_first = Subscription.objects.get().end_date
        self.client.post(self.url, data=body, content_type="application/json", **headers)
        self.assertEqual(Subscription.objects.get().end_date, end_after_first)

    def test_failed_event_marks_the_payment_failed(self):
        body = self._body(event="charge.failed")
        response = self.client.post(
            self.url,
            data=body,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE=sign(body, "sk_test_abc123"),
        )
        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.FAILED)
