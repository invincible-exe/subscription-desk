"""Role-based routing, access control, self-service sign-up,
account recovery and login throttling."""
import re

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.db.models import ProtectedError
from django.test import TestCase
from django.urls import reverse

from audit.models import AuditLog
from subscriptions.models import Subscriber

from .models import Role, User


class RoleRoutingTests(TestCase):
    def setUp(self):
        self.admin_role = Role.objects.get(name="admin")
        self.staff_role = Role.objects.get(name="staff")
        self.reader_role = Role.objects.get(name="subscriber")
        self.admin = User.objects.create_user(
            username="admin", password="SecretPass123!", role=self.admin_role
        )
        self.staff = User.objects.create_user(
            username="support", password="SecretPass123!", role=self.staff_role
        )
        self.reader = User.objects.create_user(
            username="reader", password="SecretPass123!", role=self.reader_role
        )

    def test_anonymous_is_sent_to_login(self):
        response = self.client.get(reverse("home"))
        self.assertRedirects(
            response, f"{reverse('login')}?next={reverse('home')}"
        )

    def test_each_role_lands_on_its_own_dashboard(self):
        expectations = [
            (self.admin, reverse("dashboard_admin")),
            (self.staff, reverse("dashboard_staff")),
            (self.reader, reverse("dashboard_subscriber")),
        ]
        for user, expected in expectations:
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(reverse("home"))
                self.assertRedirects(response, expected)

    def test_login_form_redirects_by_role(self):
        self.client.logout()
        response = self.client.post(
            reverse("login"),
            {"username": "support", "password": "SecretPass123!", "remember": "on"},
        )
        self.assertRedirects(response, reverse("dashboard_staff"))

    def test_readers_cannot_open_admin_dashboard(self):
        self.client.force_login(self.reader)
        self.assertEqual(
            self.client.get(reverse("dashboard_admin")).status_code, 403
        )

    def test_staff_cannot_open_admin_dashboard(self):
        self.client.force_login(self.staff)
        self.assertEqual(
            self.client.get(reverse("dashboard_admin")).status_code, 403
        )

    def test_readers_cannot_manage_subscribers(self):
        self.client.force_login(self.reader)
        for url in [
            reverse("subscriber_list"),
            reverse("subscriber_add"),
            reverse("support_portal"),
        ]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)

    def test_wrong_password_shows_an_error_not_a_redirect(self):
        response = self.client.post(
            reverse("login"),
            {"username": "admin", "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "do not match")

    def test_logout_requires_post(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)


class RegistrationTests(TestCase):
    def setUp(self):
        self.url = reverse("register")
        self.payload = {
            "first_name": "Amina",
            "last_name": "Wanjiku",
            "email": "amina@readers.example.com",
            "phone": "0712 345 678",
            "password1": "Habari-Zaidi-42",
            "password2": "Habari-Zaidi-42",
        }

    def test_page_shows_both_options_as_tabs(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sign in")
        self.assertContains(response, "Create account")
        self.assertContains(response, reverse("login"))

    def test_signup_uses_the_configured_default_role(self):
        staff_role = Role.objects.get(name="staff")
        Role.objects.filter(is_default=True).update(is_default=False)
        staff_role.is_default = True
        staff_role.save()

        self.client.post(self.url, self.payload)
        user = User.objects.get(username="amina@readers.example.com")
        self.assertEqual(user.role, staff_role)

    def test_login_page_no_longer_shows_the_removed_copy(self):
        response = self.client.get(reverse("login"))
        self.assertContains(response, "Create account")
        self.assertNotContains(response, "Choose the package that suits you")
        self.assertNotContains(response, "Demo accounts")

    def test_signup_creates_linked_records_and_signs_in(self):
        response = self.client.post(self.url, self.payload)
        self.assertRedirects(response, reverse("dashboard_subscriber"))

        user = User.objects.get(username="amina@readers.example.com")
        self.assertEqual(user.role.name, "subscriber")
        self.assertTrue(user.check_password("Habari-Zaidi-42"))

        subscriber = Subscriber.objects.get(user=user)
        self.assertEqual(subscriber.full_name, "Amina Wanjiku")
        self.assertEqual(subscriber.phone, "+254712345678")
        self.assertEqual(subscriber.email, "amina@readers.example.com")

        # signed in, so the dashboard is reachable without another login
        self.assertEqual(
            self.client.get(reverse("dashboard_subscriber")).status_code, 200
        )

    def test_role_cannot_be_supplied_by_the_form(self):
        self.payload["role"] = Role.objects.get(name="admin").pk
        self.payload["is_superuser"] = True
        self.client.post(self.url, self.payload)
        user = User.objects.get(username="amina@readers.example.com")
        self.assertEqual(user.role.name, "subscriber")
        self.assertFalse(user.is_superuser)

    def test_existing_e_mail_is_rejected_before_any_write(self):
        Subscriber.objects.create(
            first_name="Amina", last_name="Wanjiku", email=self.payload["email"]
        )
        response = self.client.post(self.url, self.payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already exists")
        self.assertFalse(User.objects.filter(username=self.payload["email"]).exists())
        self.assertEqual(Subscriber.objects.count(), 1)

    def test_conflicting_phone_is_rejected(self):
        Subscriber.objects.create(
            first_name="Someone",
            last_name="Else",
            email="other@example.com",
            phone="+254712345678",
        )
        response = self.client.post(self.url, self.payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already exists")
        self.assertFalse(User.objects.filter(username=self.payload["email"]).exists())

    def test_mismatched_passwords_are_rejected(self):
        self.payload["password2"] = "Something-Else-42"
        response = self.client.post(self.url, self.payload)
        self.assertContains(response, "do not match")
        self.assertFalse(User.objects.filter(username=self.payload["email"]).exists())

    def test_non_kenyan_phone_is_rejected(self):
        self.payload["phone"] = "+1 555 0100"
        response = self.client.post(self.url, self.payload)
        self.assertContains(response, "Kenyan number")
        self.assertFalse(User.objects.filter(username=self.payload["email"]).exists())

    def test_signed_in_user_is_redirected_away(self):
        user = User.objects.create_user(
            username="already", password="SecretPass123!"
        )
        self.client.force_login(user)
        self.assertRedirects(self.client.get(self.url), user.dashboard_url)


class RoleSwitcherTests(TestCase):
    def setUp(self):
        self.url = reverse("user_roles")
        self.admin_role = Role.objects.get(name="admin")
        self.staff_role = Role.objects.get(name="staff")
        self.reader_role = Role.objects.get(name="subscriber")
        self.admin = User.objects.create_user(
            username="boss", password="SecretPass123!", role=self.admin_role
        )
        self.staff = User.objects.create_user(
            username="helper", password="SecretPass123!", role=self.staff_role
        )
        self.reader = User.objects.create_user(
            username="reader@example.com",
            password="SecretPass123!",
            role=self.reader_role,
        )

    def test_page_is_admin_only(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"role_{self.reader.pk}")

    def test_sidebar_link_only_shows_for_admins(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("dashboard_admin")), self.url)

        self.client.force_login(self.reader)
        response = self.client.get(reverse("dashboard_subscriber"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.url)

    def test_admin_can_promote_a_reader(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url, {f"role_{self.reader.pk}": self.staff_role.pk}
        )
        self.assertRedirects(response, self.url)
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.role, self.staff_role)
        self.assertTrue(
            AuditLog.objects.filter(
                action="user.role_changed", entity_id=str(self.reader.pk)
            ).exists()
        )

    def test_own_role_cannot_be_changed_even_by_a_crafted_post(self):
        self.client.force_login(self.admin)
        self.client.post(self.url, {f"role_{self.admin.pk}": self.reader_role.pk})
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, self.admin_role)

    def test_unknown_role_value_is_refused(self):
        self.client.force_login(self.admin)
        self.client.post(self.url, {f"role_{self.reader.pk}": "superuser"})
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.role, self.reader_role)
        self.assertFalse(
            AuditLog.objects.filter(action="user.role_changed").exists()
        )

    def test_unchanged_roles_write_nothing(self):
        self.client.force_login(self.admin)
        self.client.post(
            self.url, {f"role_{self.reader.pk}": self.reader_role.pk}
        )
        self.assertFalse(
            AuditLog.objects.filter(action="user.role_changed").exists()
        )

    def test_retired_roles_are_not_offered_or_accepted(self):
        retired = Role.objects.create(
            name="temp-role",
            label="Temp Role",
            dashboard="dashboard_subscriber",
            is_active=False,
        )
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(self.url), retired.label)

        self.client.post(self.url, {f"role_{self.reader.pk}": retired.pk})
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.role, self.reader_role)


