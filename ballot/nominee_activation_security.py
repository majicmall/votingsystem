"""
Dedicated rate limits for nominee activation.
Does not affect voting or nomination submissions.
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import NomineeActivationRateLimit


def activation_key(scope, value):
    return salted_hmac(
        "atl.nominee.activation.rate." + scope,
        str(value).strip().lower(),
        algorithm="sha256",
    ).hexdigest()


@transaction.atomic
def consume_activation_limit(
    scope,
    value,
    *,
    limit,
    window_seconds,
):
    if not value or limit < 1 or window_seconds < 1:
        return False

    key = activation_key(scope, value)
    now = timezone.now()

    record, _ = (
        NomineeActivationRateLimit.objects
        .select_for_update()
        .get_or_create(
            key=key,
            defaults={
                "window_started_at": now,
                "attempts": 0,
            },
        )
    )

    if (
        now - record.window_started_at
        >= timedelta(seconds=window_seconds)
    ):
        record.window_started_at = now
        record.attempts = 0

    if record.attempts >= limit:
        return False

    record.attempts += 1

    record.save(update_fields=[
        "window_started_at",
        "attempts",
        "updated_at",
    ])

    return True


def allow_activation_submission(*, email, client_key):
    if not email or not client_key:
        return False

    if not consume_activation_limit(
        "client",
        client_key,
        limit=20,
        window_seconds=900,
    ):
        return False

    return consume_activation_limit(
        "email",
        email,
        limit=3,
        window_seconds=3600,
    )


def allow_activation_email(email):
    return consume_activation_limit(
        "delivery",
        email,
        limit=1,
        window_seconds=900,
    )
