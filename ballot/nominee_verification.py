"""
ATL's Hottest Nominee Activation Center
NAC-003: Secure email verification service.

Email verification does not grant management authorization.
"""

import hashlib
import secrets
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import NomineeContactVerification


TOKEN_LIFETIME = timedelta(hours=24)


def _token_digest(token, record):
    import json

    payload = json.dumps(
        [
            str(record.pk),
            str(record.nominee_id),
            str(record.user_id),
            record.email.strip().lower(),
            record.contact_role,
            token,
        ],
        separators=(",", ":"),
        ensure_ascii=True,
    )

    return hashlib.sha256(
        payload.encode("utf-8")
    ).hexdigest()


@transaction.atomic
def issue_verification_token(verification_id):
    """
    Generate a secure, expiring, single-use verification token.
    Return the raw token for delivery to the recorded email.
    """

    record = (
        NomineeContactVerification.objects
        .select_for_update()
        .get(pk=verification_id)
    )

    if record.authorization_status != "pending":
        raise ValidationError(
            "Only pending requests may receive verification tokens."
        )

    validate_email(record.email)

    if record.email_verified_at is not None:
        raise ValidationError("This email is already verified.")

    token = secrets.token_urlsafe(32)
    now = timezone.now()

    record.verification_token_hash = _token_digest(token, record)
    record.verification_token_issued_at = now
    record.verification_token_expires_at = now + TOKEN_LIFETIME
    record.verification_token_used_at = None

    record.save(update_fields=[
        "verification_token_hash",
        "verification_token_issued_at",
        "verification_token_expires_at",
        "verification_token_used_at",
        "updated_at",
    ])

    return token


@transaction.atomic
def redeem_verification_token(verification_id, token):
    """
    Verify a valid token exactly once.

    Does not create or activate AssociationMembership records.
    """

    if not isinstance(token, str) or not token or len(token) > 256:
        return False

    record = (
        NomineeContactVerification.objects
        .select_for_update()
        .filter(pk=verification_id)
        .first()
    )

    if record is None or record.authorization_status != "pending":
        return False

    now = timezone.now()
    digest = _token_digest(token, record)

    updated = NomineeContactVerification.objects.filter(
        pk=verification_id,
        nominee_id=record.nominee_id,
        user_id=record.user_id,
        email=record.email,
        contact_role=record.contact_role,
        verification_token_hash=digest,
        authorization_status="pending",
        security_revision=record.security_revision,
        verification_token_used_at__isnull=True,
        verification_token_expires_at__gt=now,
        email_verified_at__isnull=True,
    ).update(
        email_verified_at=now,
        verification_token_used_at=now,
        verification_token_hash="",
        security_revision=F("security_revision") + 1,
        updated_at=now,
    )

    return updated == 1


@transaction.atomic
def invalidate_verification(verification_id):
    """
    Clear email verification and reset authorization for review.

    Existing AssociationMembership records remain unchanged.
    """

    record = (
        NomineeContactVerification.objects
        .select_for_update()
        .get(pk=verification_id)
    )

    record.email_verified_at = None
    record.verification_token_hash = ""
    record.verification_token_issued_at = None
    record.verification_token_expires_at = None
    record.verification_token_used_at = None
    record.authorization_status = (
        NomineeContactVerification.AuthorizationStatus.PENDING
    )
    record.reviewed_by = None
    record.reviewed_at = None

    record.save(update_fields=[
        "email_verified_at",
        "verification_token_hash",
        "verification_token_issued_at",
        "verification_token_expires_at",
        "verification_token_used_at",
        "authorization_status",
        "reviewed_by",
        "reviewed_at",
        "updated_at",
    ])

    return record
