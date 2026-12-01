from importlib import import_module

from django.db import migrations, models


previous = import_module(
    "ballot.migrations.0059_nac_account_invalidation"
)


def install_revision_invalidation(apps, schema_editor):
    vendor = schema_editor.connection.vendor

    reset_fields = (
        previous.RESET_FIELDS
        + ", security_revision = security_revision + 1"
    )

    if vendor == "sqlite":
        schema_editor.execute(f"""
            CREATE TRIGGER {previous.TRIGGER}
            AFTER UPDATE OF email, is_active ON auth_user
            FOR EACH ROW
            WHEN ({previous.CONDITION})
            BEGIN
                UPDATE ballot_nomineecontactverification
                SET {reset_fields}
                WHERE user_id = NEW.id;
            END;
        """)

    elif vendor == "postgresql":
        schema_editor.execute(f"""
            CREATE FUNCTION {previous.FUNCTION}()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                IF ({previous.CONDITION}) THEN
                    UPDATE ballot_nomineecontactverification
                    SET {reset_fields}
                    WHERE user_id = NEW.id;
                END IF;
                RETURN NEW;
            END;
            $$;
        """)

        schema_editor.execute(f"""
            CREATE TRIGGER {previous.TRIGGER}
            AFTER UPDATE OF email, is_active ON auth_user
            FOR EACH ROW
            EXECUTE FUNCTION {previous.FUNCTION}();
        """)

    else:
        raise RuntimeError(
            f"Unsupported NAC database backend: {vendor}"
        )


class Migration(migrations.Migration):

    dependencies = [
        ("ballot", "0059_nac_account_invalidation"),
    ]

    operations = [
        migrations.RunPython(
            previous.remove_invalidation,
            previous.install_invalidation,
        ),
        migrations.AddField(
            model_name="nomineecontactverification",
            name="security_revision",
            field=models.PositiveBigIntegerField(
                default=0,
                editable=False,
            ),
        ),
        migrations.RunPython(
            install_revision_invalidation,
            previous.remove_invalidation,
        ),
    ]
