"""
ATL's Hottest Nominee Activation Center.
Transactional email verification delivery.
"""

from urllib.parse import urlencode

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone

from .models import NomineeContactVerification
from .nominee_verification import issue_verification_token


@transaction.atomic
def prepare_activation_verification(verification_id):
    record = (
        NomineeContactVerification.objects
        .select_for_update()
        .get(pk=verification_id)
    )

    if record.authorization_status != "pending":
        return None

    if record.email_verified_at is not None:
        return None

    if (
        record.verification_token_expires_at
        and record.verification_token_expires_at > timezone.now()
    ):
        return None

    token = issue_verification_token(record.pk)

    return {
        "verification_id": record.pk,
        "email": record.email,
        "token": token,
    }


def send_activation_verification(prepared):
    if not prepared:
        return False

    query = urlencode({
        "id": prepared["verification_id"],
        "token": prepared["token"],
    })

    verification_url = (
        "https://App.ATLSHottest.com"
        "/nominee/activate/verify/?" + query
    )

    body = (
        "ATL'S HOTTEST AWARDS 2026\n\n"
        "Thank you for beginning your nominee activation.\n\n"
        "Please confirm your email address using the "
        "secure verification link below:\n\n"
        f"{verification_url}\n\n"
        "This link expires in 24 hours.\n\n"
        "Email verification is the first step toward "
        "confirming your nominee identity and receiving "
        "your Official ATL's Hottest Nomination Letter.\n\n"
        "Your existing account and password, if any, "
        "remain unchanged.\n\n"
        "If you did not request this verification, "
        "you may disregard this message.\n\n"
        "TURN UP THE HEAT!\n"
        "ATL's Hottest Awards Association\n"
        "ATLHottest.com"
    )

    message = EmailMessage(
        subject="Verify Your ATL's Hottest Nominee Email",
        body=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[prepared["email"]],
        reply_to=["atlshottestawards@yahoo.com"],
    )

    return message.send(fail_silently=False) == 1
