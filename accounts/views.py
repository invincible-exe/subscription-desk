"""Authentication entry point and the three role dashboards."""
import json
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth.views import LoginView
from django.db.models import Count, Sum
from django.db.models.functions import TruncDate
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.cache import never_cache

from audit.utils import log_action
from payments.models import Payment
from subscriptions.models import Plan, Subscription

from . import throttle
from .decorators import admin_required, any_role_required, staff_required
from .forms import LoginForm, RegisterForm
from .models import Role, User


class RoleLoginView(LoginView):
    """Login card that redirects each role to its own dashboard.

    ``redirect_authenticated_user`` is on: anyone already holding a
    session is bounced straight to their dashboard, so the form can only
    be reached from a signed-out state. Without it a stale cookie made
    every e-mail look like it "worked" - the sign-in attempt itself was
    refused, but the old session still opened every page afterwards.
    """

    authentication_form = LoginForm
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def form_valid(self, form):
        remember = form.cleaned_data.get("remember")
        response = super().form_valid(form)
        # A correct password clears the failure counters for this account.
        throttle.clear(self.request, form.cleaned_data.get("username", ""))
        # Honour "remember me": unchecked = session dies with the browser.
        self.request.session.set_expiry(
            settings.SESSION_COOKIE_AGE if remember else 0
        )
        log_action(
            request=self.request,
            actor=self.request.user,
            action="auth.login",
            entity_type="user",
            entity_id=self.request.user.pk,
            message=f"{self.request.user.display_name} signed in "
            f"({self.request.user.role_label})",
        )
        return response

    def get_success_url(self):
        return self.request.user.dashboard_url

    def form_invalid(self, form):
        """Count the failure towards the IP and account lockouts.

        Attempts made while already locked out are not counted - the window
        is anchored to the first failure, so waiting is always enough.
        """
        username = (self.request.POST.get("username") or "").strip()
        if throttle.lockout_remaining(self.request, username) == 0:
            failures = throttle.record_failure(self.request, username)
            if failures == settings.LOGIN_MAX_FAILURES:
                # Written once, at the moment the lockout starts.
                log_action(
                    request=self.request,
                    actor=None,
                    action="auth.lockout",
                    entity_type="user",
                    entity_id=username,
                    message=(
                        f"Sign-in locked out after {failures} failed attempts "
                        f"for {username or 'an unknown account'} "
                        f"({settings.LOGIN_LOCKOUT_SECONDS // 60} minute hold)"
                    ),
                )
        return super().form_invalid(form)


role_login = csrf_protect(never_cache(RoleLoginView.as_view()))


@csrf_protect
@never_cache
def register(request):
    """Self-service sign-up: creates the reader login, signs them in and
    sends them to the subscriber dashboard to pick a plan."""
    if request.user.is_authenticated:
        return redirect(request.user.dashboard_url)

    if request.method == "POST":
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            auth_login(request, user)
            log_action(
                request=request,
                actor=user,
                action="account.register",
                entity_type="subscriber",
                entity_id=form.subscriber.pk,
                message=f"{user.display_name} created their own account",
            )
            messages.success(
                request,
                "Your account is ready. Choose a package to start reading.",
            )
            return redirect(user.dashboard_url)
    else:
        form = RegisterForm()

    return render(
        request,
        "registration/register.html",
        {"form": form, "page_title": "Create account"},
    )


