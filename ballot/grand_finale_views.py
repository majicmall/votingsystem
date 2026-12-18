import os
from uuid import uuid4

from django import forms
from django.core.validators import URLValidator
from django.core.exceptions import ValidationError
from django.shortcuts import render, redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from . import grand_finale
from .models import GrandFinaleTicketRequest
from .nominee_activation_security import consume_activation_limit


class GrandFinaleTicketForm(forms.Form):
    name = forms.CharField(max_length=160, label="Full Name")
    email = forms.EmailField(label="Email Address")
    phone = forms.CharField(
        max_length=40,
        required=False,
        label="Phone Number",
    )
    regular_quantity = forms.IntegerField(
        min_value=1,
        max_value=20,
        initial=1,
        label="Number of ATL's Hottest Fan Tickets ($25 each)",
    )

    def clean(self):
        data = super().clean()

        if self.data.get("vip_quantity") not in (None, "", "0", 0):
            raise forms.ValidationError(
                "VIP tickets are no longer available. "
                "Please request $25 Fan Tickets instead."
            )

        return data



def payment_url(key):
    value = os.getenv(key, "").strip()
    if not value:
        return ""

    try:
        URLValidator(schemes=["https"])(value)
    except ValidationError:
        return ""

    return value


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def grand_finale_tickets(request):
    if not grand_finale.registration_open():
        return render(
            request,
            "ballot/grand_finale_tickets.html",
            {"registration_closed": True},
        )

    if request.method == "GET":
        request.session.setdefault(
            "grand_finale_request_token",
            str(uuid4()),
        )

    form = GrandFinaleTicketForm(
        request.POST if request.method == "POST" else None
    )

    if request.method == "POST" and form.is_valid():
        token = request.session.get("grand_finale_request_token")

        if not token:
            return redirect("grand_finale_tickets")

        email = form.cleaned_data["email"].strip().lower()

        existing = GrandFinaleTicketRequest.objects.filter(
            request_token=token
        ).first()

        if not existing:
            allowed = consume_activation_limit(
                "grand_finale_registration_email",
                email,
                limit=3,
                window_seconds=3600,
            ) and consume_activation_limit(
                "grand_finale_registration_global",
                "2026",
                limit=200,
                window_seconds=3600,
            )

            if not allowed:
                form.add_error(
                    None,
                    "Please wait before submitting another request.",
                )
                return render(
                    request,
                    "ballot/grand_finale_tickets.html",
                    {"form": form},
                    status=429,
                )

            existing, _ = GrandFinaleTicketRequest.objects.get_or_create(
                request_token=token,
                defaults={
                    "name": form.cleaned_data["name"],
                    "email": email,
                    "phone": form.cleaned_data["phone"],
                    "regular_quantity": form.cleaned_data["regular_quantity"],
                    "vip_quantity": 0,
                    "regular_unit_price": 25,
                },
            )

        request.session.pop("grand_finale_request_token", None)
        request.session["grand_finale_received"] = True
        request.session["grand_finale_fan_order"] = (
            existing.regular_unit_price == 25
            and existing.vip_quantity == 0
        )

        return redirect("grand_finale_ticket_received")

    return render(
        request,
        "ballot/grand_finale_tickets.html",
        {"form": form},
    )


@never_cache
@require_http_methods(["GET"])
def grand_finale_ticket_received(request):
    if not request.session.get("grand_finale_received"):
        return redirect("grand_finale_tickets")

    available = grand_finale.registration_open()

    return render(
        request,
        "ballot/grand_finale_tickets.html",
        {
            "received": True,
            "venue": os.getenv("GRAND_FINALE_VENUE", ""),
            "fan_payment_available": (
                available
                and request.session.get("grand_finale_fan_order", False)
            ),
        },
    )
