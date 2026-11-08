"""Payment orchestration: start, verify, settle, manual capture."""
import logging
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from audit.utils import log_action
from subscriptions.models import Subscription

from . import paystack
from .models import Payment

logger = logging.getLogger(__name__)


def new_reference() -> str:
    return f"SMS-{uuid.uuid4().hex[:18].upper()}"


def start_payment(*, subscriber, plan, actor=None, request=None) -> tuple[Payment, str]:
    """Create a pending payment and ask Paystack for its checkout URL."""
    payment = Payment.objects.create(
        reference=new_reference(),
        subscriber=subscriber,
        plan=plan,
        amount=plan.price,
        currency=settings.PAYSTACK_CURRENCY,
        status=Payment.Status.PENDING,
        channel=Payment.Channel.PAYSTACK,
        created_by=actor,
    )
    data = paystack.initialize(
        amount=payment.amount,
        email=subscriber.email,
        reference=payment.reference,
        callback_url=settings.PAYSTACK_CALLBACK_URL,
        metadata={"plan": plan.slug, "subscriber_id": subscriber.pk},
    )
    payment.gateway_data = data
    payment.save(update_fields=["gateway_data", "updated_at"])
    log_action(
        request=request,
        actor=actor,
        action="payment.initialize",
        entity_type="payment",
        entity_id=payment.pk,
        message=f"{subscriber.full_name} started a {plan.name} payment "
        f"({payment.reference})",
    )
    return payment, data.get("authorization_url") or f"/payments/{payment.reference}/"


@transaction.atomic
def settle_payment(payment: Payment, *, success: bool, source: str, detail: str = "") -> Payment:
    """Idempotently mark a payment successful/failed and activate access."""
    if payment.status == Payment.Status.SUCCESS:
        return payment  # already settled (webhook + callback both fired)

    payment.status = (
        Payment.Status.SUCCESS if success else Payment.Status.FAILED
    )
    if success:
        payment.paid_at = timezone.now()
        subscription = Subscription.activate_for(
            payment.subscriber,
            payment.plan,
            source=payment.channel,
        )
        payment.subscription = subscription
    payment.gateway_response = detail or payment.gateway_response
    payment.save(
        update_fields=["status", "paid_at", "subscription", "gateway_response", "updated_at"]
    )

    log_action(
        actor=payment.created_by,
        action="payment.success" if success else "payment.failed",
        entity_type="payment",
        entity_id=payment.pk,
        message=(
            f"Payment {payment.reference} confirmed ({payment.amount_label}) "
            f"for {payment.subscriber.full_name} via {source}"
            if success
            else f"Payment {payment.reference} failed ({source}): {detail}"
        ),
    )
    return payment


def verify_and_settle(payment: Payment, *, source: str = "callback") -> Payment:
    """Ask Paystack for the transaction state, then settle accordingly."""
    if payment.status == Payment.Status.SUCCESS:
        return payment

    if paystack.is_simulated():
        # The local simulator decides the outcome itself.
        return payment

    try:
        body = paystack.verify(payment.reference)
    except paystack.PayStackError as exc:
        logger.warning("Verification error for %s: %s", payment.reference, exc)
        raise

    data = body.get("data") or {}
    success = data.get("status") == "success"
    detail = str(data.get("gateway_response") or data.get("message") or "")
    return settle_payment(
        payment,
        success=success,
        source=source,
        detail=detail,
    )


def record_manual_payment(
    *, subscriber, plan, amount=None, actor=None, request=None, note: str = ""
) -> Payment:
    """Staff records an offline payment (cash / M-Pesa till) and confirms it."""
    with transaction.atomic():
        payment = Payment.objects.create(
            reference=new_reference(),
            subscriber=subscriber,
            plan=plan,
            amount=amount if amount is not None else plan.price,
            currency=settings.PAYSTACK_CURRENCY,
            status=Payment.Status.PENDING,
            channel=Payment.Channel.MANUAL,
            created_by=actor,
            gateway_response=note or "Recorded and verified by support staff",
        )
        payment = settle_payment(
            payment,
            success=True,
            source="manual (staff verified)",
            detail=note or "Recorded and verified by support staff",
        )
    log_action(
        request=request,
        actor=actor,
        action="payment.manual",
        entity_type="payment",
        entity_id=payment.pk,
        message=(
            f"{actor.display_name if actor else 'Staff'} recorded a manual payment "
            f"of {payment.amount_label} for {subscriber.full_name} ({plan.name})"
        ),
    )
    return payment
