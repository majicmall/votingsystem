from django.contrib.auth.tokens import (
    PasswordResetTokenGenerator,
)
from django.core.exceptions import ValidationError
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .email_utils import (
    absolute_url,
    send_nominee_approved_email,
)
from .models import (
    AssociationMembership,
    NomineeContactVerification,
)
from .nominee_authorization_service import (
    require_authorization_reviewer,
)


class NomineePasswordSetupTokenGenerator(
    PasswordResetTokenGenerator
):
    key_salt = "ballot.nominee.activation.password_setup"

    def _make_hash_value(self, user, timestamp):
        return (
            super()._make_hash_value(user, timestamp)
            + str(user.is_active)
            + str(user.is_staff)
            + str(user.is_superuser)
        )


nominee_password_setup_token = (
    NomineePasswordSetupTokenGenerator()
)


def build_nominee_password_setup_url(user, record):
    if (
        not user.is_active
        or user.is_staff
        or user.is_superuser
        or user.has_usable_password()
    ):
        raise ValidationError(
            "Account is not eligible for initial password setup."
        )

    uid = urlsafe_base64_encode(
        force_bytes(user.pk)
    )

    if (
        record.user_id != user.pk
        or not record.is_management_authorized
    ):
        raise ValidationError(
            "Current nominee authorization is required."
        )

    token = nominee_password_setup_token.make_token(
        user
    )

    from django.core import signing

    token = signing.dumps(
        {
            "verification_id": record.pk,
            "revision": record.security_revision,
            "user_id": str(user.pk),
            "password_token": token,
        },
        salt="ballot.nominee.initial-password.v1",
    )

    return absolute_url(
        f"/nominee/activate/password/{uid}/{token}/"
    )


def prepare_nomination_letter(
    *,
    verification_id,
    reviewer,
):
    require_authorization_reviewer(reviewer)

    record = (
        NomineeContactVerification.objects
        .select_related(
            "user",
            "nominee",
            "nominee__category",
            "nominee__campaign",
        )
        .get(pk=verification_id)
    )

    if not record.is_management_authorized:
        raise ValidationError(
            "Final management authorization is required."
        )

    user = record.user
    nominee = record.nominee

    if (
        not user.is_active
        or user.is_staff
        or user.is_superuser
        or user.pk == reviewer.pk
    ):
        raise ValidationError(
            "Account requires manual review."
        )

    if (
        not nominee.is_active
        or nominee.deleted_at is not None
        or nominee.approval_status != "approved"
        or not nominee.campaign.is_active_campaign
        or nominee.category.name.lower().startswith(
            "archived - "
        )
    ):
        raise ValidationError(
            "Nomination is no longer eligible."
        )

    if not AssociationMembership.objects.filter(
        user=user,
        nominee=nominee,
        is_active=True,
    ).exists():
        raise ValidationError(
            "Active nominee membership is required."
        )

    email = record.email.strip().lower()

    if (
        nominee.contact_email
        and nominee.contact_email.strip().lower() != email
    ):
        raise ValidationError(
            "Existing nominee contact requires manual review."
        )

    password_setup_required = (
        not user.has_usable_password()
    )

    password_url = (
        build_nominee_password_setup_url(user, record)
        if password_setup_required
        else absolute_url("/accounts/password-reset/")
    )

    return {
        "to_email": email,
        "nominee_name": nominee.name,
        "username": user.get_username(),
        "categories": [nominee.category.name],
        "login_url": absolute_url("/accounts/login/"),
        "dashboard_url": absolute_url(
            "/association/dashboard/"
        ),
        "nominee_url": absolute_url(
            f"/nominee/{nominee.pk}/"
        ),
        "password_reset_url": password_url,
        "temporary_password": None,
        "account_created": False,
        "initial_password_setup": password_setup_required,
        "delivery_timeout": 30,
    }
