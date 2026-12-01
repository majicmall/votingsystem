from django.db import migrations


TRIGGER = "nac_account_invalidation"
FUNCTION = "nac_invalidate_account_verification"

RESET_FIELDS = """
    email_verified_at = NULL,
    verification_token_hash = '',
    verification_token_issued_at = NULL,
    verification_token_expires_at = NULL,
    verification_token_used_at = NULL,
    authorization_status = CASE
        WHEN authorization_status IN ('denied', 'revoked')
        THEN authorization_status
        ELSE 'pending'
    END,
    reviewed_by_id = NULL,
    reviewed_at = NULL,
    updated_at = CURRENT_TIMESTAMP
"""

CONDITION = """
    LOWER(TRIM(COALESCE(OLD.email, '')))
    <> LOWER(TRIM(COALESCE(NEW.email, '')))
    OR (OLD.is_active AND NOT NEW.is_active)
"""


def install_invalidation(apps, schema_editor):
    vendor = schema_editor.connection.vendor

    if vendor == "sqlite":
        schema_editor.execute(f"""
            CREATE TRIGGER {TRIGGER}
            AFTER UPDATE OF email, is_active ON auth_user
            FOR EACH ROW
            WHEN ({CONDITION})
            BEGIN
                UPDATE ballot_nomineecontactverification
                SET {RESET_FIELDS}
                WHERE user_id = NEW.id;
            END;
        """)

    elif vendor == "postgresql":
        schema_editor.execute(f"""
            CREATE FUNCTION {FUNCTION}()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                IF ({CONDITION}) THEN
                    UPDATE ballot_nomineecontactverification
                    SET {RESET_FIELDS}
                    WHERE user_id = NEW.id;
                END IF;
                RETURN NEW;
            END;
            $$;
        """)

        schema_editor.execute(f"""
            CREATE TRIGGER {TRIGGER}
            AFTER UPDATE OF email, is_active ON auth_user
            FOR EACH ROW
            EXECUTE FUNCTION {FUNCTION}();
        """)

    else:
        raise RuntimeError(
            f"Unsupported NAC database backend: {vendor}"
        )


def remove_invalidation(apps, schema_editor):
    vendor = schema_editor.connection.vendor

    if vendor == "sqlite":
        schema_editor.execute(
            f"DROP TRIGGER IF EXISTS {TRIGGER};"
        )

    elif vendor == "postgresql":
        schema_editor.execute(
            f"DROP TRIGGER IF EXISTS {TRIGGER} ON auth_user;"
        )
        schema_editor.execute(
            f"DROP FUNCTION IF EXISTS {FUNCTION}();"
        )

    else:
        raise RuntimeError(
            f"Unsupported NAC database backend: {vendor}"
        )


class Migration(migrations.Migration):

    dependencies = [
        ("ballot", "0058_nominee_verification_tokens"),
    ]

    operations = [
        migrations.RunPython(
            install_invalidation,
            remove_invalidation,
        ),
    ]
