import logging

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import NomineeContactVerification
from .nominee_account_integration import (
    prepare_reviewed_nominee_account,
)
from .nominee_authorization_service import (
    require_authorization_reviewer,
)
from .nominee_activation_email import (
    prepare_activation_verification,
    send_activation_verification,
)
from .nominee_activation_workflow import (
    release_failed_delivery,
)
from .nominee_activation_security import (
    allow_activation_email,
    consume_activation_limit,
)

logger = logging.getLogger(__name__)


@transaction.atomic
def queue_bound_verification(
    *,
    verification_id,
    reviewer,
):
    require_authorization_reviewer(reviewer)

    record = (
        NomineeContactVerification.objects
        .select_for_update()
                .get(pk=verification_id)
    )

    if record.authorization_status != "pending":
        raise ValidationError(
            "Only pending requests can receive verification."
        )

    if not record.user_id:
        raise ValidationError(
            "Prepare the nominee account first."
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

    user = record.user

    if (
        not user.is_active
        or user.is_staff
        or user.is_superuser
        or user.pk == reviewer.pk
        or user.email.strip().lower()
            != record.email.strip().lower()
    ):
        raise ValidationError(
            "Account identity requires manual review."
        )

    if record.email_verified_at is not None:
        return "already_verified"

    if not allow_activation_email(record.email):
        return "delivery_cooldown"

    if not consume_activation_limit(
        "global_delivery",
        "activation",
        limit=100,
        window_seconds=3600,
    ):
        return "delivery_limit"

    prepared = prepare_activation_verification(record.pk)

    if not prepared:
        return "verification_already_pending"

    def deliver():
        try:
            delivered = send_activation_verification(
                prepared
            )
        except Exception:
            delivered = False

        if not delivered:
            logger.warning(
                "Bound nominee verification delivery "
                "unsuccessful."
            )
            release_failed_delivery(prepared)

    transaction.on_commit(deliver)

    return "scheduled_after_commit"


@transaction.atomic
def prepare_account_and_verification(
    *,
    verification_id,
    reviewer,
    contact_role,
    expected_revision,
):
    require_authorization_reviewer(reviewer)

    record = (
        NomineeContactVerification.objects
        .select_for_update()
        .get(pk=verification_id)
    )

    if record.security_revision != expected_revision:
        raise ValidationError(
            "Request changed. Refresh and review again."
        )

    result = prepare_reviewed_nominee_account(
        verification_id=verification_id,
        reviewer=reviewer,
        contact_role=contact_role,
    )

    result["verification_delivery"] = (
        queue_bound_verification(
            verification_id=verification_id,
            reviewer=reviewer,
        )
    )

    return result
