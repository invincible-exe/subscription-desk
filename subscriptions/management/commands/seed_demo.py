"""Seed the database with demo data: plans, users, readers, subscriptions,
payments and audit entries.

    .venv/bin/python manage.py seed_demo
"""
import random
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from audit.models import AuditLog
from accounts.models import Role
from payments.models import Payment
from payments.services import record_manual_payment
from subscriptions.models import Plan, Subscriber, Subscription

User = get_user_model()

PLANS = [
    ("Digital Weekly", "digital-weekly", 250, 7, "Full digital access, 7 days."),
    ("Monthly Print + Digital", "monthly-print-digital", 1200, 30, "Weekend delivery plus unlimited digital access."),
    ("Student Monthly", "student-monthly", 600, 30, "Discounted digital access for verified students."),
    ("Annual Digital", "annual-digital", 10000, 365, "A full year of digital access, billed once."),
]

READERS = [
    ("Amina", "Wanjiku", "amina.wanjiku@example.com", "0712345001"),
    ("Brian", "Otieno", "brian.otieno@example.com", "0722345002"),
    ("Cynthia", "Njeri", "cynthia.njeri@example.com", "0733345003"),
    ("Daniel", "Kiptoo", "daniel.kiptoo@example.com", "0711345004"),
    ("Esther", "Achieng", "esther.achieng@example.com", "0721345005"),
    ("Fatuma", "Hassan", "fatuma.hassan@example.com", "0743345006"),
    ("George", "Maina", "george.maina@example.com", "0712345007"),
    ("Hilda", "Chebet", "hilda.chebet@example.com", "0726345008"),
    ("Ibrahim", "Abdi", "ibrahim.abdi@example.com", "0734345009"),
    ("Joyce", "Muthoni", "joyce.muthoni@example.com", "0715345010"),
    ("Kevin", "Omondi", "kevin.omondi@example.com", "0728345011"),
    ("Lilian", "Atieno", "lilian.atieno@example.com", "0717345012"),
]


class Command(BaseCommand):
    help = "Load demo plans, staff accounts, readers, subscriptions and payments."

    def handle(self, *args, **options):
        with transaction.atomic():
            plans = self._plans()
            users = self._users()
            readers = self._readers(plans, users)
            self._history(plans, users, readers)

        self.stdout.write(self.style.SUCCESS("Demo data ready."))
        self.stdout.write("Logins (password for all: Demo@1234)")
        self.stdout.write("  admin  / Demo@1234  -> administrator dashboard")
        self.stdout.write("  support / Demo@1234 -> staff + support portal")
        self.stdout.write("  amina.wanjiku@example.com / Demo@1234 -> subscriber")

    # ------------------------------------------------------------- pieces
    def _plans(self):
        plans = {}
        for name, slug, price, days, description in PLANS:
            plan, _ = Plan.objects.get_or_create(
                slug=slug,
                defaults={
                    "name": name,
                    "price": price,
                    "duration_days": days,
                    "description": description,
                },
            )
            plans[slug] = plan
        return plans

    def _users(self):
        password = "Demo@1234"
        # Roles come from the database, keyed here by their name.
        specs = [
            ("admin", "admin", "System", "Administrator", "admin@media.co.ke"),
            ("support", "staff", "Support", "Desk", "support@media.co.ke"),
        ]
        users = {}
        for username, role_name, first, last, email in specs:
            role = Role.objects.get(name=role_name)
            user, created = User.objects.get_or_create(
                username=username,
                defaults={
                    "email": email,
                    "first_name": first,
                    "last_name": last,
                    "role": role,
                },
            )
            if created:
                user.set_password(password)
                user.save()
            users[role_name] = user
        return users

    def _readers(self, plans, users):
        today = timezone.localdate()
        monthly = plans["monthly-print-digital"]
        weekly = plans["digital-weekly"]
        students = plans["student-monthly"]
        rng = random.Random(42)
        readers = []

        for index, (first, last, email, phone) in enumerate(READERS):
            subscriber, created = Subscriber.objects.get_or_create(
                email=email,
                defaults={
                    "first_name": first,
                    "last_name": last,
                    "phone": phone,
                    "address": f"P.O. Box {1000 + index}, Nairobi",
                    "created_by": users.get("staff"),
                },
            )
            readers.append(subscriber)
            if not created:
                continue

            # link a login for the first three readers
            if index < 3:
                user, user_created = User.objects.get_or_create(
                    username=email,
                    defaults={
                        "email": email,
                        "first_name": first,
                        "last_name": last,
                        # no role: User.save() applies the configured default
                    },
                )
                if user_created:
                    user.set_password("Demo@1234")
                    user.save()
                subscriber.user = user
                subscriber.save(update_fields=["user"])

            plan = [monthly, weekly, students][index % 3]
            if index in {4, 8}:  # a couple of expired records
                Subscription.objects.create(
                    subscriber=subscriber,
                    plan=plan,
                    start_date=today - timedelta(days=75),
                    end_date=today - timedelta(days=45),
                    status=Subscription.Status.EXPIRED,
                )
                continue

            subscription = Subscription.objects.create(
                subscriber=subscriber,
                plan=plan,
                start_date=today - timedelta(days=10),
                end_date=today + timedelta(days=plan.duration_days - 10),
                status=Subscription.Status.ACTIVE,
                source="manual" if index % 2 else "paystack",
            )
            Payment.objects.create(
                reference=f"SMS-SEED{index:04d}DEMO".upper(),
                subscriber=subscriber,
                plan=plan,
                subscription=subscription,
                amount=plan.price,
                status=Payment.Status.SUCCESS,
                channel=(
                    Payment.Channel.MANUAL
                    if index % 2
                    else Payment.Channel.PAYSTACK
                ),
                gateway_response="Seeded demo transaction",
                paid_at=timezone.now() - timedelta(days=10),
                created_by=users.get("staff"),
            )
            AuditLog.objects.create(
                actor=users.get("staff"),
                actor_label="Support Desk",
                action="payment.success",
                entity_type="payment",
                entity_id=str(readers[-1].pk),
                message=f"Seeded activation for {subscriber.full_name} ({plan.name})",
            )
        return readers

    def _history(self, plans, users, readers):
        """Backdate a few transactions so the dashboard trend has shape."""
        today = timezone.localtime()
        for offset, plan_slug in enumerate(
            ["digital-weekly", "monthly-print-digital", "student-monthly", "annual-digital"]
        ):
            plan = plans[plan_slug]
            subscriber = readers[(offset * 3) % len(readers)]
            when = today - timedelta(days=13 - offset * 3)
            Payment.objects.get_or_create(
                reference=f"SMS-HIST{offset:02d}DEMO",
                defaults={
                    "subscriber": subscriber,
                    "plan": plan,
                    "amount": plan.price,
                    "status": Payment.Status.SUCCESS,
                    "channel": Payment.Channel.PAYSTACK,
                    "gateway_response": "Seeded historic transaction",
                    "paid_at": when,
                    "created_by": users.get("staff"),
                },
            )

        # one abandoned transaction so the admin "issues" metric is non-zero
        Payment.objects.get_or_create(
            reference="SMS-ISSUE001DEMO",
            defaults={
                "subscriber": readers[5],
                "plan": plans["digital-weekly"],
                "amount": plans["digital-weekly"].price,
                "status": Payment.Status.FAILED,
                "channel": Payment.Channel.PAYSTACK,
                "gateway_response": "Insufficient funds (demo)",
            },
        )