@admin_required
@never_cache
def user_roles(request):
    """Admin-only access control: change roles, or delete an account.

    The acting administrator's own row is rendered disabled, has no delete
    button and is refused here, which means at least one administrator
    always survives an edit - the site cannot be locked out of its own
    admin role.
    """
    users = User.objects.select_related("role").order_by("username")
    # Only live roles can be handed out: a retired one stays on the accounts
    # that already carry it but cannot be newly assigned.
    assignable = list(Role.objects.filter(is_active=True))
    by_pk = {role.pk: role for role in assignable}

    if request.method == "POST":
        # The delete button shares this form with the role dropdowns, so a
        # delete post also carries role_* fields. Handle one action per
        # submit: on delete they are ignored, and vice versa.
        delete_pk = request.POST.get("delete")
        if delete_pk:
            try:
                target = User.objects.select_related("role").get(pk=delete_pk)
            except (User.DoesNotExist, TypeError, ValueError):
                messages.error(request, "That account no longer exists.")
                return redirect("user_roles")

            if target.pk == request.user.pk:
                messages.error(request, "You cannot delete your own account.")
                return redirect("user_roles")

            name = f"{target.display_name} ({target.username})"
            target.delete()
            log_action(
                request=request,
                actor=request.user,
                action="user.deleted",
                entity_type="user",
                entity_id=delete_pk,
                message=f"{name} was deleted",
            )
            messages.success(request, f"Deleted {name}.")
            return redirect("user_roles")

        changed, refused = [], []
        for person in users:
            key = f"role_{person.pk}"
            if key not in request.POST:
                continue  # the disabled own-row never posts
            try:
                wanted = by_pk.get(int(request.POST.get(key) or 0))
            except (TypeError, ValueError):
                wanted = None
            if wanted is None:
                refused.append(f"{person.username}: that role is not available")
                continue
            if person.pk == request.user.pk and wanted.pk != person.role_id:
                refused.append(
                    f"{person.username}: you cannot change your own role"
                )
                continue
            if wanted.pk == person.role_id:
                continue

            before = person.role_label
            person.role = wanted
            person.save(update_fields=["role"])
            log_action(
                request=request,
                actor=request.user,
                action="user.role_changed",
                entity_type="user",
                entity_id=person.pk,
                message=(
                    f"{person.display_name}: role {before} -> {person.role_label}"
                ),
            )
            changed.append(person.username)

        if changed:
            messages.success(request, "Roles updated: " + ", ".join(changed) + ".")
        if refused:
            messages.error(request, "; ".join(refused))
        if not changed and not refused:
            messages.info(request, "No roles needed changing.")
        return redirect("user_roles")

    return render(
        request,
        "accounts/user_roles.html",
        {
            "page_title": "User roles",
            "nav": "users",
            "users": users,
            "roles": assignable,
        },
    )


@any_role_required
def home(request):
    return redirect(request.user.dashboard_url)


# --------------------------------------------------------------- admin
@admin_required
@never_cache
def admin_dashboard(request):
    now = timezone.localtime()
    today = now.date()
    week_ahead = today + timedelta(days=7)

    from subscriptions.models import Subscriber

    total_subscribers = Subscriber.objects.filter(
        status=Subscriber.Status.ACTIVE
    ).count()
    active_subscribers = (
        Subscription.objects.filter(
            status=Subscription.Status.ACTIVE, end_date__gte=today
        )
        .values("subscriber_id")
        .distinct()
        .count()
    )
    todays_payments = Payment.objects.filter(created_at__date=today)
    todays_success = todays_payments.filter(status=Payment.Status.SUCCESS)

    issues = (
        Payment.objects.filter(
            status__in=[Payment.Status.FAILED, Payment.Status.PENDING],
            created_at__date=today,
        ).count()
        + Subscription.objects.filter(
            status=Subscription.Status.EXPIRED, end_date__lt=today
        ).count()
    )

    # 14 day trend for the chart
    start = today - timedelta(days=13)
    subs_by_day = dict(
        Subscription.objects.filter(created_at__date__gte=start)
        .annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(c=Count("id"))
        .values_list("day", "c")
    )
    rev_by_day = dict(
        Payment.objects.filter(
            status=Payment.Status.SUCCESS, paid_at__date__gte=start
        )
        .annotate(day=TruncDate("paid_at"))
        .values("day")
        .annotate(c=Sum("amount"))
        .values_list("day", "c")
    )
    labels, sub_counts, revenue = [], [], []
    for offset in range(14):
        day = start + timedelta(days=offset)
        labels.append(day.strftime("%d %b"))
        sub_counts.append(int(subs_by_day.get(day, 0)))
        revenue.append(float(rev_by_day.get(day, 0) or 0))

    from audit.models import AuditLog

    context = {
        "page_title": "Administrator dashboard",
        "nav": "dashboard",
        "metrics": {
            "active_subscribers": active_subscribers,
            "total_subscribers": total_subscribers,
            "daily_transactions": todays_success.count(),
            "daily_revenue": todays_success.aggregate(t=Sum("amount"))["t"] or 0,
            "issues": issues,
            "expiring_soon": Subscription.objects.filter(
                status=Subscription.Status.ACTIVE,
                end_date__gte=today,
                end_date__lte=week_ahead,
            ).count(),
        },
        "chart": {
            "labels": json.dumps(labels),
            "subscriptions": json.dumps(sub_counts),
            "revenue": json.dumps(revenue),
        },
        "recent_activity": AuditLog.objects.select_related("actor")[:8],
        "recent_payments": Payment.objects.select_related(
            "subscriber", "plan"
        ).order_by("-created_at")[:8],
        "plans": Plan.objects.filter(is_active=True),
    }
    return render(request, "accounts/admin_dashboard.html", context)


