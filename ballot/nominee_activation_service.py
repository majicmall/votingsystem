"""
ATL's Hottest Nominee Activation Center.
Capture unverified nominee contact submissions.

Contact capture never grants management access.
"""

from django.core.validators import validate_email
from django.db import transaction

from .models import (
    Nominee,
    NomineeContactVerification,
    VotingCampaign,
)


@transaction.atomic
def capture_nominee_contact(*, nominee_name, email):
    nominee_name = nominee_name.strip()
    email = email.strip().lower()

    validate_email(email)

    if not nominee_name or len(nominee_name) > 255:
        return []

    campaigns = list(
        VotingCampaign.objects.filter(
            is_active_campaign=True
        ).order_by("pk")[:2]
    )

    if len(campaigns) != 1:
        return []

    nominees = list(
        Nominee.objects.filter(
            campaign=campaigns[0],
            name__iexact=nominee_name,
            approval_status="approved",
            is_active=True,
            deleted_at__isnull=True,
        ).exclude(
            category__name__istartswith="Archived - "
        ).order_by("pk")
    )

    captured = []

    for nominee in nominees:
        verification, created = (
            NomineeContactVerification.objects.get_or_create(
                nominee=nominee,
                email=email,
                defaults={
                    "contact_role":
                        NomineeContactVerification.ContactRole.UNVERIFIED,
                    "authorization_status":
                        NomineeContactVerification.AuthorizationStatus.PENDING,
                },
            )
        )

        captured.append({
            "verification_id": verification.pk,
            "nominee_id": nominee.pk,
            "created": created,
        })

    return captured
