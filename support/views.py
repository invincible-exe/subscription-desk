"""Staff / customer support portal: find a reader, correct their record
and capture offline payments (the Record Update Flow from Table 2.1),
plus the complaint desk where readers report problems and staff answer.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.utils import describe_changes, log_action
from payments.models import Payment
from payments.services import record_manual_payment
from subscriptions.forms import SubscriberUpdateForm
from subscriptions.models import Subscriber

from .forms import (
    ComplaintForm,
    ComplaintReplyForm,
    ComplaintStatusForm,
    ManualPaymentForm,
    SupportSearchForm,
)
from .models import Complaint, ComplaintMessage


def _staff_or_admin(request):
    return request.user.is_admin_role or request.user.is_staff_role


def _guard(request):
    if not _staff_or_admin(request):
        messages.error(request, "The support portal is for staff only.")
        return False
    return True


@login_required
def support_portal(request):
    if not _guard(request):
        return redirect(request.user.dashboard_url)

    query = (request.GET.get("q") or "").strip()
    results = Subscriber.objects.none()
    if query:
        results = Subscriber.objects.filter(
            Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(email__icontains=query)
            | Q(phone__icontains=query.replace(" ", ""))
        )[:50]

    return render(
        request,
        "support/portal.html",
        {
            "page_title": "Support portal",
            "nav": "support",
            "form": SupportSearchForm(initial={"q": query}),
            "query": query,
            "results": results.select_related("user"),
            "pending_payments": Payment.objects.filter(
                status=Payment.Status.PENDING
            ).select_related("subscriber", "plan")[:10],
        },
    )


@login_required
def support_record(request, pk):
    """The record-update screen: edit details and capture a payment."""
    if not _guard(request):
        return redirect(request.user.dashboard_url)

    subscriber = get_object_or_404(Subscriber, pk=pk)
    return render(
        request,
        "support/record.html",
        {
            "page_title": f"Update {subscriber.full_name}",
            "nav": "support",
            "subscriber": subscriber,
            "form": SubscriberUpdateForm(instance=subscriber),
            "payment_form": ManualPaymentForm(),
            "subscriptions": subscriber.subscriptions.select_related("plan")[:10],
            "payments": subscriber.payments.select_related("plan")[:10],
            "audit_entries": _audit_for(subscriber),
        },
    )


@login_required
@require_POST
def support_record_update(request, pk):
    """Record Update Flow: input -> conflict check -> write -> audit."""
    if not _guard(request):
        return redirect(request.user.dashboard_url)

    subscriber = get_object_or_404(Subscriber, pk=pk)
    # captured before validation: ModelForm mutates the instance in place
    before = {
        "email": subscriber.email,
        "phone": subscriber.phone,
        "address": subscriber.address,
        "status": subscriber.status,
        "notes": subscriber.notes,
    }
    form = SubscriberUpdateForm(request.POST, instance=subscriber)
    if form.is_valid():
        subscriber = form.save()
        changes = describe_changes(
            before, subscriber, ["email", "phone", "address", "status", "notes"]
        )
        log_action(
            request=request,
            action="subscriber.update",
            entity_type="subscriber",
            entity_id=subscriber.pk,
            message=(
                f"{request.user.display_name} updated #{subscriber.pk} "
                f"{subscriber.full_name}"
                + (f": {changes}" if changes else " (no field changes)")
            ),
        )
        messages.success(request, "Details written to the record and audit trail.")
        return redirect("support_record", pk=pk)

    messages.error(request, "Fix the highlighted fields - the record was not changed.")
    return render(
        request,
        "support/record.html",
        {
            "page_title": f"Update {subscriber.full_name}",
            "nav": "support",
            "subscriber": subscriber,
            "form": form,
            "payment_form": ManualPaymentForm(),
            "subscriptions": subscriber.subscriptions.select_related("plan")[:10],
            "payments": subscriber.payments.select_related("plan")[:10],
            "audit_entries": _audit_for(subscriber),
        },
    )


@login_required
@require_POST
def support_record_payment(request, pk):
    """Capture an offline payment and extend the reader's access."""
    if not _guard(request):
        return redirect(request.user.dashboard_url)

    subscriber = get_object_or_404(Subscriber, pk=pk)
    form = ManualPaymentForm(request.POST)
    if form.is_valid():
        payment = record_manual_payment(
            subscriber=subscriber,
            plan=form.cleaned_data["plan"],
            amount=form.cleaned_data.get("amount") or None,
            actor=request.user,
            request=request,
            note=" - ".join(
                p
                for p in [
                    f"M-Pesa ref {form.cleaned_data['payment_ref']}"
                    if form.cleaned_data.get("payment_ref")
                    else "",
                    form.cleaned_data.get("note", ""),
                ]
                if p
            ),
        )
        messages.success(
            request,
            f"Payment {payment.reference} recorded and {subscriber.full_name}'s "
            f"access extended.",
        )
        return redirect("support_record", pk=pk)

    messages.error(request, "Payment not recorded - check the form below.")
    return render(
        request,
        "support/record.html",
        {
            "page_title": f"Update {subscriber.full_name}",
            "nav": "support",
            "subscriber": subscriber,
            "form": SubscriberUpdateForm(instance=subscriber),
            "payment_form": form,
            "subscriptions": subscriber.subscriptions.select_related("plan")[:10],
            "payments": subscriber.payments.select_related("plan")[:10],
            "audit_entries": _audit_for(subscriber),
        },
    )


# ------------------------------------------------------------ complaints
def _may_see(request, complaint) -> bool:
    """Staff see every ticket; a reader sees only their own."""
    if _staff_or_admin(request):
        return True
    if complaint.reporter_id == request.user.pk:
        return True
    subscriber = complaint.subscriber
    return bool(subscriber and subscriber.user_id == request.user.pk)


