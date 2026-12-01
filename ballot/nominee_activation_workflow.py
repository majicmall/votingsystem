"""
ATL's Hottest Nominee Activation workflow.

Contact recovery, submission protection and
verification delivery without granting account access.
"""

import logging

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from .models import NomineeContactVerification

from .nominee_activation_service import (
    capture_nominee_contact,
)

from .nominee_activation_security import (
    allow_activation_submission,
    allow_activation_email,
    consume_activation_limit,
)

from .nominee_activation_email import (
    prepare_activation_verification,
    send_activation_verification,
)

from .nominee_verification import _token_digest


logger = logging.getLogger(__name__)


@transaction.atomic
def release_failed_delivery(prepared):
    record = (
        NomineeContactVerification.objects
        .select_for_update()
        .filter(pk=prepared["verification_id"])
        .first()
    )

    if record is None:
        return False

    if record.authorization_status != "pending":
        return False

    if record.email_verified_at is not None:
        return False

    expected = _token_digest(
        prepared["token"],
        record,
    )

    if not constant_time_compare(
        expected,
        record.verification_token_hash,
    ):
        return False

    record.verification_token_expires_at = timezone.now()

    record.save(update_fields=[
        "verification_token_expires_at",
        "updated_at",
    ])

    return True


def process_activation_submission(
    *,
    nominee_name,
    email,
    client_key,
):
    nominee_name = nominee_name.strip()
    email = email.strip().lower()

    if not nominee_name or not email or not client_key:
        return

    if not allow_activation_submission(
        email=email,
        client_key=client_key,
    ):
        return

    if not consume_activation_limit(
        "global",
        "activation",
        limit=300,
        window_seconds=3600,
    ):
        return

    captured = capture_nominee_contact(
        nominee_name=nominee_name,
        email=email,
    )

    if not captured:
        return

    ids = [
        item["verification_id"]
        for item in captured
    ]

    candidates = (
        NomineeContactVerification.objects
        .filter(
            pk__in=ids,
            email=email,
            authorization_status="pending",
            contact_role="unverified",
            user__isnull=True,
        )
        .order_by("pk")
    )

    # Continue with the next unverified nomination.
    # Matching names never grant management authorization.
    record = candidates.filter(
        email_verified_at__isnull=True,
    ).first()

    if record is None:
        return

    if not allow_activation_email(email):
        return

    if not consume_activation_limit(
        "global_delivery",
        "activation",
        limit=100,
        window_seconds=3600,
    ):
        return

    prepared = prepare_activation_verification(
        record.pk
    )

    if not prepared:
        return

    def deliver():
        try:
            delivered = send_activation_verification(
                prepared
            )
        except Exception:
            delivered = False

        if not delivered:
            logger.warning(
                "Nominee activation verification "
                "delivery unsuccessful."
            )

            release_failed_delivery(prepared)

    transaction.on_commit(deliver)
