"""Payment screens: plan cards, checkout hand-off, callback, webhook,
simulated checkout, receipts and the transaction history."""
import json
import logging

from django.contrib import messages
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from subscriptions.models import Plan, Subscriber

from . import paystack
from .models import Payment
from .services import settle_payment, start_payment, verify_and_settle

logger = logging.getLogger(__name__)


def _resolve_subscriber(request, explicit_pk=None):
    """Staff can pay or record on behalf of a subscriber (?subscriber=<pk>)."""
    if explicit_pk:
        return get_object_or_404(Subscriber, pk=explicit_pk)
    if request.user.is_subscriber_role:
        subscriber = Subscriber.objects.filter(user=request.user).first()
        if subscriber is None and request.user.email:
            subscriber = Subscriber.objects.filter(email__iexact=request.user.email).first()
        return subscriber
    return None


# ----------------------------------------------------------------- plans
@login_required
def plan_list(request):
    plans = Plan.objects.filter(is_active=True)
    subscriber = _resolve_subscriber(request, request.GET.get("subscriber"))
    return render(
        request,
        "payments/plan_list.html",
        {
            "page_title": "Subscription plans",
            "nav": "plans",
            "plans": plans,
            "subscriber": subscriber,
            "simulated": paystack.is_simulated(),
        },
    )


@login_required
@require_POST
def plan_pay(request, pk):
    plan = get_object_or_404(Plan, pk=pk, is_active=True)
    subscriber = _resolve_subscriber(request, request.POST.get("subscriber"))
    if subscriber is None:
        messages.error(
            request,
            "No subscriber record is linked to you yet - ask support to add your details.",
        )
        return redirect(
            "dashboard_subscriber"
            if request.user.is_subscriber_role
            else "support_portal"
        )

    try:
        payment, authorization_url = start_payment(
            subscriber=subscriber,
            plan=plan,
            actor=request.user,
            request=request,
        )
    except paystack.PayStackError as exc:
        messages.error(request, f"Could not start the payment: {exc}")
        return redirect("plan_list")

    messages.info(request, f"{plan.name} - {plan.price_label}. Reference {payment.reference}")
    return redirect(authorization_url)


# ------------------------------------------------------------- checkout
@require_GET
def payment_callback(request):
    """Where Paystack sends the buyer after checkout (?reference=...)."""
    reference = (request.GET.get("reference") or "").strip()
    if not reference:
        return HttpResponseBadRequest("Missing reference.")
    payment = Payment.objects.filter(reference=reference).first()
    if payment is None:
        return HttpResponseBadRequest("Unknown reference.")

    if paystack.is_simulated():
        return redirect("payment_simulate", reference=reference)

    try:
        verify_and_settle(payment, source="paystack callback")
    except paystack.PayStackError as exc:
        messages.warning(request, f"Verification is delayed: {exc}")
    return redirect("payment_result", reference=reference)


@csrf_exempt
@require_POST
def payment_webhook(request):
    """Paystack server-to-server webhook, authenticated by HMAC signature."""
    signature = request.headers.get("x-paystack-signature")
    if not paystack.webhook_signature_valid(request.body, signature):
        logger.warning("Webhook rejected: missing or invalid signature")
        return HttpResponseBadRequest("Invalid signature")

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return HttpResponseBadRequest("Invalid payload")

    event = payload.get("event", "")
    data = payload.get("data") or {}
    reference = data.get("reference")
    if not reference:
        return HttpResponseBadRequest("No reference")

    payment = Payment.objects.filter(reference=reference).first()
    if payment is None:
        logger.info("Webhook for unknown reference %s", reference)
        return HttpResponseBadRequest("Unknown reference")

    if event in {"charge.success", "subscription.create"}:
        settle_payment(
            payment,
            success=True,
            source="paystack webhook",
            detail=str(data.get("gateway_response") or "Confirmed by webhook"),
        )
    elif event in {"charge.failed", "charge.abandoned"}:
        settle_payment(
            payment,
            success=False,
            source="paystack webhook",
            detail=str(data.get("gateway_response") or "Failed at gateway"),
        )
    else:
        logger.info("Ignoring webhook event %s", event)
    return HttpResponse("OK")


# ------------------------------------------------- simulated checkout
@login_required
@require_GET
def payment_simulate(request, reference):
    """Offline stand-in for the hosted Paystack checkout page."""
    payment = get_object_or_404(Payment, reference=reference)
    return render(
        request,
        "payments/simulated_checkout.html",
        {
            "page_title": "Checkout",
            "payment": payment,
            "public_key": settings.PAYSTACK_PUBLIC_KEY,
            "paystack_live": not paystack.is_simulated(),
        },
    )


@login_required
@require_POST
def payment_simulate_decision(request, reference):
    payment = get_object_or_404(Payment, reference=reference)
    decision = request.POST.get("decision", "success")
    settle_payment(
        payment,
        success=decision == "success",
        source="simulated checkout",
        detail="Simulated card payment approved"
        if decision == "success"
        else "Simulated card payment declined",
    )
    return redirect("payment_result", reference=reference)


# ------------------------------------------------------------- receipt
@login_required
def payment_result(request, reference):
    payment = get_object_or_404(Payment, reference=reference)
    if request.user.is_subscriber_role and (
        payment.subscriber.user_id != request.user.pk
    ):
        return redirect("dashboard_subscriber")
    return render(
        request,
        "payments/payment_result.html",
        {
            "page_title": f"Payment {payment.reference}",
            "nav": "plans",
            "payment": payment,
            "simulated": paystack.is_simulated(),
        },
    )


# --------------------------------------------------------- transactions
@login_required
def transaction_list(request):
    if request.user.is_subscriber_role:
        subscriber = _resolve_subscriber(request)
        payments = (
            Payment.objects.filter(subscriber=subscriber)
            if subscriber
            else Payment.objects.none()
        )
    else:
        payments = Payment.objects.all()

    status = request.GET.get("status", "")
    query = (request.GET.get("q") or "").strip()
    if status in Payment.Status.values:
        payments = payments.filter(status=status)
    if query:
        payments = payments.filter(
            Q(reference__icontains=query)
            | Q(subscriber__first_name__icontains=query)
            | Q(subscriber__last_name__icontains=query)
            | Q(subscriber__email__icontains=query)
        )

    return render(
        request,
        "payments/transactions.html",
        {
            "page_title": "Transactions",
            "nav": "transactions",
            "payments": payments.select_related("subscriber", "plan")[:300],
            "q": query,
            "status_filter": status,
            "statuses": Payment.Status.choices,
            "total_amount": payments.filter(status=Payment.Status.SUCCESS).count(),
        },
    )
