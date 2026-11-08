"""Who may read a story in full.

Mirrors the dashboard rules: administrators and support staff always,
readers only while their subscription is live.
"""
from subscriptions.models import Subscriber


def subscriber_for(user):
    """The reader record behind a login, if any."""
    if user is None or not user.is_authenticated:
        return None
    subscriber = Subscriber.objects.filter(user=user).first()
    if subscriber is None and user.email:
        subscriber = Subscriber.objects.filter(email__iexact=user.email).first()
    return subscriber


def can_read_full(user) -> bool:
    """Full body: staff, administrators, and paying readers."""
    if user is None or not user.is_authenticated:
        return False
    if user.is_admin_role or user.is_staff_role:
        return True
    subscriber = subscriber_for(user)
    return bool(subscriber and subscriber.has_active_subscription)
