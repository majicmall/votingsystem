import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage, get_connection
from django.db import transaction
from django.utils import timezone

from .models import (
    Nominee,
    NomineeContactVerification,
    NomineeLetterDelivery,
)
from .email_utils import send_nominee_approved_email
from .nominee_activation_letter import (
    prepare_nomination_letter,
)
from .nominee_authorization_service import (
    require_authorization_reviewer,
)

logger = logging.getLogger(__name__)


def dispatch_authorized_nomination_letter(
    *,
    verification_id,
    reviewer,
    expected_revision=None,
):
    require_authorization_reviewer(reviewer)

    if not getattr(
        settings,
        "NOMINEE_ACTIVATION_ENABLED",
        False,
    ):
        raise ValidationError(
            "Nominee activation is currently disabled."
        )

    if transaction.get_connection().in_atomic_block:
        raise ValidationError(
            "Letter dispatch requires an independent transaction."
        )

    Delivery = NomineeLetterDelivery

    # Persist the attempt before contacting SMTP.
    with transaction.atomic():
        record = (
            NomineeContactVerification.objects
            .select_for_update()
            .get(pk=verification_id)
        )

        if (
            expected_revision is not None
            and record.security_revision != expected_revision
        ):
            raise ValidationError(
                "Request changed. Refresh and review again."
            )

        nominee = (
            Nominee.objects.select_for_update()
            .get(pk=record.nominee_id)
        )

        payload = prepare_nomination_letter(
            verification_id=record.pk,
            reviewer=reviewer,
        )

        email = payload["to_email"]

        if (
            nominee.contact_email
            and nominee.contact_email.strip().lower() != email
        ):
            raise ValidationError(
                "Existing contact requires manual review."
            )

        history = Delivery.objects.filter(
            verification__nominee_id=nominee.pk
        )

        if history.filter(
            status__in=[
                Delivery.Status.ATTEMPTING,
                Delivery.Status.UNCERTAIN,
            ]
        ).exists():
            raise ValidationError(
                "A previous delivery requires administrator "
                "review. Automatic resending is blocked."
            )

        previously_sent = bool(
            nominee.approval_notice_sent_at
            or history.filter(
                purpose=Delivery.Purpose.NOMINATION,
                status=Delivery.Status.ACCEPTED,
            ).exists()
        )

        if previously_sent:
            if not payload["initial_password_setup"]:
                return "previously_sent"

            purpose = Delivery.Purpose.PASSWORD_SETUP

            if history.filter(
                purpose=purpose,
                status=Delivery.Status.ACCEPTED,
            ).exists():
                raise ValidationError(
                    "Initial password instructions were already "
                    "submitted. Recovery requires manual review."
                )
        else:
            purpose = Delivery.Purpose.NOMINATION

        if not nominee.contact_email:
            nominee.contact_email = email
            nominee.save(update_fields=[
                "contact_email",
                "updated_at",
            ])

        delivery = Delivery.objects.create(
            verification=record,
            authorization_revision=record.security_revision,
            purpose=purpose,
            status=Delivery.Status.ATTEMPTING,
            recipient_email=email,
            requested_by=reviewer,
        )

        delivery_id = delivery.pk
        revision = record.security_revision

    try:
        with transaction.atomic():
            record = (
                NomineeContactVerification.objects
                .select_for_update()
                .get(pk=verification_id)
            )

            nominee = (
                Nominee.objects.select_for_update()
                .get(pk=record.nominee_id)
            )

            delivery = (
                Delivery.objects.select_for_update()
                .get(pk=delivery_id)
            )

            if (
                record.security_revision != revision
                or delivery.status != Delivery.Status.ATTEMPTING
            ):
                raise ValidationError(
                    "Authorization or delivery status changed."
                )

            payload = prepare_nomination_letter(
                verification_id=record.pk,
                reviewer=reviewer,
            )

            if payload["to_email"] != delivery.recipient_email:
                raise ValidationError(
                    "Delivery recipient changed."
                )

            if purpose == Delivery.Purpose.NOMINATION:
                if nominee.approval_notice_sent_at:
                    raise ValidationError(
                        "Another approval notice was recorded. "
                        "Review before proceeding."
                    )

                send_nominee_approved_email(**payload)

                nominee.approval_notice_sent_at = timezone.now()

                nominee.save(update_fields=[
                    "approval_notice_sent_at",
                    "updated_at",
                ])

            else:
                if not payload["initial_password_setup"]:
                    raise ValidationError(
                        "Initial password setup is no longer required."
                    )

                body = (
                    "ATL's Hottest Awards\n\n"
                    f"Congratulations {payload['nominee_name']}!\n\n"
                    "Your approved nominee account is ready "
                    "for initial password setup.\n\n"
                    f"Username: {payload['username']}\n\n"
                    "Create your personal password using "
                    "this secure temporary link:\n"
                    f"{payload['password_reset_url']}\n\n"
                    "After establishing your password, sign in:\n"
                    f"{payload['login_url']}\n\n"
                    "Never share your password or setup link.\n\n"
                    "ATL's Hottest Awards Association\n"
                    "TURN UP THE HEAT!"
                )

                message = EmailMessage(
                    subject=(
                        "ATL's Hottest Awards - "
                        "Complete Your Account Setup"
                    ),
                    body=body,
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    to=[payload["to_email"]],
                    connection=get_connection(
                        timeout=30,
                        fail_silently=False,
                    ),
                )

                if message.send(fail_silently=False) != 1:
                    raise RuntimeError(
                        "Email acceptance not confirmed."
                    )

            delivery.status = Delivery.Status.ACCEPTED
            delivery.accepted_at = timezone.now()

            delivery.save(update_fields=[
                "status",
                "accepted_at",
                "updated_at",
            ])

    except Exception:
        # A timeout or interruption may occur after SMTP
        # acceptance. Never automatically retry.
        Delivery.objects.filter(
            pk=delivery_id,
            status=Delivery.Status.ATTEMPTING,
        ).update(
            status=Delivery.Status.UNCERTAIN,
            updated_at=timezone.now(),
        )

        logger.warning(
            "Nominee letter delivery requires review. "
            "Delivery ID: %s",
            delivery_id,
        )

        raise ValidationError(
            "Delivery could not be confirmed. "
            "Automatic resending is blocked pending review."
        ) from None

    logger.info(
        "Authorized nominee communication accepted. "
        "Delivery ID: %s",
        delivery_id,
    )

    return "smtp_accepted"
