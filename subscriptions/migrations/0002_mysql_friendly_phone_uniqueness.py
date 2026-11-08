"""Make subscriber.phone uniqueness portable across MySQL and PostgreSQL.

MySQL has no partial (conditional) unique indexes, so the original
``condition=~Q(phone="")`` constraint was silently skipped there and the
database-level guarantee only existed on Postgres. Storing "no phone" as
NULL lets one unconditional unique index give every backend the same
semantics: any number of NULLs, at most one of any real number.
"""
import django.db.models
from django.db import migrations, models


def blank_phones_to_null(apps, schema_editor):
    Subscriber = apps.get_model("subscriptions", "Subscriber")
    Subscriber.objects.filter(phone="").update(phone=None)


def swap_phone_constraint(apps, schema_editor):
    Subscriber = apps.get_model("subscriptions", "Subscriber")
    new = models.UniqueConstraint(
        django.db.models.functions.text.Lower("phone"),
        name="uniq_subscriber_phone_ci",
    )
    if schema_editor.connection.vendor == "postgresql":
        old = models.UniqueConstraint(
            django.db.models.functions.text.Lower("phone"),
            name="uniq_subscriber_phone_ci",
            condition=models.Q(("phone", ""), _negated=True),
        )
        schema_editor.remove_constraint(Subscriber, old)
    schema_editor.add_constraint(Subscriber, new)


def restore_phone_constraint(apps, schema_editor):
    Subscriber = apps.get_model("subscriptions", "Subscriber")
    schema_editor.remove_constraint(
        Subscriber,
        models.UniqueConstraint(
            django.db.models.functions.text.Lower("phone"),
            name="uniq_subscriber_phone_ci",
        ),
    )
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.add_constraint(
            Subscriber,
            models.UniqueConstraint(
                django.db.models.functions.text.Lower("phone"),
                name="uniq_subscriber_phone_ci",
                condition=models.Q(("phone", ""), _negated=True),
            ),
        )


class Migration(migrations.Migration):

    dependencies = [
        ("subscriptions", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="subscriber",
            name="phone",
            field=models.CharField(blank=True, db_index=True, max_length=20, null=True),
        ),
        migrations.RunPython(blank_phones_to_null, migrations.RunPython.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(swap_phone_constraint, restore_phone_constraint),
            ],
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="subscriber", name="uniq_subscriber_phone_ci"
                ),
                migrations.AddConstraint(
                    model_name="subscriber",
                    constraint=models.UniqueConstraint(
                        django.db.models.functions.text.Lower("phone"),
                        name="uniq_subscriber_phone_ci",
                    ),
                ),
            ],
        ),
    ]
