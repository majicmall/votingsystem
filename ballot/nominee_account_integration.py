from django.contrib.auth import get_user_model
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import transaction
from django.db.models import Q

from .models import (
    Nominee,
    NomineeContactVerification,
    VotingCampaign,
)
from .nominee_authorization_service import (
    require_authorization_reviewer,
)


@transaction.atomic
def prepare_reviewed_nominee_account(
    *,
    verification_id,
    reviewer,
    contact_role,
):
    require_authorization_reviewer(reviewer)

    allowed_roles = {
        "nominee",
        "manager",
        "agent",
        "representative",
    }

    if contact_role not in allowed_roles:
        raise ValidationError(
            "Select an authorized contact role."
        )

    record = (
        NomineeContactVerification.objects
        .select_for_update()
        .get(pk=verification_id)
    )

    if record.authorization_status != "pending":
        raise ValidationError(
            "Only pending requests can be processed."
        )

    if record.email_verified_at is None:
        raise ValidationError(
            "Email verification is required."
        )

    if not (
        record.reviewed_by_id == reviewer.pk
        and record.reviewed_at
        and record.review_notes.strip()
    ):
        raise ValidationError(
            "Complete and document identity review first."
        )

    campaigns = list(
        VotingCampaign.objects.filter(
            is_active_campaign=True
        ).order_by("pk")[:2]
    )

    if len(campaigns) != 1:
        raise ValidationError(
            "An unambiguous active campaign is required."
        )

    nominee = (
        Nominee.objects.select_for_update()
        .filter(
            pk=record.nominee_id,
            campaign=campaigns[0],
            approval_status="approved",
            is_active=True,
            deleted_at__isnull=True,
        )
        .exclude(
            category__name__istartswith="Archived - "
        )
        .first()
    )

    if nominee is None:
        raise ValidationError(
            "This nomination is no longer eligible."
        )

    email = record.email.strip().lower()

    if (
        nominee.contact_email
        and nominee.contact_email.strip().lower() != email
    ):
        raise ValidationError(
            "Existing nominee contact differs. "
            "Resolve the conflict manually."
        )

    User = get_user_model()

    matches = list(
        User.objects.select_for_update()
        .filter(
            Q(email__iexact=email)
            | Q(username__iexact=email)
        )
        .order_by("pk")[:2]
    )

    if len(matches) > 1:
        raise ValidationError(
            "Multiple matching accounts require manual review."
        )

    created = False

    if matches:
        user = matches[0]

        if user.email.strip().lower() != email:
            raise ValidationError(
                "Account email does not match verified contact."
            )

        if not user.is_active:
            raise ValidationError(
                "Inactive account requires manual review."
            )

        if user.is_staff or user.is_superuser:
            raise PermissionDenied(
                "Privileged accounts require separate review."
            )

    else:
        if record.user_id is not None:
            raise ValidationError(
                "Existing account binding requires manual review."
            )

        user = User.objects.create_user(
            username=email,
            email=email,
            password=None,
        )

        created = True

    if user.pk == reviewer.pk:
        raise PermissionDenied(
            "Self-authorization is prohibited."
        )

    if record.user_id and record.user_id != user.pk:
        raise ValidationError(
            "Existing account binding cannot be replaced."
        )

    if (
        record.user_id == user.pk
        and record.contact_role == contact_role
    ):
        return {
            "verification_id": record.pk,
            "user_id": user.pk,
            "account_created": False,
            "fresh_verification_required": False,
        }

    record.user = user
    record.contact_role = contact_role

    record.save(
        update_fields=[
            "user",
            "contact_role",
            "updated_at",
        ]
    )

    record.refresh_from_db()

    if (
        record.email_verified_at is not None
        or record.authorization_status != "pending"
    ):
        raise ValidationError(
            "Identity verification guard did not reset."
        )

    return {
        "verification_id": record.pk,
        "user_id": user.pk,
        "account_created": created,
        "fresh_verification_required": True,
    }
