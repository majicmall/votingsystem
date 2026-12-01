from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.db import transaction
from django.shortcuts import render, redirect
from django.utils.http import urlsafe_base64_decode
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.clickjacking import xframe_options_deny
from django.views.decorators.http import require_http_methods

from .models import (
    AssociationMembership,
    NomineeContactVerification,
)
from .nominee_activation_letter import (
    nominee_password_setup_token,
)


def decode_setup_token(user, token):
    if not isinstance(token, str) or len(token) > 2048:
        return None

    try:
        payload = signing.loads(
            token,
            salt="ballot.nominee.initial-password.v1",
            max_age=86400,
        )

        if not isinstance(payload, dict):
            return None

        if payload.get("user_id") != str(user.pk):
            return None

        if not isinstance(
            payload.get("verification_id"), int
        ):
            return None

        if not isinstance(payload.get("revision"), int):
            return None

        if not isinstance(
            payload.get("password_token"), str
        ):
            return None

        return payload

    except (signing.BadSignature, ValueError, TypeError):
        return None


def eligible_setup_account(user, payload, lock=False):
    if (
        not payload
        or not user.is_active
        or user.is_staff
        or user.is_superuser
        or user.has_usable_password()
    ):
        return False

    records = NomineeContactVerification.objects.filter(
        pk=payload["verification_id"],
        security_revision=payload["revision"],
        user=user,
        authorization_status="approved",
        nominee__approval_status="approved",
        nominee__is_active=True,
        nominee__deleted_at__isnull=True,
        nominee__campaign__is_active_campaign=True,
    ).exclude(
        nominee__category__name__istartswith="Archived - "
    )

    if lock:
        records = records.select_for_update(of=("self",))

    record = records.first()

    return bool(
        record
        and record.is_management_authorized
        and AssociationMembership.objects.filter(
            user=user,
            nominee_id=record.nominee_id,
            is_active=True,
        ).exists()
        and nominee_password_setup_token.check_token(
            user, payload["password_token"]
        )
    )


@never_cache
@csrf_protect
@xframe_options_deny
@require_http_methods(["GET", "POST"])
def nominee_password_setup(request, uidb64, token):
    context = {
        "valid_link": False,
        "completed": False,
    }

    User = get_user_model()

    if getattr(settings, "NOMINEE_ACTIVATION_ENABLED", False):
        try:
            if len(uidb64) > 128 or len(token) > 2048:
                raise ValueError("Invalid link")

            uid = urlsafe_base64_decode(uidb64).decode()

            user = User.objects.filter(pk=uid).first()

        except (ValueError, TypeError, OverflowError, ValidationError):
            user = None

        if user is not None:
            session_key = "nac_password_setup_" + str(user.pk)

            if token != "set-password":
                if (
                    eligible_setup_account(
                        user,
                        decode_setup_token(user, token),
                    )
                    and request.method == "GET"
                ):
                    request.session[session_key] = token

                    response = redirect(
                        "nominee_password_setup",
                        uidb64=uidb64,
                        token="set-password",
                    )
                    response["Referrer-Policy"] = "no-referrer"
                    return response

            else:
                saved_token = request.session.get(session_key, "")

                payload = decode_setup_token(
                    user, saved_token
                )

                with transaction.atomic():
                    # Match authorization workflow lock order:
                    # verification record before user account.
                    if payload:
                        locked_record = (
                            NomineeContactVerification.objects
                            .select_for_update()
                            .filter(
                                pk=payload["verification_id"],
                                user_id=user.pk,
                                security_revision=payload["revision"],
                            )
                            .first()
                        )

                        if locked_record is None:
                            payload = None

                    user = (
                        User.objects.select_for_update()
                        .filter(pk=user.pk)
                        .first()
                    )

                    if (
                        user is not None
                        and eligible_setup_account(
                            user, payload
                        )
                    ):
                        context["valid_link"] = True

                        form = SetPasswordForm(
                            user,
                            request.POST
                            if request.method == "POST"
                            else None,
                        )

                        context["form"] = form

                        if (
                            request.method == "POST"
                            and form.is_valid()
                        ):
                            form.save()

                            request.session.pop(
                                session_key, None
                            )

                            context = {
                                "valid_link": False,
                                "completed": True,
                            }

    response = render(
        request,
        "ballot/nominee_password_setup.html",
        context,
    )

    response["Referrer-Policy"] = "no-referrer"
    response["X-Robots-Tag"] = "noindex, nofollow"

    return response
