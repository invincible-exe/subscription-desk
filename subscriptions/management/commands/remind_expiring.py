"""Email readers whose paid access is about to run out.

    .venv/bin/python manage.py remind_expiring             # next 7 days
    .venv/bin/python manage.py remind_expiring --days 3    # this week only
    .venv/bin/python manage.py remind_expiring --dry-run   # list, send nothing

Safe to run from cron every day: a reminder for a subscription is sent once
per day at most, tracked in the audit trail, so a schedule cannot pile the
same message onto a reader.
"""
from datetime import timedelta

from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.utils import timezone

from audit.models import AuditLog
from audit.utils import log_action
from subscriptions.models import Subscription

REMINDER_ACTION = "subscription.expiring_reminder"


class Command(BaseCommand):
    help = "Email readers whose subscription ends within --days (default 7)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=7,
            help="How far ahead to look, in days (default: 7).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report who would be emailed without sending anything.",
        )

    def handle(self, *args, **options):
        days = max(options["days"], 0)
        dry_run = options["dry_run"]
        today = timezone.localdate()
        horizon = today + timedelta(days=days)

        expiring = (
            Subscription.objects.filter(
                status=Subscription.Status.ACTIVE,
                end_date__gte=today,
                end_date__lte=horizon,
            )
            .select_related("subscriber", "plan")
            .order_by("end_date", "pk")
        )

        sent = reminded_today = skipped = failed = 0
        for subscription in expiring:
            subscriber = subscription.subscriber
            if not subscriber or not subscriber.email:
                skipped += 1
                continue

            if not dry_run and self._already_reminded_today(subscription):
                reminded_today += 1
                continue

            if dry_run:
                self.stdout.write(
                    f"  would email {subscriber.email} - "
                    f"{subscription.plan.name} ends {subscription.end_date}"
                )
                sent += 1
                continue

            try:
                send_mail(
                    subject=(
                        f"Your {subscription.plan.name} access ends "
                        f"{subscription.end_date:%d %b}"
                    ),
                    message=self._body(subscription),
                    from_email=None,
                    recipient_list=[subscriber.email],
                )
            except Exception as exc:  # pragma: no cover - transport dependent
                failed += 1
                self.stderr.write(
                    f"Failed to email {subscriber.email}: {exc}"
                )
                continue

            sent += 1
            log_action(
                actor=None,
                action=REMINDER_ACTION,
                entity_type="subscription",
                entity_id=subscription.pk,
                message=(
                    f"Expiry reminder sent to {subscriber.email} for "
                    f"{subscription.plan.name} ending {subscription.end_date}"
                ),
            )

        label = "would be sent" if dry_run else "sent"
        self.stdout.write(
            self.style.SUCCESS(
                f"{sent} reminder(s) {label} for subscriptions ending by "
                f"{horizon:%d %b %Y}."
            )
        )
        if reminded_today:
            self.stdout.write(
                f"{reminded_today} already reminded today (skipped)."
            )
        if skipped:
            self.stdout.write(f"{skipped} skipped - no e-mail address on record.")
        if failed:
            self.stdout.write(self.style.ERROR(f"{failed} failed to send."))

    # ------------------------------------------------------------- helpers
    @staticmethod
    def _already_reminded_today(subscription) -> bool:
        return AuditLog.objects.filter(
            action=REMINDER_ACTION,
            entity_type="subscription",
            entity_id=str(subscription.pk),
            created_at__date=timezone.localdate(),
        ).exists()

    @staticmethod
    def _body(subscription) -> str:
        subscriber = subscription.subscriber
        name = subscriber.first_name or subscriber.full_name
        days_left = (subscription.end_date - timezone.localdate()).days
        return (
            f"Hi {name},\n"
            f"\n"
            f"Your {subscription.plan.name} access ends on "
            f"{subscription.end_date:%d %B %Y}"
            + (
                f" - that is {days_left} day{'s' if days_left != 1 else ''} from now.\n"
                if days_left > 1
                else ".\n"
            )
            + (
                "\n"
                "Renew from your dashboard to keep reading without a gap. "
                "Your access is extended from the current expiry date, so "
                "renewing early never loses paid time.\n"
                "\n"
                "--\n"
                "Subscription Desk\n"
                "Nairobi Media House\n"
            )
        )
