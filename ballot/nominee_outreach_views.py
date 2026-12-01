from urllib.parse import urlsplit
from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.shortcuts import (
    render, redirect, get_object_or_404,
)
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from .models import (
    Nominee,
    NomineeOutreachActivity,
    NomineeContactVerification,
    VotingCampaign,
)
from .nominee_outreach_access import outreach_required


class OutreachActivityForm(forms.Form):
    channel = forms.ChoiceField(
        choices=NomineeOutreachActivity.Channel.choices
    )
    status = forms.ChoiceField(
        choices=NomineeOutreachActivity.Status.choices
    )
    notes = forms.CharField(
        required=False,
        max_length=2000,
    )


def eligible_outreach_nominees():
    campaigns = list(
        VotingCampaign.objects.filter(
            is_active_campaign=True
        ).order_by("pk")[:2]
    )

    if len(campaigns) != 1:
        return Nominee.objects.none()

    return Nominee.objects.filter(
        campaign=campaigns[0],
        approval_status="approved",
        is_active=True,
        deleted_at__isnull=True,
    ).exclude(
        category__name__istartswith="Archived - "
    )


def safe_public_url(value):
    value = (value or "").strip()

    if not value:
        return ""

    if any(ord(char) < 32 for char in value):
        return ""

    if "\\" in value:
        return ""

    try:
        parsed = urlsplit(value)

        if (
            parsed.scheme.lower() in {"http", "https"}
            and parsed.hostname
            and not parsed.username
            and not parsed.password
        ):
            return value

    except ValueError:
        pass

    return ""


def build_outreach_notice(nominee):
    return (
        "🔥 CONGRATULATIONS! 🔥\n\n"
        "You have been officially nominated for "
        "ATL's Hottest Awards 2026!\n\n"
        f"Nominee: {nominee.name}\n"
        f"Category: {nominee.category.name}\n\n"
        "Activate your nomination to receive your "
        "Official ATL's Hottest Nomination Letter "
        "and request access to your Public "
        "Professional Profile on ATL's Hottest App.\n\n"
        "ACTIVATION INSTRUCTIONS:\n"
        "1. Visit:\n"
        "https://App.ATLSHottest.com/nominee/activate/\n\n"
        "2. Enter your nominee name exactly as listed:\n"
        f"{nominee.name}\n\n"
        "3. Enter your email address and follow "
        "the verification instructions.\n\n"
        "Already have an account? Sign in using "
        "your existing credentials:\n"
        "https://App.ATLSHottest.com/accounts/login/\n\n"
        "Your public nominee profile:\n"
        f"https://App.ATLSHottest.com/nominee/{nominee.pk}/\n\n"
        "Public voting continues through December 6, "
        "2026, at 11:59 PM Eastern.\n\n"
        "Congratulations again!\n"
        "ATL's Hottest Awards Association\n\n"
        "TURN UP THE HEAT!\n"
        "ATLHottest.com"
    )


@never_cache
@outreach_required
@require_http_methods(["GET"])
def nominee_outreach_dashboard(request):
    nominees = eligible_outreach_nominees()

    activities = NomineeOutreachActivity.objects.filter(
        nominee_id=OuterRef("pk")
    )

    verifications = NomineeContactVerification.objects.filter(
        nominee_id=OuterRef("pk")
    )

    nominees = nominees.annotate(
        outreach_contacted=Exists(
            activities.filter(
                status__in=["contacted", "responded"]
            )
        ),
        outreach_responded=Exists(
            activities.filter(status="responded")
        ),
        outreach_verified=Exists(
            verifications.filter(
                email_verified_at__isnull=False
            )
        ),
        outreach_authorized=Exists(
            verifications.filter(
                authorization_status="approved"
            )
        ),
    )

    totals = {
        "eligible": nominees.count(),
        "contacted": nominees.filter(
            outreach_contacted=True
        ).count(),
        "responded": nominees.filter(
            outreach_responded=True
        ).count(),
        "authorized": nominees.filter(
            outreach_authorized=True
        ).count(),
    }

    query = request.GET.get("q", "").strip()[:150]
    status = request.GET.get("status", "all")

    if query:
        nominees = nominees.filter(
            Q(name__icontains=query)
            | Q(category__name__icontains=query)
        )

    if status == "not_contacted":
        nominees = nominees.filter(
            outreach_contacted=False
        )
    elif status == "contacted":
        nominees = nominees.filter(
            outreach_contacted=True
        )
    elif status == "responded":
        nominees = nominees.filter(
            outreach_responded=True
        )
    elif status == "authorized":
        nominees = nominees.filter(
            outreach_authorized=True
        )
    else:
        status = "all"

    nominees = nominees.select_related(
        "category"
    ).order_by("name", "category__name", "pk")

    page = Paginator(nominees, 25).get_page(
        request.GET.get("page")
    )

    enabled = getattr(
        settings,
        "NOMINEE_ACTIVATION_ENABLED",
        False,
    )

    rows = [
        {
            "nominee": nominee,
            "website_url": safe_public_url(
                nominee.website
            ),
            "social_url": safe_public_url(
                nominee.social_link
            ),

            "notice": (
                build_outreach_notice(nominee)
                if enabled else ""
            ),
        }
        for nominee in page.object_list
    ]

    return render(
        request,
        "ballot/nominee_outreach_dashboard.html",
        {
            "rows": rows,
            "page": page,
            "query": query,
            "status": status,
            "totals": totals,
            "activity_form": OutreachActivityForm(),
            "activation_enabled": enabled,
        },
    )


@never_cache
@outreach_required
@csrf_protect
@require_http_methods(["POST"])
def record_nominee_outreach(request):
    nominee = get_object_or_404(
        eligible_outreach_nominees(),
        pk=request.POST.get("nominee_id", ""),
    )

    form = OutreachActivityForm(request.POST)

    if form.is_valid():
        NomineeOutreachActivity.objects.create(
            nominee=nominee,
            contacted_by=request.user,
            channel=form.cleaned_data["channel"],
            status=form.cleaned_data["status"],
            notes=form.cleaned_data["notes"],
        )

        messages.success(
            request,
            "Outreach activity recorded."
        )
    else:
        messages.error(
            request,
            "Invalid outreach activity. Please try again."
        )

    return redirect(
        reverse("nominee_outreach_dashboard")
    )
