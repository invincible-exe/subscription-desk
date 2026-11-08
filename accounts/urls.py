from django.contrib.auth.views import (
    LogoutView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.shortcuts import redirect
from django.urls import path, reverse_lazy

from .forms import PasswordResetConfirmForm, PasswordResetEmailForm
from .views import (
    admin_dashboard,
    register,
    staff_dashboard,
    subscriber_dashboard,
    user_roles,
)

urlpatterns = [
    path("logout/", LogoutView.as_view(), name="logout"),
    path("register/", register, name="register"),
    # Account recovery - the mailer is configured in config/settings.py.
    path(
        "password-reset/",
        PasswordResetView.as_view(
            template_name="registration/password_reset_form.html",
            email_template_name="registration/password_reset_email.html",
            subject_template_name="registration/password_reset_subject.txt",
            form_class=PasswordResetEmailForm,
            success_url=reverse_lazy("password_reset_done"),
        ),
        name="password_reset",
    ),
    path(
        "password-reset/done/",
        PasswordResetDoneView.as_view(
            template_name="registration/password_reset_done.html"
        ),
        name="password_reset_done",
    ),
    path(
        "password-reset/<uidb64>/<token>/",
        PasswordResetConfirmView.as_view(
            template_name="registration/password_reset_confirm.html",
            form_class=PasswordResetConfirmForm,
            success_url=reverse_lazy("password_reset_complete"),
        ),
        name="password_reset_confirm",
    ),
    path(
        "password-reset/complete/",
        PasswordResetCompleteView.as_view(
            template_name="registration/password_reset_complete.html"
        ),
        name="password_reset_complete",
    ),
    path("dashboard/admin/", admin_dashboard, name="dashboard_admin"),
    path("dashboard/staff/", staff_dashboard, name="dashboard_staff"),
    path(
        "dashboard/subscriber/",
        subscriber_dashboard,
        name="dashboard_subscriber",
    ),
    path("dashboard/", lambda request: redirect(request.user.dashboard_url), name="dashboard"),  # noqa: E731
    path("users/", user_roles, name="user_roles"),
]