class RoleIsDataTests(TestCase):
    """Roles are rows: adding, retargeting or retiring one is a data change."""

    def test_seeded_roles_carry_the_expected_capabilities(self):
        admin = Role.objects.get(name="admin")
        self.assertTrue(admin.is_administrator)
        # Admins reach staff screens through the decorator, not this flag.
        self.assertFalse(admin.is_support_staff)
        self.assertEqual(admin.dashboard, "dashboard_admin")

        default = Role.objects.filter(is_default=True).get()
        self.assertEqual(default.name, "subscriber")

    def test_new_accounts_receive_the_database_default(self):
        default = Role.objects.filter(is_default=True).get()
        user = User.objects.create_user(
            username="fresh@example.com", password="SecretPass123!"
        )
        self.assertEqual(user.role, default)

    def test_moving_the_default_changes_who_new_accounts_become(self):
        staff_role = Role.objects.get(name="staff")
        Role.objects.filter(is_default=True).update(is_default=False)
        staff_role.is_default = True
        staff_role.save()

        user = User.objects.create_user(
            username="moved@example.com", password="SecretPass123!"
        )
        self.assertEqual(user.role, staff_role)
        self.assertEqual(Role.objects.filter(is_default=True).count(), 1)

    def test_no_default_marked_is_a_configuration_error(self):
        Role.objects.update(is_default=False)
        with self.assertRaises(ImproperlyConfigured):
            Role.get_default()

    def test_post_login_destination_comes_from_the_role_row(self):
        role = Role.objects.create(
            name="guest",
            label="Guest",
            dashboard="dashboard_subscriber",
            is_reader=True,
        )
        user = User.objects.create_user(
            username="guest@example.com",
            password="SecretPass123!",
            role=role,
        )
        self.assertEqual(user.dashboard_url, reverse("dashboard_subscriber"))

    def test_a_role_in_use_cannot_be_deleted(self):
        role = Role.objects.get(name="staff")
        User.objects.create_user(
            username="holder@example.com",
            password="SecretPass123!",
            role=role,
        )
        with self.assertRaises(ProtectedError):
            role.delete()


