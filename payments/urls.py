from django.urls import path

from . import views

urlpatterns = [
    # plans + checkout
    path("plans/", views.plan_list, name="plan_list"),
    path("plans/<int:pk>/pay/", views.plan_pay, name="plan_pay"),
    # gateway hand-offs
    path("payments/callback/", views.payment_callback, name="payment_callback"),
    path("payments/webhook/", views.payment_webhook, name="payment_webhook"),
    path(
        "payments/simulate/<str:reference>/",
        views.payment_simulate,
        name="payment_simulate",
    ),
    path(
        "payments/simulate/<str:reference>/decision/",
        views.payment_simulate_decision,
        name="payment_simulate_decision",
    ),
    path(
        "payments/<str:reference>/",
        views.payment_result,
        name="payment_result",
    ),
    # history
    path("transactions/", views.transaction_list, name="transaction_list"),
]
