# Roles become data: a Role table, then user.role retargeted at it.
#
# The column cannot be altered in place (varchar('admin') -> bigint would
# destroy the data), so the old column is renamed aside, a foreign key is
# added, the strings are mapped onto Role rows, and only then is the old
# column dropped.

import django.db.models.deletion
from django.db import migrations, models

# The three rows the old choices offered. Their *names* are what the old
# varchar column held, which is what makes the backfill a lookup.
SEEDED = [
    dict(
        name="admin",
        label="Administrator",
        dashboard="dashboard_admin",
        is_administrator=True,
        is_support_staff=False,
        is_reader=False,
        is_default=False,
        is_active=True,
    ),
    dict(
        name="staff",
        label="Support staff",
        dashboard="dashboard_staff",
        is_administrator=False,
        is_support_staff=True,
        is_reader=False,
        is_default=False,
        is_active=True,
    ),
    dict(
        name="subscriber",
        label="Subscriber",
        dashboard="dashboard_subscriber",
        is_administrator=False,
        is_support_staff=False,
        is_reader=True,
        is_default=True,
        is_active=True,
    ),
]


def create_roles(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    for spec in SEEDED:
        # get_or_create keeps the migration safe to re-run; the historical
        # model has no custom save(), so defaults are set explicitly here.
        Role.objects.get_or_create(name=spec["name"], defaults=spec)


def remove_roles(apps, schema_editor):
    """Reverse: only reachable once the foreign key has been dropped again."""
    Role = apps.get_model("accounts", "Role")
    Role.objects.filter(name__in=[spec["name"] for spec in SEEDED]).delete()


def backfill_role(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Role = apps.get_model("accounts", "Role")
    by_name = {role.name: role for role in Role.objects.all()}
    fallback = Role.objects.filter(is_default=True).first()

    for user in User.objects.all().iterator():
        wanted = by_name.get(user.legacy_role or "")
        target = wanted or fallback
        if target is None:
            raise RuntimeError(
                f"User {user.pk} has role {user.legacy_role!r} but no Role rows "
                "exist to map it onto. Seed the Role table first."
            )
        user.role = target
        user.save(update_fields=["role"])


def restore_strings(apps, schema_editor):
    """Reverse: nothing to do, the rename operation puts the column back."""


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="Role",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.SlugField(help_text="Stable key referenced by code and tests, e.g. administrator.", max_length=40, unique=True)),
                ("label", models.CharField(help_text="Shown to people, e.g. Administrator.", max_length=60)),
                ("dashboard", models.CharField(help_text="URL name opened after login, e.g. dashboard_admin. Leave pointing at an existing dashboard when adding a role.", max_length=200)),
                ("is_administrator", models.BooleanField(default=False, help_text="Opens administrator-only screens (user roles, dashboards).")),
                ("is_support_staff", models.BooleanField(default=False, help_text="Opens the subscriber register and the support portal.")),
                ("is_reader", models.BooleanField(default=False, help_text="A reading subscriber: plans, payments and receipts.")),
                ("is_default", models.BooleanField(default=False, help_text="Role given to accounts that do not name one (signup, staff-created logins).")),
                ("is_active", models.BooleanField(default=True, help_text="Retired roles stay on existing accounts but can no longer be assigned.")),
            ],
            options={
                "ordering": ["name"],
            },
        ),
        migrations.RunPython(create_roles, remove_roles),
        migrations.RenameField(
            model_name="user",
            old_name="role",
            new_name="legacy_role",
        ),
        migrations.AddField(
            model_name="user",
            name="role",
            field=models.ForeignKey(
                help_text="Decides which dashboard the user lands on and which screens they may open.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="users",
                to="accounts.role",
            ),
        ),
        migrations.RunPython(backfill_role, restore_strings),
        migrations.AlterField(
            model_name="user",
            name="role",
            field=models.ForeignKey(
                help_text="Decides which dashboard the user lands on and which screens they may open.",
                on_delete=django.db.models.deletion.PROTECT,
                related_name="users",
                to="accounts.role",
            ),
        ),
        migrations.RemoveField(
            model_name="user",
            name="legacy_role",
        ),
    ]