class UserDeletionTests(TestCase):
    """Access control can remove an account as well as re-role it."""

    def setUp(self):
        self.url = reverse("user_roles")
        self.admin = User.objects.create_user(
            username="boss",
            password="SecretPass123!",
            role=Role.objects.get(name="admin"),
        )
        self.reader = User.objects.create_user(
            username="reader@example.com",
            password="SecretPass123!",
            role=Role.objects.get(name="subscriber"),
        )

    def test_delete_button_offered_for_every_row_but_your_own(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertContains(response, f'name="delete" value="{self.reader.pk}"')
        self.assertNotContains(response, f'name="delete" value="{self.admin.pk}"')

    def test_admin_can_delete_a_user_and_it_is_audited(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.url, {"delete": self.reader.pk})
        self.assertRedirects(response, self.url)
        self.assertFalse(User.objects.filter(pk=self.reader.pk).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                action="user.deleted", entity_id=str(self.reader.pk)
            ).exists()
        )

    def test_you_cannot_delete_your_own_account(self):
        self.client.force_login(self.admin)
        self.client.post(self.url, {"delete": self.admin.pk})
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())
        self.assertFalse(AuditLog.objects.filter(action="user.deleted").exists())

    def test_delete_is_admin_only(self):
        self.client.force_login(self.reader)
        response = self.client.post(self.url, {"delete": self.admin.pk})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_unknown_account_is_reported_and_deletes_nothing(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.url, {"delete": 999999})
        self.assertRedirects(response, self.url)
        self.assertEqual(User.objects.count(), 2)
        self.assertFalse(AuditLog.objects.filter(action="user.deleted").exists())


