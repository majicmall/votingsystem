from django.contrib.auth import get_user_model
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import transaction
from django.utils import timezone

from .models import (
    AssociationMembership,
    Nominee,
    NomineeContactVerification,
    VotingCampaign,
)
from .nominee_authorization_service import (
    require_authorization_reviewer,
)


@transaction.atomic
def authorize_verified_nominee(
    *,
    verification_id,
    reviewer,
    notes,
    expected_revision,
):
    require_authorization_reviewer(reviewer)

    notes = (notes or "").strip()

    if not notes or len(notes) > 4000:
        raise ValidationError(
            "Document the final identity authorization."
        )

    record = (
        NomineeContactVerification.objects
        .select_for_update()
        .get(pk=verification_id)
    )

    if record.security_revision != expected_revision:
        raise ValidationError(
            "Request changed. Refresh and review again."
        )

    if record.authorization_status != "pending":
        raise ValidationError(
            "Only pending requests may be authorized."
        )

    if record.email_verified_at is None:
        raise ValidationError(
            "Fresh email verification is required."
        )

    if record.contact_role not in {
        "nominee",
        "manager",
        "agent",
        "representative",
    }:
        raise ValidationError(
            "An authorized contact role is required."
        )

    if not record.user_id:
        raise ValidationError(
            "Account preparation must be completed first."
        )

    User = get_user_model()

    user = (
        User.objects.select_for_update()
        .get(pk=record.user_id)
    )

    if user.pk == reviewer.pk:
        raise PermissionDenied(
            "Self-authorization is prohibited."
        )

    if (
        not user.is_active
        or user.is_staff
        or user.is_superuser
        or user.email.strip().lower()
            != record.email.strip().lower()
    ):
        raise ValidationError(
            "Account identity requires manual review."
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
            "Nomination is no longer eligible."
        )

    email = record.email.strip().lower()

    if (
        nominee.contact_email
        and nominee.contact_email.strip().lower() != email
    ):
        raise ValidationError(
            "Existing nominee contact requires manual review."
        )

    now = timezone.now()

    entry = (
        f"[{now.isoformat()}] "
        f"Reviewer ID: {reviewer.pk}\n"
        f"Decision: Final authorization\n"
        f"{notes}"
    )

    record.review_notes = (
        record.review_notes.rstrip()
        + "\n\n"
        + entry
    ).strip()

    record.authorization_status = "approved"
    record.reviewed_by = reviewer
    record.reviewed_at = now

    record.save(update_fields=[
        "authorization_status",
        "reviewed_by",
        "reviewed_at",
        "review_notes",
        "updated_at",
    ])

    record.refresh_from_db()

    if not record.is_management_authorized:
        raise ValidationError(
            "Final management authorization failed."
        )

    membership, created = (
        AssociationMembership.objects
        .select_for_update()
        .get_or_create(
            user=user,
            nominee=nominee,
            defaults={
                "is_active": True,
                "requires_gateway_authorization": True,
            },
        )
    )

    if not membership.is_active:
        membership.is_active = True
        membership.requires_gateway_authorization = True
        membership.save(update_fields=[
            "is_active",
            "activated_at",
            "requires_gateway_authorization",
        ])

    return {
        "verification_id": record.pk,
        "nominee_id": nominee.pk,
        "user_id": user.pk,
        "membership_id": membership.pk,
        "membership_created": created,
        "password_setup_required": (
            not user.has_usable_password()
        ),
    }
