from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import transaction
from django.utils import timezone

from .models import NomineeContactVerification


def require_authorization_reviewer(reviewer):
    if not (
        reviewer
        and reviewer.is_authenticated
        and reviewer.is_active
        and reviewer.is_staff
        and reviewer.is_superuser
    ):
        raise PermissionDenied(
            "Authorization review is restricted."
        )


@transaction.atomic
def review_activation_contact(
    *,
    verification_id,
    reviewer,
    notes,
    deny=False,
):
    require_authorization_reviewer(reviewer)

    notes = (notes or "").strip()

    if not notes or len(notes) > 4000:
        raise ValidationError(
            "Provide review notes of 1 to 4000 characters."
        )

    record = (
        NomineeContactVerification.objects
        .select_for_update()
        .get(pk=verification_id)
    )

    if record.authorization_status != "pending":
        raise ValidationError(
            "Only pending activation requests may be reviewed."
        )

    if record.user_id == reviewer.pk:
        raise PermissionDenied(
            "Self-authorization review is prohibited."
        )

    if not deny and record.email_verified_at is None:
        raise ValidationError(
            "Email verification must be completed first."
        )

    timestamp = timezone.now()

    entry = (
        f"[{timestamp.isoformat()}] "
        f"Reviewer ID: {reviewer.pk}\n"
        f"Decision: {'Denied' if deny else 'Review recorded'}\n"
        f"{notes}"
    )

    record.review_notes = (
        record.review_notes.rstrip() + "\n\n" + entry
    ).strip()

    record.reviewed_by = reviewer
    record.reviewed_at = timestamp

    fields = [
        "review_notes",
        "reviewed_by",
        "reviewed_at",
        "updated_at",
    ]

    if deny:
        record.authorization_status = "denied"
        record.verification_token_hash = ""
        record.verification_token_expires_at = timestamp

        fields.extend([
            "authorization_status",
            "verification_token_hash",
            "verification_token_expires_at",
        ])

    record.save(update_fields=fields)

    return record
