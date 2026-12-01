from django.db import migrations


TABLE = "ballot_nomineecontactverification"
IDENTITY_TRIGGER = "nac_verification_identity_guard"
REVISION_TRIGGER = "nac_verification_revision_guard"
FUNCTION = "nac_guard_verification_update"

IDENTITY_FIELDS = (
    "email",
    "user_id",
    "nominee_id",
    "contact_role",
)

SECURITY_FIELDS = (
    "email_verified_at",
    "verification_token_hash",
    "verification_token_issued_at",
    "verification_token_expires_at",
    "verification_token_used_at",
    "authorization_status",
    "reviewed_by_id",
    "reviewed_at",
)

RESET_VALUES = {
    "email_verified_at": "NULL",
    "verification_token_hash": "''",
    "verification_token_issued_at": "NULL",
    "verification_token_expires_at": "NULL",
    "verification_token_used_at": "NULL",
    "authorization_status": "'pending'",
    "reviewed_by_id": "NULL",
    "reviewed_at": "NULL",
}


def install_guard(apps, schema_editor):
    vendor = schema_editor.connection.vendor

    if vendor == "sqlite":
        identity_changed = " OR ".join(
            f"OLD.{field} IS NOT NEW.{field}"
            for field in IDENTITY_FIELDS
        )

        security_changed = " OR ".join(
            f"OLD.{field} IS NOT NEW.{field}"
            for field in SECURITY_FIELDS
        )

        resets = ", ".join(
            f"{field} = {value}"
            for field, value in RESET_VALUES.items()
        )

        schema_editor.execute(f"""
            CREATE TRIGGER {IDENTITY_TRIGGER}
            AFTER UPDATE ON {TABLE}
            FOR EACH ROW
            WHEN ({identity_changed})
            BEGIN
                UPDATE {TABLE}
                SET {resets},
                    security_revision = OLD.security_revision + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = NEW.id;
            END;
        """)

        schema_editor.execute(f"""
            CREATE TRIGGER {REVISION_TRIGGER}
            AFTER UPDATE ON {TABLE}
            FOR EACH ROW
            WHEN NOT ({identity_changed})
                AND (
                    NEW.security_revision < OLD.security_revision
                    OR (
                        ({security_changed})
                        AND NEW.security_revision
                            <= OLD.security_revision
                    )
                )
            BEGIN
                UPDATE {TABLE}
                SET security_revision = OLD.security_revision + 1
                WHERE id = NEW.id;
            END;
        """)

    elif vendor == "postgresql":
        identity_changed = " OR ".join(
            f"OLD.{field} IS DISTINCT FROM NEW.{field}"
            for field in IDENTITY_FIELDS
        )

        security_changed = " OR ".join(
            f"OLD.{field} IS DISTINCT FROM NEW.{field}"
            for field in SECURITY_FIELDS
        )

        resets = " ".join(
            f"NEW.{field} := {value};"
            for field, value in RESET_VALUES.items()
        )

        schema_editor.execute(f"""
            CREATE FUNCTION {FUNCTION}()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                IF ({identity_changed}) THEN
                    {resets}
                    NEW.security_revision :=
                        OLD.security_revision + 1;
                    NEW.updated_at := CURRENT_TIMESTAMP;

                ELSIF (
                    NEW.security_revision < OLD.security_revision
                    OR (
                        ({security_changed})
                        AND NEW.security_revision
                            <= OLD.security_revision
                    )
                ) THEN
                    NEW.security_revision :=
                        OLD.security_revision + 1;
                END IF;

                RETURN NEW;
            END;
            $$;
        """)

        schema_editor.execute(f"""
            CREATE TRIGGER {IDENTITY_TRIGGER}
            BEFORE UPDATE ON {TABLE}
            FOR EACH ROW
            EXECUTE FUNCTION {FUNCTION}();
        """)

    else:
        raise RuntimeError(
            f"Unsupported NAC database backend: {vendor}"
        )


def remove_guard(apps, schema_editor):
    vendor = schema_editor.connection.vendor

    if vendor == "sqlite":
        schema_editor.execute(
            f"DROP TRIGGER IF EXISTS {REVISION_TRIGGER}"
        )
        schema_editor.execute(
            f"DROP TRIGGER IF EXISTS {IDENTITY_TRIGGER}"
        )

    elif vendor == "postgresql":
        schema_editor.execute(
            f"DROP TRIGGER IF EXISTS {IDENTITY_TRIGGER} ON {TABLE}"
        )
        schema_editor.execute(
            f"DROP FUNCTION IF EXISTS {FUNCTION}()"
        )

    else:
        raise RuntimeError(
            f"Unsupported NAC database backend: {vendor}"
        )


class Migration(migrations.Migration):

    dependencies = [
        ("ballot", "0060_nac_security_revision"),
    ]

    operations = [
        migrations.RunPython(
            install_guard,
            remove_guard,
        ),
    ]
