"""Subscriber management screens (list, add, detail, edit, deactivate)."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from audit.utils import describe_changes, log_action
from payments.models import Payment

from .forms import SubscriberForm, SubscriberUpdateForm
from .models import Subscriber


def _staff_or_admin(request):
    return request.user.is_admin_role or request.user.is_staff_role


@login_required
def subscriber_list(request):
    if not _staff_or_admin(request):
        messages.error(request, "Only staff can manage subscriber records.")
        return redirect(request.user.dashboard_url)

    query = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").strip()
    subscribers = Subscriber.objects.select_related("user").prefetch_related(
        "subscriptions"
    )
    if query:
        subscribers = subscribers.filter(
            Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(email__icontains=query)
            | Q(phone__icontains=query.replace(" ", ""))
        )
    if status in Subscriber.Status.values:
        subscribers = subscribers.filter(status=status)

    context = {
        "page_title": "Subscribers",
        "nav": "subscribers",
        "subscribers": subscribers,
        "q": query,
        "status_filter": status,
        "total": Subscriber.objects.count(),
        "statuses": Subscriber.Status.choices,
    }
    return render(request, "subscriptions/subscriber_list.html", context)


@login_required
def subscriber_add(request):
    if not _staff_or_admin(request):
        return redirect(request.user.dashboard_url)

    if request.method == "POST":
        form = SubscriberForm(request.POST)
        if form.is_valid():
            subscriber = form.save()
            log_action(
                request=request,
                action="subscriber.create",
                entity_type="subscriber",
                entity_id=subscriber.pk,
                message=(
                    f"{request.user.display_name} created subscriber "
                    f"#{subscriber.pk} {subscriber.full_name} ({subscriber.email})"
                ),
            )
            if getattr(form, "generated_password", None):
                messages.warning(
                    request,
                    f"Login created for {subscriber.email} - temporary password: "
                    f"{form.generated_password}",
                )
            messages.success(request, f"{subscriber.full_name} added.")
            return redirect("subscriber_detail", pk=subscriber.pk)
    else:
        form = SubscriberForm()

    return render(
        request,
        "subscriptions/subscriber_form.html",
        {
            "page_title": "Add subscriber",
            "nav": "subscribers",
            "form": form,
            "mode": "add",
        },
    )


@login_required
def subscriber_detail(request, pk):
    if not _staff_or_admin(request):
        return redirect(request.user.dashboard_url)

    subscriber = get_object_or_404(Subscriber, pk=pk)
    context = {
        "page_title": subscriber.full_name,
        "nav": "subscribers",
        "subscriber": subscriber,
        "subscriptions": subscriber.subscriptions.select_related("plan")[:20],
        "payments": subscriber.payments.select_related("plan")[:20],
        "audit_entries": _audit_for(subscriber)[:15],
        "plans": None,
    }
    return render(request, "subscriptions/subscriber_detail.html", context)


def _audit_for(subscriber):
    from audit.models import AuditLog

    return AuditLog.objects.filter(
        Q(entity_type="subscriber", entity_id=str(subscriber.pk))
        | Q(entity_type="payment", entity_id__in=[str(p.pk) for p in subscriber.payments.all()])
    ).select_related("actor")


@login_required
def subscriber_edit(request, pk):
    if not _staff_or_admin(request):
        return redirect(request.user.dashboard_url)

    subscriber = get_object_or_404(Subscriber, pk=pk)
    # captured before validation: ModelForm mutates the instance in place
    before = {
        "email": subscriber.email,
        "phone": subscriber.phone,
        "address": subscriber.address,
        "status": subscriber.status,
    }
    if request.method == "POST":
        form = SubscriberUpdateForm(request.POST, instance=subscriber)
        if form.is_valid():
            subscriber = form.save()
            changes = describe_changes(
                before, subscriber, ["email", "phone", "address", "status"]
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
            messages.success(request, "Record updated and written to the audit trail.")
            return redirect("subscriber_detail", pk=subscriber.pk)
    else:
        form = SubscriberUpdateForm(instance=subscriber)

    return render(
        request,
        "subscriptions/subscriber_form.html",
        {
            "page_title": f"Edit {subscriber.full_name}",
            "nav": "subscribers",
            "form": form,
            "mode": "edit",
            "subscriber": subscriber,
        },
    )


@login_required
@require_POST
def subscriber_deactivate(request, pk):
    if not _staff_or_admin(request):
        return redirect(request.user.dashboard_url)

    subscriber = get_object_or_404(Subscriber, pk=pk)
    subscriber.status = (
        Subscriber.Status.INACTIVE
        if subscriber.status == Subscriber.Status.ACTIVE
        else Subscriber.Status.ACTIVE
    )
    subscriber.save(update_fields=["status", "updated_at"])
    log_action(
        request=request,
        action="subscriber.status",
        entity_type="subscriber",
        entity_id=subscriber.pk,
        message=(
            f"{request.user.display_name} set #{subscriber.pk} "
            f"{subscriber.full_name} to {subscriber.display_status}"
        ),
    )
    messages.success(request, f"{subscriber.full_name} is now {subscriber.display_status}.")
    return redirect(request.META.get("HTTP_REFERER") or reverse("subscriber_list"))
