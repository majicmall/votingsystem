from django.shortcuts import render
from django.views.decorators.http import require_http_methods
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect

from .nominee_activation_forms import NomineeActivationForm


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def nominee_activation_gateway(request):
    from ipaddress import ip_address

    from django.conf import settings

    from .nominee_activation_workflow import (
        process_activation_submission,
    )

    enabled = getattr(
        settings,
        "NOMINEE_ACTIVATION_ENABLED",
        False,
    )

    form = NomineeActivationForm(
        request.POST if request.method == "POST" else None
    )

    context = {
        "form": form,
        "activation_enabled": enabled,
    }

    if request.method == "POST" and form.is_valid():
        if not enabled:
            context["activation_preview"] = True

            return render(
                request,
                "ballot/nominee_activation_gateway.html",
                context,
                status=503,
            )

        try:
            client_key = str(ip_address(
                request.META.get("REMOTE_ADDR", "")
            ))
        except ValueError:
            client_key = ""

        if client_key:
            process_activation_submission(
                nominee_name=form.cleaned_data["nominee_name"],
                email=form.cleaned_data["email"],
                client_key=client_key,
            )

        context["activation_submitted"] = True
        context["form"] = NomineeActivationForm()

    return render(
        request,
        "ballot/nominee_activation_gateway.html",
        context,
    )



from django.views.decorators.clickjacking import xframe_options_deny

from .nominee_verification import redeem_verification_token


@never_cache
@csrf_protect
@xframe_options_deny
@require_http_methods(["GET", "POST"])
def nominee_activation_verify(request):
    data = (
        request.POST
        if request.method == "POST"
        else request.GET
    )

    raw_id = data.get("id", "")
    token = data.get("token", "")

    verification_id = None

    if (
        raw_id.isascii()
        and raw_id.isdigit()
        and len(raw_id) <= 19
    ):
        candidate = int(raw_id)

        if 0 < candidate <= 9223372036854775807:
            verification_id = candidate

    valid_input = bool(
        verification_id
        and token
        and len(token) <= 256
    )

    context = {
        "verification_id": verification_id,
        "token": token if valid_input else "",
        "valid_input": valid_input,
        "submitted": request.method == "POST",
        "verified": False,
    }

    if request.method == "POST":
        if valid_input:
            context["verified"] = redeem_verification_token(
                verification_id,
                token,
            )

        context["token"] = ""

    response = render(
        request,
        "ballot/nominee_activation_verify.html",
        context,
    )

    response["Referrer-Policy"] = "no-referrer"
    response["X-Robots-Tag"] = "noindex, nofollow"

    return response