class LoginSessionTests(TestCase):
    """A stale session must not make a nonexistent e-mail look like a
    successful sign-in."""

    def setUp(self):
        self.url = reverse("login")
        self.admin = User.objects.create_user(
            username="boss",
            password="SecretPass123!",
            role=Role.objects.get(name="admin"),
        )

    def test_signed_in_users_are_bounced_off_the_login_form(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertRedirects(response, self.admin.dashboard_url)

    def test_unknown_email_never_creates_a_session(self):
        response = self.client.post(
            self.url, {"username": "ghost@nowhere.com", "password": "whatever"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.client.session.get("_auth_user_id"))
        self.assertContains(response, "do not match an account")

    def test_signed_in_post_cannot_be_used_to_switch_accounts(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url, {"username": "ghost@nowhere.com", "password": "whatever"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            int(self.client.session["_auth_user_id"]), self.admin.pk
        )


class PasswordResetTests(TestCase):
    """Account recovery through the mailer configured in settings."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="reader@example.com",
            email="reader@example.com",
            password="OldPass123!",
            role=Role.objects.get(name="subscriber"),
        )

    def test_reset_link_sets_a_new_password(self):
        response = self.client.post(
            reverse("password_reset"), {"email": "reader@example.com"}
        )
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)

        link = re.search(r"http://testserver\S+", mail.outbox[0].body)
        self.assertIsNotNone(link, "the e-mail must contain a reset link")

        page = self.client.get(link.group(0), follow=True)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Set a new password")

        done = self.client.post(
            page.request["PATH_INFO"],
            {"new_password1": "FreshPass123!", "new_password2": "FreshPass123!"},
        )
        self.assertRedirects(done, reverse("password_reset_complete"))

        self.client.logout()
        self.assertTrue(
            self.client.login(username="reader@example.com", password="FreshPass123!")
        )

    def test_unknown_address_does_not_leak_or_send(self):
        response = self.client.post(
            reverse("password_reset"), {"email": "nobody@nowhere.com"}
        )
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)


class LoginThrottleTests(TestCase):
    """Brute-force protection: failures are counted per IP and per account."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="victim@example.com",
            email="victim@example.com",
            password="SecretPass123!",
            role=Role.objects.get(name="subscriber"),
        )
        self.url = reverse("login")
        self.failures = settings.LOGIN_MAX_FAILURES

    def tearDown(self):
        # locmem counters outlive a single test otherwise.
        cache.clear()

    def _fail(self, username="victim@example.com", password="wrong"):
        return self.client.post(
            self.url, {"username": username, "password": password}
        )

    def test_repeated_failures_lock_the_form(self):
        for _ in range(self.failures):
            response = self._fail()
            self.assertEqual(response.status_code, 200)

        # Even the right password is refused while the lockout runs.
        response = self._fail(password="SecretPass123!")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Too many failed sign-in attempts")
        self.assertIsNone(self.client.session.get("_auth_user_id"))

    def test_successful_sign_in_clears_the_counters(self):
        for _ in range(self.failures - 1):
            self._fail()

        self.client.login(username="victim@example.com", password="SecretPass123!")
        response = self.client.post(
            self.url,
            {"username": "victim@example.com", "password": "SecretPass123!"},
        )
        self.assertRedirects(response, self.user.dashboard_url)

        # Counters are back to zero, so the same number of fresh failures
        # is needed to lock the account again.
        for _ in range(self.failures - 1):
            self._fail()
        response = self._fail(password="SecretPass123!")
        self.assertRedirects(response, self.user.dashboard_url)

    def test_lockout_is_written_to_the_audit_trail(self):
        for _ in range(self.failures):
            self._fail()
        self.assertTrue(
            AuditLog.objects.filter(
                action="auth.lockout", entity_id="victim@example.com"
            ).exists()
        )

    def test_a_spray_from_the_same_ip_is_blocked(self):
        """The per-IP counter stops one machine working through many accounts."""
        other = User.objects.create_user(
            username="colleague@example.com",
            email="colleague@example.com",
            password="OtherPass123!",
            role=Role.objects.get(name="subscriber"),
        )
        for _ in range(self.failures):
            self._fail()

        response = self.client.post(
            self.url,
            {"username": other.username, "password": "OtherPass123!"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Too many failed sign-in attempts")
        self.assertIsNone(self.client.session.get("_auth_user_id"))