# --------------------------------------------------------------- staff
@staff_required
@never_cache
def staff_dashboard(request):
    from subscriptions.models import Subscriber

    today = timezone.localdate()
    week_ahead = today + timedelta(days=7)
    context = {
        "page_title": "Support dashboard",
        "nav": "dashboard",
        "metrics": {
            "subscribers": Subscriber.objects.filter(
                status=Subscriber.Status.ACTIVE
            ).count(),
            "pending_payments": Payment.objects.filter(
                status=Payment.Status.PENDING
            ).count(),
            "expiring_soon": Subscription.objects.filter(
                status=Subscription.Status.ACTIVE,
                end_date__gte=today,
                end_date__lte=week_ahead,
            ).count(),
            "today_verified": Payment.objects.filter(
                channel=Payment.Channel.MANUAL,
                status=Payment.Status.SUCCESS,
                paid_at__date=today,
            ).count(),
        },
        "pending_queue": Payment.objects.filter(
            status=Payment.Status.PENDING
        ).select_related("subscriber", "plan")[:10],
        "expiring": Subscription.objects.filter(
            status=Subscription.Status.ACTIVE,
            end_date__gte=today,
            end_date__lte=week_ahead,
        ).select_related("subscriber", "plan").order_by("end_date")[:10],
    }
    return render(request, "accounts/staff_dashboard.html", context)


# ---------------------------------------------------------- subscriber
@any_role_required
@never_cache
def subscriber_dashboard(request):
    from subscriptions.models import Subscriber

    subscriber = None
    if request.user.is_subscriber_role:
        subscriber = Subscriber.objects.filter(user=request.user).first()
        if subscriber is None and request.user.email:
            subscriber = Subscriber.objects.filter(
                email__iexact=request.user.email
            ).first()

    today = timezone.localdate()
    context = {
        "page_title": "My subscription",
        "nav": "dashboard",
        "subscriber": subscriber,
        "subscription": None,
        "payments": [],
        "plans": Plan.objects.filter(is_active=True),
        "days_left": None,
    }
    if subscriber:
        current = subscriber.current_subscription
        context["subscription"] = current
        if current:
            context["days_left"] = (current.end_date - today).days
        context["payments"] = Payment.objects.filter(subscriber=subscriber).order_by(
            "-created_at"
        )[:10]
    else:
        messages.info(
            request,
            "Your account is not linked to a subscriber record yet. "
            "Contact the support desk to have your details added.",
        )
    return render(request, "accounts/subscriber_dashboard.html", context)