@login_required
def complaint_list(request):
    """Staff get the whole desk with a status filter; readers get theirs."""
    staff = _staff_or_admin(request)
    status = (request.GET.get("status") or "").strip()

    complaints = (
        Complaint.objects.all()
        if staff
        else Complaint.objects.filter(
            Q(reporter=request.user)
            | Q(subscriber__user=request.user)
        )
    ).select_related("reporter", "subscriber", "assigned_to")

    counts = {}
    if staff:
        counts = {
            row["status"]: row["n"]
            for row in Complaint.objects.values("status").annotate(n=Count("id"))
        }
        if status in dict(Complaint.Status.choices):
            complaints = complaints.filter(status=status)
    else:
        status = ""

    total = sum(counts.values())
    status_tabs = [("", "All", total)] + [
        (value, label, counts.get(value, 0)) for value, label in Complaint.Status.choices
    ]

    context = {
        "page_title": "Complaints" if staff else "My complaints",
        "nav": "complaints",
        "complaints": complaints[:200],
        "status": status,
        "counts": counts,
        "status_tabs": status_tabs,
        "statuses": Complaint.Status.choices,
        "staff": staff,
    }
    return render(request, "support/complaints.html", context)


@login_required
def complaint_create(request):
    """A reader raises a ticket about their own record."""
    subscriber = None
    if not _staff_or_admin(request):
        subscriber = Subscriber.objects.filter(user=request.user).first()

    if request.method == "POST":
        form = ComplaintForm(request.POST)
        if form.is_valid():
            complaint = form.save(commit=False)
            complaint.reporter = request.user
            complaint.subscriber = subscriber
            complaint.save()
            log_action(
                request=request,
                action="complaint.create",
                entity_type="complaint",
                entity_id=complaint.pk,
                message=(
                    f"{request.user.display_name} raised {complaint.reference}: "
                    f"{complaint.subject}"
                ),
            )
            messages.success(
                request,
                f"Ticket {complaint.reference} opened. Staff will reply here.",
            )
            return redirect("complaint_detail", pk=complaint.pk)
        messages.error(request, "The ticket was not opened - check the fields below.")
    else:
        form = ComplaintForm()

    return render(
        request,
        "support/complaint_new.html",
        {
            "page_title": "Raise a complaint",
            "nav": "complaints",
            "form": form,
            "subscriber": subscriber,
        },
    )


@login_required
def complaint_detail(request, pk):
    complaint = get_object_or_404(
        Complaint.objects.select_related("reporter", "subscriber", "assigned_to"),
        pk=pk,
    )
    if not _may_see(request, complaint):
        messages.error(request, "That ticket is not on your account.")
        return redirect("complaint_list")

    staff = _staff_or_admin(request)

    if request.method == "POST":
        reply_form = ComplaintReplyForm(request.POST)
        if reply_form.is_valid():
            message = reply_form.save(commit=False)
            message.complaint = complaint
            message.author = request.user
            message.author_label = request.user.display_name
            message.save()

            # First staff reply picks the ticket up and moves it along.
            if staff and complaint.status == Complaint.Status.OPEN:
                complaint.status = Complaint.Status.IN_PROGRESS
                complaint.assigned_to = request.user
                complaint.save(update_fields=["status", "assigned_to", "updated_at"])

            log_action(
                request=request,
                action="complaint.reply",
                entity_type="complaint",
                entity_id=complaint.pk,
                message=(
                    f"{request.user.display_name} replied on "
                    f"{complaint.reference}"
                ),
            )
            messages.success(request, "Reply posted.")
            return redirect("complaint_detail", pk=complaint.pk)
        messages.error(request, "The reply was not posted - it was empty.")
    else:
        reply_form = ComplaintReplyForm()

    return render(
        request,
        "support/complaint_detail.html",
        {
            "page_title": complaint.subject,
            "nav": "complaints",
            "complaint": complaint,
            "thread": complaint.messages.select_related("author"),
            "reply_form": reply_form,
            "status_form": ComplaintStatusForm(instance=complaint) if staff else None,
            "staff": staff,
        },
    )


@login_required
@require_POST
def complaint_status(request, pk):
    """Staff move a ticket through open -> in progress -> resolved."""
    if not _staff_or_admin(request):
        messages.error(request, "Only staff can change a ticket status.")
        return redirect("complaint_list")

    complaint = get_object_or_404(Complaint, pk=pk)
    form = ComplaintStatusForm(request.POST, instance=complaint)
    if form.is_valid():
        before = complaint.get_status_display()
        complaint = form.save()
        if complaint.status in {
            Complaint.Status.RESOLVED,
            Complaint.Status.CLOSED,
        }:
            complaint.resolved_at = complaint.resolved_at or timezone.now()
        else:
            complaint.resolved_at = None
        complaint.save(update_fields=["resolved_at", "updated_at"])
        log_action(
            request=request,
            action="complaint.status",
            entity_type="complaint",
            entity_id=complaint.pk,
            message=(
                f"{request.user.display_name} moved {complaint.reference}: "
                f"{before} -> {complaint.get_status_display()}"
            ),
        )
        messages.success(
            request, f"{complaint.reference} is now {complaint.get_status_display()}."
        )
    else:
        messages.error(request, "That status is not valid.")
    return redirect("complaint_detail", pk=pk)


def _audit_for(subscriber):
    from audit.models import AuditLog

    payment_ids = [str(p.pk) for p in subscriber.payments.all()]
    return AuditLog.objects.filter(
        Q(entity_type="subscriber", entity_id=str(subscriber.pk))
        | Q(entity_type="payment", entity_id__in=payment_ids)
    ).select_related("actor")[:15]
