"""Management reports: a period summary plus CSV exports of the register
and the transaction book. Staff-only, like the rest of the support desk.
"""
import csv
from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from audit.models import AuditLog
from payments.models import Payment
from subscriptions.models import Subscriber, Subscription

from .models import Complaint
from .views import _staff_or_admin

DEFAULT_WINDOW_DAYS = 30


def _parse(raw: str, fallback: date) -> date:
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        return fallback


def _period(request):
    """The requested ``from``/``to`` window, defaulting to the last 30 days
    and corrected when it arrives inverted."""
    today = timezone.localdate()
    start = _parse(request.GET.get("from", ""), today - timedelta(days=DEFAULT_WINDOW_DAYS))
    end = _parse(request.GET.get("to", ""), today)
    if end < start:
        start, end = end, start
    return start, end


def _guard(request):
    if not _staff_or_admin(request):
        messages.error(request, "Reports are for staff and administrators.")
        return False
    return True


def _payments_in(start: date, end: date):
    """Successful money in the window - dated by when it was paid, falling
    back to when it was raised for records that never completed."""
    return Payment.objects.filter(
        Q(paid_at__date__range=(start, end)) | Q(paid_at__isnull=True, created_at__date__range=(start, end))
    ).select_related("subscriber", "plan")


# ------------------------------------------------------------------ views
@login_required
def reports_index(request):
    if not _guard(request):
        return redirect(request.user.dashboard_url)

    start, end = _period(request)
    today = timezone.localdate()
    paid = _payments_in(start, end)
    successful = paid.filter(status=Payment.Status.SUCCESS)
    channel_labels = dict(Payment.Channel.choices)

    by_plan = (
        successful.values("plan__name")
        .annotate(revenue=Sum("amount"), count=Count("id"))
        .order_by("-revenue")
    )
    by_channel = [
        {**row, "label": channel_labels.get(row["channel"], row["channel"])}
        for row in successful.values("channel")
        .annotate(revenue=Sum("amount"), count=Count("id"))
        .order_by("-revenue")
    ]

    context = {
        "page_title": "Reports",
        "nav": "reports",
        "start": start,
        "end": end,
        "summary": {
            "revenue": successful.aggregate(t=Sum("amount"))["t"] or 0,
            "transactions": successful.count(),
            "pending": paid.filter(status=Payment.Status.PENDING).count(),
            "failed": paid.filter(status__in=[Payment.Status.FAILED, Payment.Status.ABANDONED]).count(),
            "new_subscribers": Subscriber.objects.filter(
                created_at__date__range=(start, end)
            ).count(),
            "active_subscriptions": Subscription.objects.filter(
                status=Subscription.Status.ACTIVE, end_date__gte=today
            ).count(),
            "expiring_soon": Subscription.objects.filter(
                status=Subscription.Status.ACTIVE,
                end_date__gte=today,
                end_date__lte=today + timedelta(days=7),
            ).count(),
            "open_complaints": Complaint.objects.filter(
                status__in=[Complaint.Status.OPEN, Complaint.Status.IN_PROGRESS]
            ).count(),
        },
        "by_plan": by_plan,
        "by_channel": by_channel,
        "recent_audit": AuditLog.objects.select_related("actor")[:8],
    }
    return render(request, "support/reports.html", context)


@login_required
def export_transactions(request):
    """CSV of everything that happened in the window, one row per payment."""
    if not _guard(request):
        return redirect(request.user.dashboard_url)

    start, end = _period(request)
    rows = _payments_in(start, end).order_by("-created_at")

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="transactions-{start}-to-{end}.csv"'
    )
    response.write("\ufeff")  # opens cleanly in Excel
    writer = csv.writer(response)
    writer.writerow(
        [
            "reference",
            "reader",
            "email",
            "plan",
            "amount",
            "currency",
            "status",
            "channel",
            "paid_at",
            "created_at",
        ]
    )
    for payment in rows.iterator():
        writer.writerow(
            [
                payment.reference,
                payment.subscriber.full_name,
                payment.subscriber.email,
                payment.plan.name,
                payment.amount,
                payment.currency,
                payment.status_label,
                payment.get_channel_display(),
                payment.paid_at.isoformat(sep=" ") if payment.paid_at else "",
                payment.created_at.isoformat(sep=" "),
            ]
        )
    return response


@login_required
def export_subscribers(request):
    """CSV of the whole register - the duplicate check starts on paper."""
    if not _guard(request):
        return redirect(request.user.dashboard_url)

    today = timezone.localdate()
    rows = Subscriber.objects.select_related("user").order_by("last_name", "first_name")

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="subscribers.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(
        [
            "id",
            "first_name",
            "last_name",
            "email",
            "phone",
            "record_status",
            "subscription_status",
            "current_plan",
            "expires",
            "has_login",
            "created_at",
        ]
    )
    for subscriber in rows.iterator():
        current = subscriber.current_subscription
        writer.writerow(
            [
                subscriber.pk,
                subscriber.first_name,
                subscriber.last_name,
                subscriber.email,
                subscriber.phone or "",
                subscriber.display_status,
                subscriber.subscription_status_label,
                current.plan.name if current else "",
                current.end_date.isoformat() if current else "",
                "yes" if subscriber.user_id else "no",
                subscriber.created_at.isoformat(sep=" "),
            ]
        )
    return response
