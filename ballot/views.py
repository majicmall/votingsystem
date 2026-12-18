from __future__ import annotations
from django.http import HttpResponse
from .forms import EventSubmissionForm
from .models import AtlsHottestEvent, EventPromotionOrder, EventPromotionRate, EventPromotionOrder
from django.urls import reverse
from io import BytesIO
# ballot/views.py
import logging

import csv
import json
import uuid
import stripe

from django.conf import settings as django_settings
from django.templatetags.static import static
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from decimal import Decimal

logger = logging.getLogger(__name__)
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse,  JsonResponse, HttpResponse, JsonResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.html import escape
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

from .forms import AssociationProfileForm, CategoryRequestForm, NomineePhotoForm, NomineeProfileForm, NomineeSignupForm, SelfNominationCheckInForm
from .models import (
    AssociationMembership,
    AssociationProfile,
    BallotSettings,
    Category,
    CommunicationPreference,
    NominationCategoryRequest,
    NominationLedger,
    Nominee,
    SelfNominationCheckIn,
    Vote,
    VotingCampaign,
)
from ballot.email_utils import absolute_url, extract_category_names_from_object, send_nominee_approved_email
from .services import approve_category_request, deny_category_request


CONFIRMATION_AD_MESSAGE = """
Sponsored Message:
ATL's Hottest Awards supporters help keep the culture moving. Watch for featured offers, sponsor announcements, and red-carpet updates from ATL's Hottest Awards.
"""


def _active_campaign_for_write():
    """
    Resolve the one and only awards cycle that owns a new
    nomination/vote record.

    New write operations must have exactly one explicitly active
    campaign. Historical records are never assigned here.

    Fail closed:
    - zero active campaigns -> stop
    - multiple active campaigns -> stop
    """
    campaigns = list(
        VotingCampaign.objects
        .filter(is_active_campaign=True)
        .order_by("pk")[:2]
    )

    if not campaigns:
        raise RuntimeError(
            "No active VotingCampaign is configured for this write."
        )

    if len(campaigns) > 1:
        raise RuntimeError(
            "Multiple active VotingCampaign records are configured. "
            "Exactly one active campaign is required for writes."
        )

    return campaigns[0]


def _active_voting_campaign_for_write():
    """
    Return the one active campaign only when voting is currently open.

    Vote writes fail closed when:
    - campaign configuration is invalid
    - voting is manually disabled
    - voting has not started
    - voting has ended
    """
    campaign = _active_campaign_for_write()

    if not campaign.is_voting_open:
        raise RuntimeError(
            "Voting is not open for the active VotingCampaign."
        )

    return campaign


def _active_nomination_campaign_for_write():
    """
    Return the one active campaign only when nominations are enabled.

    Nomination writes fail closed when:
    - campaign configuration is invalid
    - nominations are disabled
    """
    campaign = _active_campaign_for_write()

    if not campaign.nominations_enabled:
        raise RuntimeError(
            "Nominations are disabled for the active VotingCampaign."
        )

    return campaign


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _user_can_manage_nominee(user, nominee):
    if not user.is_authenticated:
        return False
    if user.is_staff:
        return True
    membership = AssociationMembership.objects.filter(
        user=user,
        nominee=nominee,
        is_active=True,
    ).first()
    return bool(
        membership and membership.has_management_access
    )


def _send_vote_confirmation(email, saved_votes):
    if not email or not saved_votes:
        return

    vote_lines = [f"- {vote['category']}: {vote['nominee']}" for vote in saved_votes]
    vote_items_html = "".join(
        f"<li><strong>{vote['category']}</strong>: {vote['nominee']}</li>"
        for vote in saved_votes
    )

    text_message = "\n".join(
        [
            "ATL's Hottest Awards",
            "",
            "Thank you for voting.",
            "",
            "Your vote has been recorded for:",
            *vote_lines,
            "",
            "Important note: each voter may vote once per category per email address.",
            "",
            CONFIRMATION_AD_MESSAGE.strip(),
            "",
            "Thank you for supporting ATL's Hottest Awards.",
        ]
    )

    html_message = f"""
    <div style="margin:0;padding:0;background:#050505;color:#ffffff;font-family:Georgia,serif;">
      <div style="max-width:680px;margin:0 auto;padding:26px;">
        <div style="border:1px solid #ffd76a;border-radius:24px;overflow:hidden;background:linear-gradient(135deg,#000000,#3a0610);box-shadow:0 0 28px rgba(255,215,106,0.25);">
          <div style="padding:28px;background:linear-gradient(135deg,#000000,#7d0616 55%,#000000);border-bottom:1px solid rgba(255,215,106,0.55);">
            <p style="margin:0 0 8px;color:#ffd76a;letter-spacing:3px;text-transform:uppercase;font-weight:bold;">Official Vote Confirmation</p>
            <h1 style="margin:0;color:#ffffff;font-size:34px;line-height:1.05;text-shadow:0 0 18px rgba(255,215,106,0.45);">ATL's Hottest Awards</h1>
          </div>

          <div style="padding:28px;">
            <p style="font-size:18px;line-height:1.6;color:#ffffff;">Thank you for voting. Your vote has been recorded.</p>

            <div style="margin:20px 0;padding:18px;border:1px solid rgba(255,215,106,0.45);border-radius:18px;background:rgba(0,0,0,0.38);">
              <h2 style="margin:0 0 12px;color:#ffd76a;">Your Recorded Vote</h2>
              <ul style="margin:0;padding-left:20px;color:#ffffff;line-height:1.7;">
                {vote_items_html}
              </ul>
            </div>

            <p style="color:#f5dca0;line-height:1.6;"><strong>Voting rule:</strong> each voter may vote once per category per email address.</p>

            <div style="margin-top:24px;padding:18px;border:1px solid rgba(215,25,53,0.7);border-radius:18px;background:linear-gradient(135deg,rgba(215,25,53,0.24),rgba(0,0,0,0.35));">
              <p style="margin:0 0 8px;color:#ffd76a;letter-spacing:2px;text-transform:uppercase;font-weight:bold;">Sponsored Message</p>
              <p style="margin:0;color:#ffffff;line-height:1.6;">ATL's Hottest Awards supporters help keep the culture moving. Watch for featured offers, sponsor announcements, and red-carpet updates from ATL's Hottest Awards.</p>
            </div>

            <p style="margin-top:24px;color:#ffffff;">Thank you for supporting ATL's Hottest Awards.</p>
          </div>
        </div>
      </div>
    </div>
    """

    try:
        email_msg = EmailMultiAlternatives(
            subject="Your ATL's Hottest Awards vote was received",
            body=text_message,
            from_email=django_settings.DEFAULT_FROM_EMAIL,
            to=[email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=True)
    except Exception:
        pass



def _category_voting_eligible(category, campaign):
    """Check whether a category meets the automatic voting requirements."""
    if not campaign or not category.is_active or category.voting_hold:
        return False

    return (
        Nominee.objects.filter(
            campaign=campaign,
            category=category,
            is_active=True,
            deleted_at__isnull=True,
            approval_status=Nominee.APPROVAL_APPROVED,
        ).count() >= 5
    )


def _create_vote(email, category, nominee, request):
    try:
        validate_email(email)
    except ValidationError:
        raise ValueError("Please enter a valid email address.")

    campaign = _active_voting_campaign_for_write()

    if not _category_voting_eligible(category, campaign):
        raise ValueError("Voting is not open for this category.")

    if nominee.campaign_id != campaign.pk:
        raise ValueError(
            "Nominee does not belong to the active voting campaign."
        )

    if (
        nominee.category_id != category.pk
        or not nominee.is_active
        or nominee.deleted_at is not None
        or nominee.approval_status != Nominee.APPROVAL_APPROVED
    ):
        raise ValueError("This nominee is not eligible to receive votes.")

    return Vote.objects.create(
        email=email,
        category=category,
        nominee=nominee,
        campaign=campaign,
        ip_address=_client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
    )


@require_http_methods(["GET"])
def landing_page(request):
    ballot_settings = BallotSettings.get_solo()
    ballot_campaign = _active_campaign_for_write()

    featured_categories = []
    for category in Category.objects.for_ballot(campaign=ballot_campaign)[:6]:
        nominees = list(getattr(category, "prefetched_nominees", []))
        featured_categories.append(
            {
                "category": category,
                "nominee_count": len(nominees),
                "preview_nominees": nominees[:3],
            }
        )

    return render(
        request,
        "ballot/landing.html",
        {
            "settings": ballot_settings,
            "featured_categories": featured_categories,
        },
    )



@require_http_methods(["GET"])
def nomination_thank_you(request, nominee_id=None):
    nominees = []

    # Preferred path: nominee IDs stored immediately after successful submission.
    session_ids = request.session.get("last_nomination_ids") or []
    if session_ids:
        nominees = list(Nominee.objects.filter(pk__in=session_ids))
        nominee_order = {pk: i for i, pk in enumerate(session_ids)}
        nominees.sort(key=lambda item: nominee_order.get(item.pk, 999))

    # Backward-compatible path for older slug/numeric thank-you URLs.
    if not nominees and nominee_id:
        if str(nominee_id).isdigit():
            nominee = Nominee.objects.filter(pk=int(nominee_id)).first()
            if nominee:
                nominees = [nominee]

        if not nominees:
            nominee_field_names = {field.name for field in Nominee._meta.get_fields()}
            if "nominee_id" in nominee_field_names:
                nominee = Nominee.objects.filter(nominee_id=nominee_id).first()
                if nominee:
                    nominees = [nominee]

    if not nominees:
        return redirect("nominee_signup")

    nominee = nominees[0]

    category_names = []
    for item in nominees:
        category = getattr(item, "category", None)
        if category:
            category_names.append(str(getattr(category, "name", category)))

        categories = getattr(item, "categories", None)
        if categories is not None and hasattr(categories, "all"):
            category_names.extend([str(getattr(cat, "name", cat)) for cat in categories.all()])

    category_names = list(dict.fromkeys([name for name in category_names if name]))

    return render(request, "ballot/nomination_thank_you.html", {
        "nominee": nominee,
        "nominees": nominees,
        "category_names": category_names,
    })

@require_POST
@csrf_protect
def submit_votes(request):

    closed = voting_closed_response(request)
    if closed:
        return closed

    ballot_settings = BallotSettings.get_solo()

    if not ballot_settings.is_active():
        status = ballot_settings.status_label()
        message = "Voting is not available right now."
        if status == "paused":
            message = "Voting is temporarily paused."
        elif status == "scheduled":
            message = "Voting has not started yet."
        elif status in ("ended", "stopped"):
            message = "Voting has ended."
        return JsonResponse({"message": message, "status": status}, status=403)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except json.JSONDecodeError:
        return JsonResponse({"message": "Invalid vote data."}, status=400)

    email = (payload.get("email") or "").strip().lower()
    selections = payload.get("selections") or {}

    if not email:
        return JsonResponse({"message": "Email is required."}, status=400)

    if not isinstance(selections, dict) or not selections:
        return JsonResponse({"message": "Please select at least one nominee."}, status=400)

    voting_campaign = _active_voting_campaign_for_write()

    saved = []
    skipped = []
    errors = []

    for category_slug, nominee_id in selections.items():
        try:
            category = Category.objects.get(slug=category_slug, is_active=True)
            nominee = Nominee.objects.get(
                id=nominee_id,
                category=category,
                campaign=voting_campaign,
                is_active=True,
                approval_status=Nominee.APPROVAL_APPROVED,
                deleted_at__isnull=True,
            )
        except (Category.DoesNotExist, Nominee.DoesNotExist):
            errors.append({"category": category_slug, "message": "Invalid nominee selection."})
            continue

        try:
            _create_vote(email, category, nominee, request)
            saved.append({"category": category.name, "nominee": nominee.name})
        except IntegrityError:
            skipped.append({"category": category.name, "message": "Already voted in this category."})
        except ValueError as exc:
            errors.append({"category": category.name, "message": str(exc)})

    if saved:
        _send_vote_confirmation(email, saved)

    return JsonResponse(
        {
            "message": "Your vote has been recorded." if saved else "No new votes were recorded.",
            "saved": saved,
            "skipped": skipped,
            "errors": errors,
        }
    )


@require_http_methods(["GET", "POST"])
@csrf_protect
def nominee_detail(request, nominee_id):
    nominee = get_object_or_404(
        Nominee.objects.select_related("category"),
        id=nominee_id,
        is_active=True,
        deleted_at__isnull=True,
        approval_status=Nominee.APPROVAL_APPROVED,
    )

    voting_context = get_voting_status_context()
    voting_campaign = voting_context.get("active_campaign")
    category = nominee.category

    category_voting_open = (
        bool(voting_campaign)
        and voting_campaign.is_voting_open
        and nominee.campaign_id == voting_campaign.pk
        and _category_voting_eligible(category, voting_campaign)
        and BallotSettings.get_solo().is_active()
    )

    category_voting_hold = category.voting_hold
    category_needs_nominees = (
        not category_voting_hold
        and not _category_voting_eligible(category, voting_campaign)
    )

    nominee_url = f"{django_settings.SITE_URL}{reverse('nominee_detail', kwargs={'nominee_id': nominee.id})}"
    nominee_image_url = (
        f"{django_settings.SITE_URL}{nominee.photo.url}"
        if nominee.photo
        else f"{django_settings.SITE_URL}{static('ballot/img/atl_hottest_hero_banner.png')}"
    )

    return render(
        request,
        "ballot/nominee_detail.html",
        {
            **voting_context,
            "nominee": nominee,
            "category_voting_open": category_voting_open,
            "category_voting_hold": category_voting_hold,
            "category_needs_nominees": category_needs_nominees,
            "nominee_url": nominee_url,
            "nominee_image_url": nominee_image_url,
        },
    )


@require_http_methods(["GET"])
def nominee_qr_code(request, nominee_id):
    nominee = get_object_or_404(
        Nominee,
        id=nominee_id,
        is_active=True,
        approval_status=Nominee.APPROVAL_APPROVED,
    )

    import qrcode

    nominee_url = f"{django_settings.SITE_URL}{reverse('nominee_detail', kwargs={'nominee_id': nominee.id})}"

    img = qrcode.make(nominee_url)

    buffer = BytesIO()
    img.save(buffer, format="PNG")
    buffer.seek(0)

    return HttpResponse(buffer.getvalue(), content_type="image/png")


@require_POST
@csrf_protect
def vote_nominee(request, nominee_id):

    closed = voting_closed_response(request)
    if closed:
        return closed

    ballot_settings = BallotSettings.get_solo()

    voting_campaign = _active_voting_campaign_for_write()

    nominee = get_object_or_404(
        Nominee.objects.select_related("category"),
        id=nominee_id,
        campaign=voting_campaign,
        is_active=True,
        approval_status=Nominee.APPROVAL_APPROVED,
        deleted_at__isnull=True,
    )

    email = (request.POST.get("email") or "").strip().lower()

    if not ballot_settings.is_active():
        messages.error(request, f"Voting is currently {ballot_settings.status_label()}.")
        return redirect("nominee_detail", nominee_id=nominee.id)

    if not email:
        messages.error(request, "Email is required to vote.")
        return redirect("nominee_detail", nominee_id=nominee.id)

    try:
        _create_vote(email, nominee.category, nominee, request)
        saved = [{"category": nominee.category.name, "nominee": nominee.name}]
        _send_vote_confirmation(email, saved)
        request.session["vote_thank_you"] = {
            "email": email,
            "nominee": nominee.name,
            "category": nominee.category.name,
        }
        messages.success(
            request,
            f"Thank you for your vote. A special message is waiting for you at {email}.",
        )
    except ValueError as exc:
        messages.error(request, str(exc))
    except IntegrityError:
        messages.warning(
            request,
            f"This email has already voted in {nominee.category.name}. One vote per category per email address.",
        )

    return redirect("nominee_detail", nominee_id=nominee.id)


@require_http_methods(["GET", "POST"])
@csrf_protect
def signup(request):
    if request.user.is_authenticated:
        return redirect("assoc_dashboard")

    form = UserCreationForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Account created. Please log in.")
        return redirect("login")

    return render(request, "ballot/signup.html", {"form": form})


@require_http_methods(["GET", "POST"])
@csrf_protect
def nominee_upload(request, token):
    nominee = get_object_or_404(Nominee, upload_token=token, is_active=True)
    form = NomineePhotoForm(request.POST or None, request.FILES or None)

    if request.method == "POST" and form.is_valid():
        nominee.photo = form.cleaned_data["photo"]
        nominee.photo_submitted_at = timezone.now()
        nominee.save(update_fields=["photo", "photo_submitted_at", "updated_at"])
        return render(request, "ballot/nominee_upload_success.html", {"nominee": nominee})

    return render(request, "ballot/nominee_upload.html", {"nominee": nominee, "form": form})


@require_http_methods(["GET"])
def association_signup(request):
    return render(request, "ballot/association_signup.html")


@require_http_methods(["GET", "POST"])
@csrf_protect
def association_join(request):
    if not request.user.is_authenticated:
        return render(request, "ballot/association_join.html")

    if request.method == "POST":
        nominee_id = (request.POST.get("nominee_id") or "").strip()
        nominee = get_object_or_404(Nominee, id=nominee_id, is_active=True)

        membership, created = AssociationMembership.objects.get_or_create(
            user=request.user,
            nominee=nominee,
            defaults={"is_active": False},
        )

        if membership.has_management_access:
            messages.success(request, "You already have access to manage this nominee.")
        elif created:
            messages.success(request, "Request submitted. Staff can approve it in admin.")
        else:
            messages.info(request, "Your request is already pending.")

        return redirect("assoc_dashboard")

    nominees = Nominee.objects.filter(is_active=True).select_related("category").order_by("name")
    return render(request, "ballot/association_join.html", {"nominees": nominees})


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
def association_dashboard(request):
    profile, _created = AssociationProfile.objects.get_or_create(
        user=request.user,
        defaults={
            "full_name": request.user.get_full_name() or request.user.get_username(),
            "notification_email": request.user.email,
        },
    )

    profile_form = AssociationProfileForm(
        request.POST or None,
        request.FILES or None,
        instance=profile,
    )

    if request.method == "POST" and request.POST.get("form_name") == "association_profile":
        if profile_form.is_valid():
            profile_form.save()
            messages.success(request, "Your association member profile has been updated.")
            return redirect("assoc_dashboard")

    memberships = (
        AssociationMembership.objects.filter(user=request.user)
        .select_related("nominee", "nominee__category")
        .order_by("nominee__name")
    )

    active_memberships = []
    pending_memberships = []
    for membership in memberships:
        if membership.has_management_access:
            active_memberships.append(membership)
        else:
            pending_memberships.append(membership)

    return render(
        request,
        "ballot/association_dashboard.html",
        {
            "profile": profile,
            "profile_form": profile_form,
            "active_memberships": active_memberships,
            "pending_memberships": pending_memberships,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
def association_nominee_edit(request, nominee_id):
    nominee = get_object_or_404(Nominee, id=nominee_id)

    if not _user_can_manage_nominee(request.user, nominee):
        messages.error(request, "You do not have permission to edit this nominee.")
        return redirect("assoc_dashboard")

    form = NomineeProfileForm(request.POST or None, request.FILES or None, instance=nominee)

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Nominee profile updated.")
        return redirect("assoc_dashboard")

    return render(request, "ballot/association_nominee_edit.html", {"nominee": nominee, "form": form})


@login_required
@require_POST
@csrf_protect
def association_nominee_regen_link(request, nominee_id):
    nominee = get_object_or_404(Nominee, id=nominee_id)

    if not _user_can_manage_nominee(request.user, nominee):
        messages.error(request, "You do not have permission to regenerate this link.")
        return redirect("assoc_dashboard")

    nominee.upload_token = uuid.uuid4()
    nominee.save(update_fields=["upload_token", "updated_at"])
    messages.success(request, "Upload link regenerated.")
    return redirect("assoc_dashboard")


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
def request_categories(request, nominee_id):
    nominee = get_object_or_404(Nominee, id=nominee_id, is_active=True)

    if not _user_can_manage_nominee(request.user, nominee):
        messages.error(request, "You do not have permission to request categories for this nominee.")
        return redirect("assoc_dashboard")

    form = CategoryRequestForm(nominee, request.POST or None)

    if request.method == "POST" and form.is_valid():
        created_count = 0

        for category in form.cleaned_data["categories"]:
            _req, created = NominationCategoryRequest.objects.get_or_create(
                requester=request.user,
                source_nominee=nominee,
                target_category=category,
                defaults={"status": NominationCategoryRequest.STATUS_PENDING},
            )
            if created:
                created_count += 1

        if created_count:
            messages.success(request, f"Submitted {created_count} category request(s).")
        else:
            messages.info(request, "Those category requests already exist.")

        return redirect("assoc_dashboard")

    return render(request, "ballot/request_categories.html", {"nominee": nominee, "form": form})


@login_required
@require_POST
@csrf_protect
def association_nominee_delete(request, nominee_id):
    nominee = get_object_or_404(Nominee, id=nominee_id)

    if not _user_can_manage_nominee(request.user, nominee):
        messages.error(request, "You do not have permission to archive this nominee.")
        return redirect("assoc_dashboard")

    nominee.archive()
    messages.success(request, "Nominee archived.")
    return redirect("assoc_dashboard")


def send_nomination_confirmation_email(nominator_name, nominator_email, nominee_name, category_names, request=None):
    """
    Sends a confirmation email to the person who submitted a nomination.
    Email delivery errors are logged but never block the nomination flow.
    """
    nominator_email = (nominator_email or "").strip()
    if not nominator_email:
        logger.warning("Nomination confirmation skipped because nominator_email was blank.")
        return False

    display_name = (nominator_name or "ATL's Hottest Fan").strip()
    nominee_name = (nominee_name or "your nominee").strip()
    categories_text = ", ".join(category_names or []) or "submitted category"

    subject = "Thank You For Nominating ATL's Hottest"

    plain_message = f"""Hi {display_name},

Thank you for nominating ATL's Hottest.

Nominee:
{nominee_name}

Category / Categories:
{categories_text}

Your nomination has been received and will be reviewed by the ATL's Hottest Awards Association team.

Advertise with ATL's Hottest and connect your brand with Atlanta culture, events, media, marketplace opportunities, awards, rewards, and more.

ATL's Hottest Awards Association
"""

    html_message = f"""
    <div style="font-family:Arial,sans-serif;background:#070707;color:#ffffff;padding:28px;border-radius:18px;">
      <h1 style="color:#ffd76a;margin:0 0 14px;">Thank You For Nominating!</h1>
      <p>Hi {display_name},</p>
      <p>Your nomination has been received and will be reviewed by the ATL's Hottest Awards Association team.</p>

      <div style="margin:22px 0;padding:18px;border:1px solid #ffd76a;border-radius:14px;background:#140207;">
        <p style="margin:0 0 8px;color:#ffd76a;font-weight:bold;">Nominee</p>
        <p style="margin:0 0 16px;font-size:20px;font-weight:bold;">{nominee_name}</p>

        <p style="margin:0 0 8px;color:#ffd76a;font-weight:bold;">Category / Categories</p>
        <p style="margin:0;font-size:18px;font-weight:bold;">{categories_text}</p>
      </div>

      <p style="font-size:18px;font-weight:bold;color:#ffd76a;">
        Advertise with ATL's Hottest.
      </p>

      <p>ATL's Hottest Awards Association</p>
    </div>
    """

    from_email = (
        getattr(django_settings, "DEFAULT_FROM_EMAIL", None)
        or getattr(django_settings, "EMAIL_HOST_USER", None)
        or "noreply@atlshottestawards.com"
    )

    try:
        email = EmailMultiAlternatives(
            subject=subject,
            body=plain_message,
            from_email=from_email,
            to=[nominator_email],
        )
        email.attach_alternative(html_message, "text/html")
        sent_count = email.send(fail_silently=False)
        logger.info("Nomination confirmation email sent to %s. Result=%s", nominator_email, sent_count)
        return sent_count
    except Exception:
        logger.exception("Nomination confirmation email failed for %s", nominator_email)
        return False



def build_nomination_genre_blocks(form):
    """
    Organize the form's actual bound category checkbox widgets by Genre.

    This preserves Django's checked state, submitted values, validation
    errors, and future database-driven categories.
    """
    genre_order = [
        "Entertainment",
        "Events",
        "Venues",
        "Media",
        "Personalities",
        "Professionals",
        "Fashion & Beauty",
        "Community",
        "Icons / Legends / VIPs",
    ]

    category_queryset = form.fields["categories"].queryset

    categories_by_pk = {
        str(category.pk): category
        for category in category_queryset
    }

    grouped = {}

    for checkbox in form["categories"]:
        value = str(checkbox.data.get("value", ""))
        category = categories_by_pk.get(value)

        if category is None:
            continue

        genre = (getattr(category, "group", "") or "Other").strip()

        grouped.setdefault(genre, []).append({
            "category": category,
            "checkbox": checkbox,
        })

    blocks = []

    for genre in genre_order:
        items = grouped.pop(genre, [])

        if items:
            blocks.append({
                "genre": genre,
                "categories": items,
            })

    for genre in sorted(grouped):
        blocks.append({
            "genre": genre,
            "categories": grouped[genre],
        })

    return blocks


@require_http_methods(["GET"])
def iam_atls_hottest(request):
    """
    Public I AM ATL's Hottest Proclamation & Check-In experience.

    This page is the nominee-facing gateway for people proclaiming
    themselves ATL's Hottest. Submitting the Check-In does not create
    an official Nominee record; submissions remain subject to review.
    """
    checkin_form = SelfNominationCheckInForm()

    return render(
        request,
        "ballot/iam_atls_hottest.html",
        {
            "checkin_form": checkin_form,
            "genre_blocks": build_nomination_genre_blocks(checkin_form),
        },
    )


@require_http_methods(["POST"])
@csrf_protect
def self_nomination_checkin(request):
    """
    Receive an I AM ATL's Hottest Check-In.

    A Check-In remains pending until ATL's Hottest staff reviews it.
    No official Nominee record is created by this public submission.
    """
    form = SelfNominationCheckInForm(request.POST, request.FILES)

    if not form.is_valid():
        messages.error(
            request,
            "Please correct the Check-In information below.",
        )

        return render(
            request,
            "ballot/iam_atls_hottest.html",
            {
                "checkin_form": form,
                "show_checkin_errors": True,
                "genre_blocks": build_nomination_genre_blocks(form),
            },
            status=400,
        )

    checkin = form.save(commit=False)

    # Public Check-Ins always enter the review queue as pending.
    checkin.status = SelfNominationCheckIn.STATUS_PENDING

    # Promotional communications are optional and independent
    # from transactional Check-In / approval communications.
    if checkin.communications_consent:
        checkin.communications_consent_at = timezone.now()
        checkin.communications_consent_version = "2026-09-v1"
    else:
        checkin.communications_consent_at = None
        checkin.communications_consent_version = ""

    checkin.save()

    # An explicit promotional opt-in updates the current email-level
    # preference. Leaving the box unchecked does not revoke an earlier
    # authorization; withdrawal is handled separately.
    if checkin.communications_consent:
        preference, _ = CommunicationPreference.objects.get_or_create(
            email=checkin.email.strip().lower(),
        )
        preference.grant_marketing_consent(
            version=checkin.communications_consent_version,
        )

    # Save selected categories only after the Check-In record exists.
    form.save_m2m()

    messages.success(
        request,
        (
            "Your I AM ATL's Hottest Check-In was received. "
            "Your Check-In is pending review and does not automatically "
            "place you on the official ATL's Hottest ballot."
        ),
    )

    return redirect("iam_atls_hottest")


def nominee_signup(request):

    from django.conf import settings as nomination_settings

    if not nomination_settings.PUBLIC_NOMINEE_SUBMISSIONS_ENABLED:
        return redirect("ballot")

    # Nomination Security Shield: reject automated honeypot submissions.
    from ballot.nomination_security import nomination_honeypot_triggered

    if nomination_honeypot_triggered(request):
        from django.http import HttpResponseBadRequest
        return HttpResponseBadRequest("Invalid nomination submission.")

    # Nomination Security Shield: verify Turnstile before processing submissions.
    if request.method == "POST":
        from ballot.nomination_security import verify_nomination_turnstile
        if not verify_nomination_turnstile(request):
            from django.http import HttpResponseBadRequest
            return HttpResponseBadRequest("Nomination verification failed.")

    form = NomineeSignupForm(request.POST or None, request.FILES or None)

    if request.method == "POST" and form.is_valid():
        nominee_name = form.cleaned_data["nominee_name"].strip()
        photo = form.cleaned_data.get("photo")
        photo_name = getattr(photo, "name", "") if photo else ""
        photo_bytes = photo.read() if photo else None
        if photo and hasattr(photo, "seek"):
            photo.seek(0)
        created_nominees = []
        nomination_campaign = _active_nomination_campaign_for_write()

        for category in form.cleaned_data["categories"]:
            nominee = Nominee.find_identity_match(
                category=category,
                campaign=nomination_campaign,
                name=nominee_name,
                contact_email=form.cleaned_data.get("contact_email", ""),
                social_link=form.cleaned_data.get("social_link", ""),
                website=form.cleaned_data.get("website", ""),
            )

            if nominee is None:
                nominee = Nominee.objects.create(
                    name=nominee_name,
                    category=category,
                    campaign=nomination_campaign,
                    website=form.cleaned_data.get("website", ""),
                    social_link=form.cleaned_data.get("social_link", ""),
                    contact_email=form.cleaned_data.get("contact_email", ""),
                    nominator_name=form.cleaned_data.get("nominator_name", ""),
                    nominator_email=form.cleaned_data.get("nominator_email", ""),
                    photo_submitted_at=timezone.now() if photo else None,
                    approval_status=Nominee.APPROVAL_PENDING,
                    is_active=True,
                )

            # If nominee already existed, still keep latest nominator/contact info.
            nominee.website = form.cleaned_data.get("website") or nominee.website
            nominee.social_link = form.cleaned_data.get("social_link") or nominee.social_link
            nominee.contact_email = form.cleaned_data.get("contact_email", nominee.contact_email)
            nominee.nominator_name = form.cleaned_data.get("nominator_name", nominee.nominator_name)
            nominee.nominator_email = form.cleaned_data.get("nominator_email", nominee.nominator_email)

            if photo_bytes and photo_name:
                nominee.photo.save(photo_name, ContentFile(photo_bytes), save=False)
                nominee.photo_submitted_at = timezone.now()

            # Approval safeguard:
            # A later fan nomination must never knock an already-approved
            # nominee/category back into Pending Review.
            if nominee.approval_status != Nominee.APPROVAL_APPROVED:
                nominee.approval_status = Nominee.APPROVAL_PENDING

            nominee.is_active = True
            nominee.save()

            # Preserve each fan's nomination as a separate recognition.
            # The same normalized email can count only once for the same
            # nominee/category. Duplicate submissions do not interrupt the
            # existing public nomination flow.
            nominator_email = (
                form.cleaned_data.get("nominator_email", "") or ""
            ).strip().lower()

            NominationLedger.objects.get_or_create(
                nominator_email=nominator_email,
                nominee=nominee,
                category=category,
                campaign=nomination_campaign,
                defaults={
                    "nominator_name": form.cleaned_data.get("nominator_name", ""),
                    "submitted_nominee_name": nominee_name,
                    "communications_consent": form.cleaned_data.get(
                        "communications_consent",
                        False,
                    ),
                },
            )

            created_nominees.append(nominee)

            # Explicit nomination-form consent grants the current
            # email-level promotional preference. An unchecked box does
            # not revoke an earlier authorization.
            if (
                form.cleaned_data.get("communications_consent", False)
                and nominator_email
            ):
                preference, _ = CommunicationPreference.objects.get_or_create(
                    email=nominator_email,
                )
                preference.grant_marketing_consent(
                    version="2026-09-v1",
                )

            if request.user.is_authenticated:
                AssociationMembership.objects.get_or_create(
                    user=request.user,
                    nominee=nominee,
                    defaults={"is_active": False},
                )

        messages.success(
            request,
            "Nominee submitted. Staff will review and approve before it appears on the ballot.",
        )

        request.session["last_nomination_ids"] = [nom.pk for nom in created_nominees]
        request.session.modified = True

        confirmation_category_names = []
        for item in created_nominees:
            category = getattr(item, "category", None)
            if category:
                confirmation_category_names.append(str(getattr(category, "name", category)))

        confirmation_category_names = list(dict.fromkeys([name for name in confirmation_category_names if name]))

        # Send the nominator a confirmation receipt.
        # Delivery failures are handled inside the helper and never block submission.
        send_nomination_confirmation_email(
            nominator_name=form.cleaned_data.get("nominator_name", ""),
            nominator_email=form.cleaned_data.get("nominator_email", ""),
            nominee_name=nominee_name,
            category_names=confirmation_category_names,
            request=request,
        )


        return redirect("nomination_thank_you")

    from django.conf import settings
    from ballot.nomination_security import nomination_turnstile_enabled
    return render(
        request,
        "ballot/nominee_signup.html",
        {
            "form": form,
            "genre_blocks": build_nomination_genre_blocks(form),
            "nomination_turnstile_enabled": nomination_turnstile_enabled(),
            "nomination_turnstile_site_key": getattr(settings, "NOMINATION_TURNSTILE_SITE_KEY", ""),
        },
    )

@staff_member_required
@require_http_methods(["GET"])
def staff_dashboard(request):
    pending_requests = (
        NominationCategoryRequest.objects.filter(status=NominationCategoryRequest.STATUS_PENDING)
        .select_related("requester", "source_nominee", "target_category")
        .order_by("-created_at")
    )

    pending_memberships = (
        AssociationMembership.objects.filter(is_active=False)
        .select_related("user", "nominee", "nominee__category")
        .order_by("-created_at")
    )

    results_campaign = _active_campaign_for_write()
    tallies = list(
        Vote.objects
        .filter(campaign=results_campaign)
        .tallies()
    )

    return render(
        request,
        "ballot/staff_dashboard.html",
        {
            "pending_requests": pending_requests,
            "pending_memberships": pending_memberships,
            "tallies": tallies,
        },
    )


@staff_member_required
@require_POST
@csrf_protect
def staff_request_approve(request, req_id):
    req = get_object_or_404(NominationCategoryRequest, id=req_id)
    approve_category_request(req)
    messages.success(request, "Category request approved.")
    return redirect("staff_dashboard")


@staff_member_required
@require_POST
@csrf_protect
def staff_request_deny(request, req_id):
    req = get_object_or_404(NominationCategoryRequest, id=req_id)
    deny_category_request(req)
    messages.success(request, "Category request denied.")
    return redirect("staff_dashboard")


@staff_member_required
@require_http_methods(["GET"])
def tallies_json(request):
    results_campaign = _active_campaign_for_write()
    data = {}

    for row in (
        Vote.objects
        .filter(campaign=results_campaign)
        .tallies()
    ):
        category_slug = row["category__slug"]
        data.setdefault(
            category_slug,
            {
                "category": row["category__name"],
                "nominees": [],
            },
        )
        data[category_slug]["nominees"].append(
            {
                "nominee_id": row["nominee__id"],
                "nominee": row["nominee__name"],
                "votes": row["count"],
            }
        )

    return JsonResponse({"generated_at": timezone.now().isoformat(), "categories": data})


@staff_member_required
@require_http_methods(["GET"])
def export_votes_csv(request):
    results_campaign = _active_campaign_for_write()
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="atl_hottest_vote_tallies.csv"'

    writer = csv.writer(response)
    writer.writerow(["category_slug", "category_name", "nominee_id", "nominee_name", "votes"])

    for row in (
        Vote.objects
        .filter(campaign=results_campaign)
        .tallies()
    ):
        writer.writerow(
            [
                row["category__slug"],
                row["category__name"],
                row["nominee__id"],
                row["nominee__name"],
                row["count"],
            ]
        )

    return response


@require_http_methods(["GET", "POST"])
@csrf_protect
def upload_test(request):
    return render(request, "ballot/upload_test.html")


@require_POST
@csrf_protect
def logout_then_home(request):
    logout(request)
    return redirect("/")



def healthz(request):
    return JsonResponse({"status": "ok", "app": "atlshottestawards"})


@require_http_methods(["GET"])
def ballot_category_view(request, category_slug):
    settings_obj, _created = BallotSettings.objects.get_or_create(pk=1)

    category = get_object_or_404(Category, slug=category_slug, is_active=True)
    ballot_campaign = _active_campaign_for_write()

    nominees = list(
        Nominee.objects.filter(
            campaign=ballot_campaign,
            category=category,
            is_active=True,
            approval_status=Nominee.APPROVAL_APPROVED,
            deleted_at__isnull=True,
        ).order_by("name")
    )

    category_voting_open = (
        bool(ballot_campaign)
        and ballot_campaign.is_voting_open
        and _category_voting_eligible(category, ballot_campaign)
        and BallotSettings.get_solo().is_active()
    )

    placeholder_count = max(0, 6 - len(nominees))
    selections = request.session.get("ballot_selections", {})
    selected_nominee_id = selections.get(category.slug)

    return render(
        request,
        "ballot/ballot_category.html",
        {
            "settings": settings_obj,
            "category": category,
            "nominees": nominees,
            "placeholder_count": placeholder_count,
            "placeholders": range(placeholder_count),
            "selected_nominee_id": selected_nominee_id,
            "category_voting_open": category_voting_open,
            "category_voting_hold": category.voting_hold,
            "category_needs_nominees": not category.voting_hold and len(nominees) < 5,
        },
    )


@require_http_methods(["POST"])
@csrf_protect
def select_ballot_nominee(request, category_slug, nominee_id):

    closed = voting_closed_response(request)
    if closed:
        return closed

    voting_campaign = _active_voting_campaign_for_write()

    category = get_object_or_404(Category, slug=category_slug, is_active=True)

    if not _category_voting_eligible(category, voting_campaign):
        messages.error(request, "Voting is not open for this category yet.")
        return redirect("ballot_category", category_slug=category.slug)

    nominee = get_object_or_404(
        Nominee,
        id=nominee_id,
        category=category,
        campaign=voting_campaign,
        is_active=True,
        approval_status=Nominee.APPROVAL_APPROVED,
        deleted_at__isnull=True,
    )

    selections = request.session.get("ballot_selections", {})
    selections[category.slug] = nominee.id
    request.session["ballot_selections"] = selections
    request.session.modified = True

    messages.success(request, f"You selected {nominee.name} for {category.name}.")

    action = request.POST.get("next_action", "review")

    if action == "continue":
        return redirect("ballot")

    return redirect("ballot_review")


@require_http_methods(["GET"])
def ballot_review(request):

    closed = voting_closed_response(request)
    if closed:
        return closed

    voting_campaign = _active_voting_campaign_for_write()

    settings_obj, _created = BallotSettings.objects.get_or_create(pk=1)

    selections = request.session.get("ballot_selections", {})
    review_items = []

    categories = Category.objects.filter(is_active=True).order_by("sort_order", "name")

    for category in categories:
        if not _category_voting_eligible(category, voting_campaign):
            continue

        nominee_id = selections.get(category.slug)
        if not nominee_id:
            continue

        nominee = Nominee.objects.filter(
            id=nominee_id,
            category=category,
            campaign=voting_campaign,
            is_active=True,
            approval_status=Nominee.APPROVAL_APPROVED,
            deleted_at__isnull=True,
        ).first()

        if nominee:
            review_items.append(
                {
                    "category": category,
                    "nominee": nominee,
                }
            )

    return render(
        request,
        "ballot/ballot_review.html",
        {
            "settings": settings_obj,
            "review_items": review_items,
        },
    )


@require_http_methods(["POST"])
@csrf_protect
def submit_final_ballot(request):

    closed = voting_closed_response(request)
    if closed:
        return closed

    settings_obj, _created = BallotSettings.objects.get_or_create(pk=1)

    if settings_obj.status_label() != "active":
        messages.error(request, "Voting is not active yet. Please return when official voting opens.")
        return redirect("ballot_review")

    voter_email = request.POST.get("email", "").strip().lower()

    if not voter_email:
        messages.error(request, "Please enter your email address before submitting your final ballot.")
        return redirect("ballot_review")

    try:
        validate_email(voter_email)
    except ValidationError:
        messages.error(request, "Please enter a valid email address.")
        return redirect("ballot_review")

    selections = request.session.get("ballot_selections", {})

    if not selections:
        messages.error(request, "Please select at least one nominee before submitting your final ballot.")
        return redirect("ballot")

    voting_campaign = _active_voting_campaign_for_write()

    submitted_votes = []
    duplicate_votes = []
    unavailable_votes = []

    for category_slug, nominee_id in selections.items():
        category = Category.objects.filter(slug=category_slug, is_active=True).first()

        if not category:
            continue

        if not _category_voting_eligible(category, voting_campaign):
            unavailable_votes.append(category.name)
            continue

        nominee = Nominee.objects.filter(
            id=nominee_id,
            category=category,
            campaign=voting_campaign,
            is_active=True,
            approval_status=Nominee.APPROVAL_APPROVED,
            deleted_at__isnull=True,
        ).first()

        if not nominee:
            unavailable_votes.append(category.name)
            continue

        vote, created = Vote.objects.get_or_create(
            email=voter_email,
            category=category,
            campaign=voting_campaign,
            defaults={
                "nominee": nominee,
                "ip_address": _client_ip(request),
                "user_agent": request.META.get("HTTP_USER_AGENT", ""),
            },
        )

        if created:
            submitted_votes.append(
                {
                    "category": category,
                    "nominee": nominee,
                }
            )
        else:
            duplicate_votes.append(
                {
                    "category": category,
                    "nominee": vote.nominee,
                }
            )

    confirmation_payload = {
        "email": voter_email,
        "submitted_votes": [
            {"category": item["category"].name, "nominee": item["nominee"].name}
            for item in submitted_votes
        ],
        "duplicate_votes": [
            {"category": item["category"].name, "nominee": item["nominee"].name}
            for item in duplicate_votes
        ],
        "unavailable_votes": unavailable_votes,
    }

    request.session["ballot_confirmation"] = confirmation_payload
    request.session["ballot_selections"] = {}
    request.session.modified = True

    if submitted_votes or duplicate_votes:
        _send_final_ballot_confirmation(voter_email, submitted_votes, duplicate_votes)

    return redirect("ballot_confirmation")


@require_http_methods(["GET"])
def ballot_confirmation(request):
    confirmation = request.session.get("ballot_confirmation")

    return render(
        request,
        "ballot/ballot_confirmation.html",
        {
            "confirmation": confirmation,
        },
    )


def _send_final_ballot_confirmation(voter_email, submitted_votes, duplicate_votes=None):
    duplicate_votes = duplicate_votes or []

    submitted_lines = "\n".join(
        f"- {item['category'].name}: {item['nominee'].name}"
        for item in submitted_votes
    ) or "- No new votes were recorded."

    duplicate_lines = "\n".join(
        f"- {item['category'].name}: already recorded for {item['nominee'].name}"
        for item in duplicate_votes
    )

    duplicate_section = (
        f"\nPreviously recorded votes:\n{duplicate_lines}\n"
        if duplicate_lines
        else ""
    )

    subject = "Your ATL's Hottest Awards ballot was received"

    text_body = f"""ATL's Hottest Awards

Thank you for voting.

Your final ballot has been received for:
{submitted_lines}
{duplicate_section}
Important voting rule:
Each voter may vote once per category per email address.

Awards information:
Your ballot has been received and recorded according to the current voting rules.

Special message:
You've Been Chosen...

Keep this confirmation for your records.

Thank you for supporting ATL's Hottest Awards.
"""

    submitted_html = "".join(
        f"<li><strong>{item['category'].name}</strong>: {item['nominee'].name}</li>"
        for item in submitted_votes
    ) or "<li>No new votes were recorded.</li>"

    duplicate_html = "".join(
        f"<li><strong>{item['category'].name}</strong>: already recorded for {item['nominee'].name}</li>"
        for item in duplicate_votes
    )

    duplicate_html_section = (
        f"""
        <div style="margin:20px 0;padding:18px;border:1px solid rgba(255,215,106,0.35);border-radius:18px;background:rgba(0,0,0,0.3);">
          <h2 style="margin:0 0 12px;color:#ffd76a;">Previously Recorded Votes</h2>
          <ul style="margin:0;padding-left:20px;color:#ffffff;line-height:1.7;">{duplicate_html}</ul>
        </div>
        """
        if duplicate_html
        else ""
    )

    html_body = f"""
    <div style="margin:0;padding:0;background:#050505;color:#ffffff;font-family:Georgia,serif;">
      <div style="max-width:720px;margin:0 auto;padding:28px;">
        <div style="border:1px solid #ffd76a;border-radius:24px;overflow:hidden;background:linear-gradient(135deg,#000000,#3a0610);box-shadow:0 0 28px rgba(255,215,106,0.25);">
          <div style="padding:28px;background:linear-gradient(135deg,#000000,#7d0616 55%,#000000);border-bottom:1px solid rgba(255,215,106,0.55);">
            <p style="margin:0 0 8px;color:#ffd76a;letter-spacing:3px;text-transform:uppercase;font-weight:bold;">Official Ballot Confirmation</p>
            <h1 style="margin:0;color:#ffffff;font-size:34px;line-height:1.05;">ATL's Hottest Awards</h1>
          </div>

          <div style="padding:28px;">
            <p style="font-size:18px;line-height:1.6;color:#ffffff;">Thank you for voting. Your final ballot has been received.</p>

            <div style="margin:20px 0;padding:18px;border:1px solid rgba(255,215,106,0.45);border-radius:18px;background:rgba(0,0,0,0.38);">
              <h2 style="margin:0 0 12px;color:#ffd76a;">Your Recorded Ballot</h2>
              <ul style="margin:0;padding-left:20px;color:#ffffff;line-height:1.7;">{submitted_html}</ul>
            </div>

            {duplicate_html_section}

            <div style="margin:20px 0;padding:18px;border:1px solid rgba(215,25,53,0.7);border-radius:18px;background:linear-gradient(135deg,rgba(215,25,53,0.24),rgba(0,0,0,0.35));">
              <p style="margin:0 0 8px;color:#ffd76a;letter-spacing:2px;text-transform:uppercase;font-weight:bold;">You've Been Chosen...</p>
              <p style="margin:0;color:#ffffff;line-height:1.6;">Keep this confirmation for your records.</p>
            </div>

            <p style="color:#f5dca0;line-height:1.6;"><strong>Voting rule:</strong> each voter may vote once per category per email address.</p>
            <p style="color:#ffffff;">Your ballot has been received and recorded according to the current voting rules.</p>
          </div>
        </div>
      </div>
    </div>
    """

    email = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=getattr(django_settings, "DEFAULT_FROM_EMAIL", "noreply@localhost"),
        to=[voter_email],
    )
    email.attach_alternative(html_body, "text/html")
    email.send(fail_silently=True)
@require_http_methods(["GET"])
def atl_tv(request):
    return render(request, "ballot/atl_tv.html")

def _send_real_nominee_approval_email(request_obj, nominee_obj=None, temporary_password=None):
    """
    Send polished nominee approval email from staff approval flow.

    This function is intentionally defensive because request/nominee field names
    can differ across versions of the app.
    """
    obj = nominee_obj or request_obj

    to_email = (
        getattr(request_obj, "contact_email", None)
        or getattr(request_obj, "email", None)
        or getattr(request_obj, "nominee_email", None)
        or getattr(obj, "contact_email", None)
        or getattr(obj, "email", None)
        or ""
    )

    if not to_email:
        return

    nominee_name = (
        getattr(obj, "display_name", None)
        or getattr(obj, "name", None)
        or getattr(obj, "nominee_name", None)
        or getattr(request_obj, "display_name", None)
        or getattr(request_obj, "name", None)
        or getattr(request_obj, "nominee_name", None)
        or "Nominee"
    )

    username = to_email

    categories = []
    for source in [request_obj, nominee_obj]:
        if source is None:
            continue
        for category_name in extract_category_names_from_object(source):
            if category_name not in categories:
                categories.append(category_name)

    nominee_url = None
    try:
        if nominee_obj and hasattr(nominee_obj, "get_absolute_url"):
            nominee_url = absolute_url(nominee_obj.get_absolute_url())
        elif nominee_obj and getattr(nominee_obj, "slug", None):
            nominee_url = absolute_url(f"/nominee/{nominee_obj.slug}/")
    except Exception:
        nominee_url = None

    send_nominee_approved_email(
        to_email=to_email,
        nominee_name=nominee_name,
        username=username,
        temporary_password=temporary_password,
        categories=categories,
        login_url=absolute_url("/accounts/login/"),
        dashboard_url=absolute_url("/association/dashboard/"),
        nominee_url=nominee_url,
    )




# =========================================================
# ATL's Hottest Advertise Command Center
# Powered By The MajesticMall Megaverse Advertising Platform
# =========================================================

def billboard_click(request, ad_id):
    from django.shortcuts import get_object_or_404, redirect

    from .models import BillboardAd, BillboardAdEvent

    ad = get_object_or_404(
        BillboardAd,
        pk=ad_id,
        is_active=True,
    )

    BillboardAdEvent.objects.create(
        ad=ad,
        event_type=BillboardAdEvent.EVENT_CLICK,
        placement=ad.placement,
    )

    if ad.destination_url:
        return redirect(ad.destination_url)

    return redirect(
        f"/advertise/?placement={ad.placement}"
    )


def advertise_command_center(request):
    from django.contrib import messages
    from django.shortcuts import render, redirect
    from .forms import AdvertisingInquiryForm
    from .models import AdvertisingInquiry

    if request.method == "POST":
        form = AdvertisingInquiryForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                form.save()
                return redirect("advertise_thank_you")
            except Exception as exc:
                messages.error(request, f"Your inquiry could not be submitted yet: {exc}")
        else:
            messages.error(request, "Please review the form and try again.")
    else:
        requested_placement = request.GET.get("placement", "").strip()

        valid_placements = {
            value
            for value, _label in AdvertisingInquiry.PLACEMENT_CHOICES
        }

        initial = {}

        if (
            requested_placement in valid_placements
            and requested_placement
            != AdvertisingInquiry.PLACEMENT_FULL_CAMPAIGN
        ):
            initial["requested_placements"] = [
                requested_placement
            ]

        form = AdvertisingInquiryForm(initial=initial)

    return render(request, "ballot/advertise_command_center.html", {"form": form})


def advertise_thank_you(request):
    from django.shortcuts import render
    return render(request, "ballot/advertise_thank_you.html")


# =========================================================
# ATL'S HOTTEST AUTOPILOT MEMBERSHIP VIEWS
# =========================================================

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.utils import timezone


def membership_plans(request):
    plans = (
        MembershipPlan.objects
        .filter(is_active=True)
        .prefetch_related("benefits", "rewards")
        .order_by("display_order", "price", "name")
    )

    current_membership = None
    if request.user.is_authenticated:
        current_membership = getattr(request.user, "atl_membership", None)

    return render(request, "ballot/membership_plans.html", {
        "plans": plans,
        "current_membership": current_membership,
    })


def membership_plan_detail(request, slug):
    plan = get_object_or_404(
        MembershipPlan.objects.prefetch_related("benefits", "rewards"),
        slug=slug,
        is_active=True,
    )

    current_membership = None
    if request.user.is_authenticated:
        current_membership = getattr(request.user, "atl_membership", None)

    return render(request, "ballot/membership_plan_detail.html", {
        "plan": plan,
        "current_membership": current_membership,
    })


@login_required
def choose_membership_plan(request, slug):
    plan = get_object_or_404(MembershipPlan, slug=slug, is_active=True)

    membership, created = UserMembership.objects.get_or_create(
        user=request.user,
        defaults={
            "plan": plan,
            "status": "active" if plan.is_free else "pending",
            "started_at": timezone.now() if plan.is_free else None,
        }
    )

    if not created:
        membership.plan = plan
        membership.status = "active" if plan.is_free else "pending"
        if plan.is_free and not membership.started_at:
            membership.started_at = timezone.now()
        membership.save()

    # Temporary autopilot payment bridge:
    # If the plan has an external payment URL, send them there.
    # Later we replace this with Stripe/PayPal/Coinbase checkout.
    if not plan.is_free and plan.external_checkout_url:
        return redirect(plan.external_checkout_url)

    return redirect("membership_dashboard")


@login_required
def membership_dashboard(request):
    membership = getattr(request.user, "atl_membership", None)

    return render(request, "ballot/membership_dashboard.html", {
        "membership": membership,
    })


# =========================================================
# ATL'S HOTTEST AUTOPILOT MEMBERSHIP VIEWS
# =========================================================

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.utils import timezone
from .models import MembershipPlan, MembershipBenefit, MembershipReward, UserMembership
from .models import VotingCampaign


def membership_plans(request):
    plans = (
        MembershipPlan.objects
        .filter(is_active=True)
        .prefetch_related("benefits", "rewards")
        .order_by("display_order", "price", "name")
    )

    current_membership = None
    if request.user.is_authenticated:
        current_membership = getattr(request.user, "atl_membership", None)

    return render(request, "ballot/membership_plans.html", {
        "plans": plans,
        "current_membership": current_membership,
    })


def membership_plan_detail(request, slug):
    plan = get_object_or_404(
        MembershipPlan.objects.prefetch_related("benefits", "rewards"),
        slug=slug,
        is_active=True,
    )

    current_membership = None
    if request.user.is_authenticated:
        current_membership = getattr(request.user, "atl_membership", None)

    return render(request, "ballot/membership_plan_detail.html", {
        "plan": plan,
        "current_membership": current_membership,
    })


@login_required
def choose_membership_plan(request, slug):
    plan = get_object_or_404(MembershipPlan, slug=slug, is_active=True)

    membership, created = UserMembership.objects.get_or_create(
        user=request.user,
        defaults={
            "plan": plan,
            "status": "active" if plan.is_free else "pending",
            "started_at": timezone.now() if plan.is_free else None,
        }
    )

    if not created:
        membership.plan = plan
        membership.status = "active" if plan.is_free else "pending"
        if plan.is_free and not membership.started_at:
            membership.started_at = timezone.now()
        membership.save()

    # Temporary autopilot payment bridge:
    # If the plan has an external payment URL, send them there.
    # Later we replace this with Stripe/PayPal/Coinbase checkout.
    if not plan.is_free and plan.external_checkout_url:
        return redirect(plan.external_checkout_url)

    return redirect("membership_dashboard")


@login_required
def membership_dashboard(request):
    membership = getattr(request.user, "atl_membership", None)

    return render(request, "ballot/membership_dashboard.html", {
        "membership": membership,
    })


# =========================================================
# VOTING CAMPAIGN CONTROL HELPERS
# =========================================================

def get_active_voting_campaign():
    return (
        VotingCampaign.objects
        .filter(is_active_campaign=True)
        .order_by("-created_at")
        .first()
    )


def is_voting_currently_open():
    try:
        campaign = get_active_voting_campaign()
    except Exception:
        # SECURITY: fail closed if campaign state cannot be verified.
        # A database/configuration failure must never enable vote-changing actions.
        return False, None

    # SECURITY: no configured active campaign means voting is closed.
    if campaign is None:
        return False, None

    return campaign.is_voting_open, campaign



def get_voting_status_context():
    voting_open, campaign = is_voting_currently_open()
    return {
        "voting_open": voting_open,
        "active_campaign": campaign,
    }


def voting_closed_response(request):
    voting_open, campaign = is_voting_currently_open()

    if voting_open:
        return None

    return render(request, "ballot/voting_closed.html", {
        "campaign": campaign,
    })




def visible_category_queryset():
    """
    Return public-facing categories only.
    Hides old archived categories from the ballot pages.
    """
    from .models import Category

    qs = Category.objects.all()
    field_names = {field.name for field in Category._meta.fields}

    if "is_active" in field_names:
        qs = qs.filter(is_active=True)
    elif "active" in field_names:
        qs = qs.filter(active=True)
    elif "is_public" in field_names:
        qs = qs.filter(is_public=True)

    qs = qs.exclude(name__istartswith="Archived - ")

    order_fields = []
    if "group" in field_names:
        order_fields.append("group")
    if "sort_order" in field_names:
        order_fields.append("sort_order")
    elif "display_order" in field_names:
        order_fields.append("display_order")
    if "name" in field_names:
        order_fields.append("name")

    if order_fields:
        qs = qs.order_by(*order_fields)

    return qs


# =========================================================
# CLEAN BALLOT PREVIEW VIEW
# Ensures /ballot/ always shows categories while voting is closed.
# =========================================================

@require_http_methods(["GET"])
def ballot_view(request):
    """
    Public ballot overview.

    Categories remain visible while voting is closed for preview purposes,
    but nominee counts and restored selections are always isolated to the
    single active awards cycle.
    """
    ballot_campaign = _active_campaign_for_write()

    try:
        settings_obj, _created = BallotSettings.objects.get_or_create(pk=1)
    except Exception:
        settings_obj = None

    categories = list(visible_category_queryset())
    selections = request.session.get("ballot_selections", {})

    category_blocks = []

    for category in categories:
        approved_count = Nominee.objects.filter(
            campaign=ballot_campaign,
            category=category,
            is_active=True,
            deleted_at__isnull=True,
            approval_status=Nominee.APPROVAL_APPROVED,
        ).count()

        selected_nominee = None
        selected_nominee_id = selections.get(category.slug)

        if selected_nominee_id:
            selected_nominee = Nominee.objects.filter(
                id=selected_nominee_id,
                campaign=ballot_campaign,
                category=category,
                is_active=True,
                deleted_at__isnull=True,
                approval_status=Nominee.APPROVAL_APPROVED,
            ).first()

        category_blocks.append({
            "category": category,
            "approved_count": approved_count,
            "selected_nominee": selected_nominee,
        })

    genre_order = [
        "Entertainment",
        "Events",
        "Venues",
        "Media",
        "Personalities",
        "Professionals",
        "Fashion & Beauty",
        "Community",
        "Icons / Legends / VIPs",
    ]

    genre_blocks = []

    for genre in genre_order:
        genre_categories = [
            category
            for category in categories
            if category.group == genre
        ]

        if genre_categories:
            genre_blocks.append({
                "name": genre,
                "categories": genre_categories,
            })

    # Future-proofing:
    # If a new genre is added later, active categories still appear.
    known_genres = set(genre_order)

    extra_genres = sorted({
        category.group
        for category in categories
        if category.group and category.group not in known_genres
    })

    for genre in extra_genres:
        genre_categories = [
            category
            for category in categories
            if category.group == genre
        ]

        if genre_categories:
            genre_blocks.append({
                "name": genre,
                "categories": genre_categories,
            })

    return render(request, "ballot/ballot.html", {
        "categories": categories,
        "genre_blocks": genre_blocks,
        "category_blocks": category_blocks,
        "selections": selections,
        "settings": settings_obj,
    })


# =========================================================
# HOME / LANDING VIEW SAFETY ALIAS
# Restores homepage route after URL cleanup.
# =========================================================

def landing(request):
    return render(request, "ballot/landing.html")


# =========================================================
# ATL'S HOTTEST MEMBERSHIP PAYMENT CENTER
# Sends paid package selections to a payment/intake center.
# =========================================================

def membership_payment_center(request, slug):
    from django.shortcuts import get_object_or_404, render
    from .models import MembershipPlan

    plan = get_object_or_404(
        MembershipPlan.objects.prefetch_related("benefits", "rewards"),
        slug=slug,
        is_active=True,
    )

    return render(request, "ballot/membership_payment_center.html", {
        "plan": plan,
    })


@login_required
def choose_membership_plan(request, slug):
    from django.shortcuts import get_object_or_404, redirect
    from .models import MembershipPlan, UserMembership

    plan = get_object_or_404(MembershipPlan, slug=slug, is_active=True)

    # Free plans can still activate immediately.
    if plan.is_free:
        UserMembership.objects.update_or_create(
            user=request.user,
            defaults={
                "plan": plan,
                "status": "active",
                "payment_reference": "free-plan",
            },
        )
        return redirect("membership_dashboard")

    # Paid plans now go to the Payment Center first.
    return redirect("membership_payment_center", slug=plan.slug)


# =========================================================
# ATL'S HOTTEST MARKETPLACE
# Merchandise, badges, add-ons, advertising bundles, and member upgrades.
# =========================================================

def atls_hottest_marketplace_entrance(request):
    return render(request, "ballot/marketplace_entrance.html")


def atls_hottest_marketplace(request):
    marketplace_departments = [
        {
            "symbol": "AH",
            "kicker": "Official Collection",
            "name": "Official ATL’s Hottest Shop",
            "description": "Official ATL’s Hottest merchandise, recognition items, branded collections, gifts, and signature releases.",
            "status": "Opening Soon",
        },
        {
            "symbol": "✦",
            "kicker": "Style District",
            "name": "Fashion & Beauty",
            "description": "Discover Atlanta Metro fashion, designers, boutiques, beauty brands, stylists, barbers, and personal care businesses.",
            "status": "Opening Soon",
        },
        {
            "symbol": "◆",
            "kicker": "Taste Atlanta Metro",
            "name": "Food & Dining",
            "description": "Explore restaurants, chefs, food businesses, dining experiences, menus, local favorites, and future delivery options.",
            "status": "Opening Soon",
        },
        {
            "symbol": "♫",
            "kicker": "Sound Of The City",
            "name": "Music",
            "description": "Enter a destination for artists, releases, music merchandise, performances, media, and Atlanta Metro sound.",
            "status": "Opening Soon",
        },
        {
            "symbol": "B",
            "kicker": "Stories & Knowledge",
            "name": "Books & Authors",
            "description": "Discover authors, books, signed editions, new releases, literary experiences, and Atlanta Metro voices.",
            "status": "Opening Soon",
        },
        {
            "symbol": "T",
            "kicker": "Go Experience It",
            "name": "Tickets & Experiences",
            "description": "Discover events, attractions, performances, special experiences, and future ATL’s Hottest ticketing.",
            "status": "Opening Soon",
        },
        {
            "symbol": "A",
            "kicker": "Made In The ATL",
            "name": "Creators & Art",
            "description": "Explore creators, artists, original work, creative products, collaborations, and cultural experiences.",
            "status": "Opening Soon",
        },
        {
            "symbol": "ATL",
            "kicker": "Atlanta Metro Commerce",
            "name": "Local Businesses & Services",
            "description": "Find businesses, professionals, service providers, entrepreneurs, and organizations serving Atlanta Metro.",
            "status": "Opening Soon",
        },
        {
            "symbol": "AD",
            "kicker": "Be Seen",
            "name": "Advertising & Promotion",
            "description": "Access ATL’s Hottest advertising, billboard opportunities, promotional packages, sponsorships, and visibility tools.",
            "status": "Available",
            "url_name": "advertise_command_center",
        },
        {
            "symbol": "M",
            "kicker": "Build Your Presence",
            "name": "Seller & Merchant Services",
            "description": "Tools and opportunities for businesses, sellers, creators, and future merchants building their presence in the Shopping World.",
            "status": "Opening Soon",
        },
    ]

    return render(request, "ballot/atls_hottest_marketplace.html", {
        "marketplace_departments": marketplace_departments,
    })


def about_atls_hottest(request):
    return render(request, "ballot/about_atls_hottest.html")


def events_whats_happening(request):
    approved_events = AtlsHottestEvent.objects.filter(status="approved").order_by("starts_at", "title")

    live_today_events = approved_events.filter(show_today=True)
    featured_events = approved_events.filter(is_featured=True)
    regular_events = approved_events.filter(category="events")
    festival_events = approved_events.filter(category="festivals")
    nightlife_events = approved_events.filter(category="nightlife")
    promotion_events = approved_events.filter(category="special_promotions")

    return render(request, "ballot/events_whats_happening.html", {
        "today_date": timezone.localdate(),
        "timezone_label": "Eastern Time",
        "approved_events": approved_events,
        "live_today_events": live_today_events,
        "featured_events": featured_events,
        "regular_events": regular_events,
        "festival_events": festival_events,
        "nightlife_events": nightlife_events,
        "promotion_events": promotion_events,
    })


def event_submit(request):
    if request.method == "POST":
        form = EventSubmissionForm(request.POST, request.FILES)
        if form.is_valid():
            event = form.save(commit=False)
            event.status = "pending"
            event.save()
            messages.success(request, "Your event has been submitted for review.")
            return redirect("event_submitted", slug=event.slug)
    else:
        form = EventSubmissionForm()

    return render(request, "ballot/event_submit.html", {"form": form})


SAMPLE_EVENT_CARDS = {
    "today-downtown-atl-spotlight": {
        "category": "What’s Happening Today",
        "title": "Downtown ATL Spotlight",
        "location": "Downtown Atlanta",
        "time": "Today • Featured",
        "description": "A daily spotlight for what to do, where to go, and what is happening around Downtown ATL today.",
        "details": "This daily feature is designed to help visitors discover what is happening around Atlanta today, including entertainment, food, culture, business, nightlife, community activities, and special promotions. As the events marketplace grows, this page can update daily with approved events and featured promotions.",
    },
    "today-midtown-social": {
        "category": "What’s Happening Today",
        "title": "Midtown Social Picks",
        "location": "Midtown Atlanta",
        "time": "Today • Evening",
        "description": "Featured restaurants, lounges, networking moments, and entertainment options around Midtown.",
        "details": "Midtown Social Picks will highlight same-day experiences, including restaurants, lounges, art spaces, live entertainment, and promotional offers. This becomes a strong daily discovery lane for locals and visitors.",
    },
    "today-buckhead-night-out": {
        "category": "What’s Happening Today",
        "title": "Buckhead Night Out",
        "location": "Buckhead",
        "time": "Today • Nightlife",
        "description": "A daily nightlife and upscale social spotlight for Buckhead events and promotions.",
        "details": "Buckhead Night Out can feature lounges, restaurants, nightlife, VIP experiences, happy hours, sponsor activations, and premium promotions happening today.",
    },
    "today-family-friendly-atl": {
        "category": "What’s Happening Today",
        "title": "Family-Friendly ATL",
        "location": "Metro Atlanta",
        "time": "Today • All Day",
        "description": "Family activities, community events, festivals, youth programs, and daytime experiences.",
        "details": "Family-Friendly ATL gives parents and families a daily place to discover safe, fun, and community-centered activities around the city.",
    },
    "today-special-promotions": {
        "category": "What’s Happening Today",
        "title": "Today’s Special Promotions",
        "location": "ATL Area Businesses",
        "time": "Today • Limited Time",
        "description": "Daily deals, restaurant specials, ticket promos, grand openings, and sponsor campaigns.",
        "details": "Today’s Special Promotions is built for businesses, sponsors, restaurants, venues, and event creators who want same-day attention for limited-time offers.",
    },

    "atl-culture-mixer": {
        "category": "Events",
        "title": "ATL Culture Mixer",
        "location": "Downtown ATL",
        "time": "Coming Soon",
        "description": "Networking, music, creators, and business connections in one high-energy ATL setting.",
        "details": "A sample event slot for a future ATL Culture Mixer. This can become a live event page with event images, tickets, QR code sharing, sponsor placement, and full event details.",
    },
    "red-carpet-showcase": {
        "category": "Events",
        "title": "Red Carpet Showcase",
        "location": "Midtown",
        "time": "Coming Soon",
        "description": "A spotlight experience for creators, entertainers, media personalities, and brands.",
        "details": "A sample event slot for red carpet-style experiences, premieres, creator showcases, and sponsor activations.",
    },
    "business-power-hour": {
        "category": "Events",
        "title": "Business Power Hour",
        "location": "Buckhead",
        "time": "Coming Soon",
        "description": "Professional meet-up for entrepreneurs, founders, service providers, and community leaders.",
        "details": "A sample event slot for business networking, entrepreneurship, professional development, and community leadership events.",
    },
    "creator-pop-up-night": {
        "category": "Events",
        "title": "Creator Pop-Up Night",
        "location": "Westside ATL",
        "time": "Coming Soon",
        "description": "Local creators, vendors, artists, food, music, and live audience engagement.",
        "details": "A sample event slot for creators, vendors, artists, and pop-up marketplace experiences.",
    },
    "community-spotlight": {
        "category": "Events",
        "title": "Community Spotlight",
        "location": "Metro ATL",
        "time": "Coming Soon",
        "description": "A family-friendly gathering highlighting nonprofits, leaders, resources, and local heroes.",
        "details": "A sample event slot for community programs, nonprofit activations, resources, and family-friendly events.",
    },

    "atl-food-fest": {
        "category": "Festivals",
        "title": "ATL Food Fest",
        "location": "Outdoor Venue",
        "time": "Coming Soon",
        "description": "Restaurants, chefs, food trucks, tastings, music, and cultural flavor across the city.",
        "details": "A sample festival page for food festivals, tastings, chef showcases, and restaurant sponsor promotions.",
    },
    "independent-film-fest": {
        "category": "Festivals",
        "title": "Independent Film Fest",
        "location": "Theater District",
        "time": "Coming Soon",
        "description": "Screenings, panels, filmmakers, actors, directors, and red carpet moments.",
        "details": "A sample festival page for film screenings, panels, premieres, filmmakers, actors, and media coverage.",
    },
    "music-in-the-city": {
        "category": "Festivals",
        "title": "Music In The City",
        "location": "ATL Stage",
        "time": "Coming Soon",
        "description": "Live performances, DJs, bands, artists, stages, and sponsor activations.",
        "details": "A sample festival page for music events, concerts, artist lineups, sponsor stages, and live performances.",
    },
    "arts-culture-fest": {
        "category": "Festivals",
        "title": "Arts & Culture Fest",
        "location": "Arts District",
        "time": "Coming Soon",
        "description": "Visual artists, galleries, creative vendors, fashion, dance, and cultural showcases.",
        "details": "A sample festival page for art, culture, fashion, dance, galleries, and creative community events.",
    },
    "family-fun-festival": {
        "category": "Festivals",
        "title": "Family Fun Festival",
        "location": "Park Venue",
        "time": "Coming Soon",
        "description": "Kid-friendly entertainment, games, food, community resources, and live performances.",
        "details": "A sample festival page for family entertainment, youth activities, games, food, and community resources.",
    },

    "atl-after-dark": {
        "category": "Nightlife",
        "title": "ATL After Dark",
        "location": "Lounge",
        "time": "Coming Soon",
        "description": "Music, lounge energy, DJs, VIP sections, and premium nightlife experiences.",
        "details": "A sample nightlife page for lounges, DJs, VIP experiences, sponsor moments, and premium nightlife promotions.",
    },
    "comedy-cocktails": {
        "category": "Nightlife",
        "title": "Comedy & Cocktails",
        "location": "Comedy Room",
        "time": "Coming Soon",
        "description": "Stand-up comedy, hosted entertainment, drinks, music, and grown-folks energy.",
        "details": "A sample nightlife page for comedy nights, host events, drinks, music, and entertainment promotions.",
    },
    "celebrity-host-night": {
        "category": "Nightlife",
        "title": "Celebrity Host Night",
        "location": "Club Venue",
        "time": "Coming Soon",
        "description": "Featured host, live DJ, red carpet photos, sponsor moments, and VIP promotions.",
        "details": "A sample nightlife page for celebrity-hosted events, clubs, VIP packages, sponsor placements, and promotions.",
    },
    "open-mic-live": {
        "category": "Nightlife",
        "title": "Open Mic Live",
        "location": "Live Room",
        "time": "Coming Soon",
        "description": "Poets, singers, comedians, spoken word artists, and live audience voting energy.",
        "details": "A sample nightlife page for open mic events, talent showcases, spoken word, singers, comedians, and live audience moments.",
    },
    "rooftop-social": {
        "category": "Nightlife",
        "title": "Rooftop Social",
        "location": "Rooftop",
        "time": "Coming Soon",
        "description": "Skyline views, music, cocktails, networking, brand activations, and nightlife culture.",
        "details": "A sample nightlife page for rooftop events, skyline socials, networking, cocktails, and sponsor activations.",
    },

    "grand-opening-promo": {
        "category": "Special Promotions",
        "title": "Grand Opening Promo",
        "location": "Business Launch",
        "time": "Coming Soon",
        "description": "Promote a new restaurant, boutique, studio, lounge, office, or ATL business launch.",
        "details": "A sample promotion page for grand openings, new businesses, launch events, ribbon cuttings, and local campaigns.",
    },
    "restaurant-special": {
        "category": "Special Promotions",
        "title": "Restaurant Special",
        "location": "Food Promo",
        "time": "Coming Soon",
        "description": "Featured dining offers, brunch specials, happy hour campaigns, and food promotions.",
        "details": "A sample promotion page for restaurants, brunch specials, happy hours, dining offers, and food campaigns.",
    },
    "ticket-deal": {
        "category": "Special Promotions",
        "title": "Ticket Deal",
        "location": "Ticket Promo",
        "time": "Coming Soon",
        "description": "Limited-time event ticket promotions, early bird offers, VIP upgrades, and giveaways.",
        "details": "A sample promotion page for limited-time ticket deals, early bird pricing, VIP packages, giveaways, and event upgrades.",
    },
    "product-launch": {
        "category": "Special Promotions",
        "title": "Product Launch",
        "location": "Brand Promo",
        "time": "Coming Soon",
        "description": "Launch a brand, product, service, fashion line, album, book, or creative release.",
        "details": "A sample promotion page for brands, products, services, fashion, books, albums, and creator releases.",
    },
    "sponsor-spotlight": {
        "category": "Special Promotions",
        "title": "Sponsor Spotlight",
        "location": "Sponsor Promo",
        "time": "Coming Soon",
        "description": "Featured sponsor campaign, community partnership, nonprofit drive, or special offer.",
        "details": "A sample promotion page for sponsor campaigns, nonprofit drives, brand partnerships, and featured offers.",
    },
}


def sample_event_detail(request, slug):
    event = SAMPLE_EVENT_CARDS.get(slug)

    if event is None:
        raise Http404("Sample event not found.")

    return render(request, "ballot/sample_event_detail.html", {
        "event": event,
        "slug": slug,
        "today_date": timezone.localdate(),
        "timezone_label": "Eastern Time",
    })



def event_submitted(request, slug):
    event = get_object_or_404(AtlsHottestEvent, slug=slug)
    return render(request, "ballot/event_submitted.html", {
        "event": event,
        "event_url": request.build_absolute_uri(reverse("event_detail", kwargs={"slug": event.slug})),
    })


def event_detail(request, slug):
    event = get_object_or_404(AtlsHottestEvent, slug=slug)

    if event.status != "approved" and not request.user.is_staff:
        messages.info(request, "This event has been submitted and is pending review.")

    return render(request, "ballot/event_detail.html", {
        "event": event,
        "event_url": request.build_absolute_uri(reverse("event_detail", kwargs={"slug": event.slug})),
    })


def event_qr_code(request, slug):
    event = get_object_or_404(AtlsHottestEvent, slug=slug)

    import qrcode

    event_url = request.build_absolute_uri(reverse("event_detail", kwargs={"slug": event.slug}))
    img = qrcode.make(event_url)

    buffer = BytesIO()
    img.save(buffer, format="PNG")
    buffer.seek(0)

    return HttpResponse(buffer.getvalue(), content_type="image/png")


# ============================================================
# ATL'S HOTTEST - MOBILE EVENT APPROVAL CENTER
# ============================================================

@staff_member_required
def event_approval_center(request):
    selected_status = request.GET.get("status", "pending")

    valid_statuses = {"pending", "approved", "rejected", "all"}
    if selected_status not in valid_statuses:
        selected_status = "pending"

    events = AtlsHottestEvent.objects.all()

    if selected_status != "all":
        events = events.filter(status=selected_status)

    events = events.order_by("-submitted_at", "starts_at")

    counts = {
        "pending": AtlsHottestEvent.objects.filter(status="pending").count(),
        "approved": AtlsHottestEvent.objects.filter(status="approved").count(),
        "rejected": AtlsHottestEvent.objects.filter(status="rejected").count(),
        "all": AtlsHottestEvent.objects.count(),
    }

    # ---------------------------------------------------------
    # 008-G: EVENT PROMOTION REVENUE COMMAND
    # ---------------------------------------------------------
    # Promotion orders are intentionally separate from event
    # approval. Revenue totals only count verified Stripe-paid
    # customer orders. Complimentary promotions never count as
    # collected revenue.
    promotion_orders = (
        EventPromotionOrder.objects
        .select_related("event")
        .order_by("-created_at")
    )

    from django.db.models import Sum
    from django.db.models.functions import Coalesce
    from decimal import Decimal

    money_orders = promotion_orders.filter(
        is_complimentary=False,
        stripe_payment_status="paid",
        paid_at__isnull=False,
    )

    collected_revenue = money_orders.aggregate(
        total=Coalesce(
            Sum("quoted_amount"),
            Decimal("0.00"),
        )
    )["total"]

    awaiting_payment_revenue = promotion_orders.filter(
        status="awaiting_payment",
        is_complimentary=False,
    ).aggregate(
        total=Coalesce(
            Sum("quoted_amount"),
            Decimal("0.00"),
        )
    )["total"]

    revenue_metrics = {
        "collected_revenue": collected_revenue,
        "awaiting_payment_revenue": awaiting_payment_revenue,
        "paid_orders": money_orders.count(),
        "awaiting_payment_orders": promotion_orders.filter(
            status="awaiting_payment",
            is_complimentary=False,
        ).count(),
        "active_promotions": promotion_orders.filter(
            status="activated",
        ).count(),
        "completed_promotions": promotion_orders.filter(
            status="completed",
        ).count(),
        "complimentary_promotions": promotion_orders.filter(
            is_complimentary=True,
        ).count(),
        "total_orders": promotion_orders.count(),
    }

    return render(
        request,
        "ballot/event_approval_center.html",
        {
            "events": events,
            "selected_status": selected_status,
            "counts": counts,
            "promotion_orders": promotion_orders,
            "revenue_metrics": revenue_metrics,
        },
    )


@staff_member_required
@require_POST
def event_approval_action(request, pk):
    event = get_object_or_404(AtlsHottestEvent, pk=pk)
    action = request.POST.get("action", "").strip()

    if action == "approve":
        event.status = "approved"
        event.save(update_fields=["status", "updated_at"])
        messages.success(request, f"{event.title} has been approved.")

    elif action == "reject":
        event.status = "rejected"
        event.show_today = False
        event.is_featured = False
        event.show_on_homepage = False
        event.save(
            update_fields=[
                "status",
                "show_today",
                "is_featured",
                "show_on_homepage",
                "updated_at",
            ]
        )
        messages.success(request, f"{event.title} has been rejected.")

    elif action == "toggle_featured":
        event.is_featured = not event.is_featured
        event.save(update_fields=["is_featured", "updated_at"])

        state = "ON" if event.is_featured else "OFF"
        messages.success(
            request,
            f"Featured placement for {event.title}: {state}.",
        )

    elif action == "toggle_today":
        event.show_today = not event.show_today
        event.save(update_fields=["show_today", "updated_at"])

        state = "ON" if event.show_today else "OFF"
        messages.success(
            request,
            f"Show Today for {event.title}: {state}.",
        )

    elif action == "save_homepage_promo":
        from datetime import timedelta
        from decimal import Decimal, InvalidOperation
        from django.utils.dateparse import parse_datetime

        payment_status = request.POST.get(
            "homepage_payment_status",
            "not_required",
        ).strip()

        package = request.POST.get(
            "homepage_package",
            "",
        ).strip()

        amount_raw = request.POST.get(
            "homepage_amount_paid",
            "0",
        ).strip() or "0"

        start_raw = request.POST.get(
            "homepage_promotion_start",
            "",
        ).strip()

        end_raw = request.POST.get(
            "homepage_promotion_end",
            "",
        ).strip()

        requested_homepage = (
            request.POST.get("show_on_homepage") == "on"
        )

        valid_payment_statuses = {
            choice[0]
            for choice in AtlsHottestEvent.HOMEPAGE_PAYMENT_STATUS_CHOICES
        }

        valid_packages = {
            choice[0]
            for choice in AtlsHottestEvent.HOMEPAGE_PACKAGE_CHOICES
        }

        if payment_status not in valid_payment_statuses:
            messages.error(request, "Invalid payment status.")
            return redirect(
                f"{reverse('event_approval_center')}?status="
                f"{request.POST.get('return_status', 'pending')}"
            )

        if package not in valid_packages:
            messages.error(request, "Invalid homepage promotion package.")
            return redirect(
                f"{reverse('event_approval_center')}?status="
                f"{request.POST.get('return_status', 'pending')}"
            )

        try:
            amount = Decimal(amount_raw)
        except InvalidOperation:
            messages.error(request, "Amount paid must be a valid dollar amount.")
            return redirect(
                f"{reverse('event_approval_center')}?status="
                f"{request.POST.get('return_status', 'pending')}"
            )

        if amount < 0:
            messages.error(request, "Amount paid cannot be negative.")
            return redirect(
                f"{reverse('event_approval_center')}?status="
                f"{request.POST.get('return_status', 'pending')}"
            )

        def parse_local_datetime(value):
            if not value:
                return None

            parsed = parse_datetime(value)

            if parsed and timezone.is_naive(parsed):
                parsed = timezone.make_aware(
                    parsed,
                    timezone.get_current_timezone(),
                )

            return parsed

        start_at = parse_local_datetime(start_raw)
        end_at = parse_local_datetime(end_raw)

        if start_raw and start_at is None:
            messages.error(request, "Promotion start date/time is invalid.")
            return redirect(
                f"{reverse('event_approval_center')}?status="
                f"{request.POST.get('return_status', 'pending')}"
            )

        if end_raw and end_at is None:
            messages.error(request, "Promotion end date/time is invalid.")
            return redirect(
                f"{reverse('event_approval_center')}?status="
                f"{request.POST.get('return_status', 'pending')}"
            )

        package_durations = {
            "24_hours": timedelta(hours=24),
            "3_days": timedelta(days=3),
            "7_days": timedelta(days=7),
        }

        if package in package_durations and start_at:
            end_at = start_at + package_durations[package]

        if package == "custom":
            if start_at and not end_at:
                messages.error(
                    request,
                    "Custom promotions require an end date/time.",
                )
                return redirect(
                    f"{reverse('event_approval_center')}?status="
                    f"{request.POST.get('return_status', 'pending')}"
                )

        if start_at and end_at and end_at <= start_at:
            messages.error(
                request,
                "Promotion end must be later than promotion start.",
            )
            return redirect(
                f"{reverse('event_approval_center')}?status="
                f"{request.POST.get('return_status', 'pending')}"
            )

        allow_homepage = requested_homepage

        if requested_homepage and event.status != "approved":
            allow_homepage = False
            messages.warning(
                request,
                "Homepage promotion was saved but NOT activated because "
                "the event is not approved.",
            )

        elif requested_homepage and payment_status not in {"paid", "comp"}:
            allow_homepage = False
            messages.warning(
                request,
                "Homepage promotion was saved but NOT activated because "
                "payment must be Paid or Complimentary.",
            )

        elif requested_homepage and not package:
            allow_homepage = False
            messages.warning(
                request,
                "Homepage promotion was saved but NOT activated because "
                "a promotion package is required.",
            )

        elif requested_homepage and (not start_at or not end_at):
            allow_homepage = False
            messages.warning(
                request,
                "Homepage promotion was saved but NOT activated because "
                "a start and end time are required.",
            )

        event.homepage_payment_status = payment_status
        event.homepage_package = package
        event.homepage_amount_paid = amount
        event.homepage_promotion_start = start_at
        event.homepage_promotion_end = end_at
        event.show_on_homepage = allow_homepage

        event.save(
            update_fields=[
                "homepage_payment_status",
                "homepage_package",
                "homepage_amount_paid",
                "homepage_promotion_start",
                "homepage_promotion_end",
                "show_on_homepage",
                "updated_at",
            ]
        )

        if allow_homepage:
            messages.success(
                request,
                f"Homepage promotion activated for {event.title}.",
            )
        elif not requested_homepage:
            messages.success(
                request,
                f"Homepage promotion settings saved for {event.title}.",
            )

    else:
        messages.error(request, "Unknown event action.")

    return redirect(
        f"{reverse('event_approval_center')}?status="
        f"{request.POST.get('return_status', 'pending')}"
    )


@csrf_protect
def event_promote(request, slug):
    """
    Public producer-facing promotion request page.

    Promotion requests do NOT automatically activate homepage placement.
    Payment/approval remains separate until the checkout layer is wired.
    """
    from datetime import timedelta
    from django.utils.dateparse import parse_datetime

    event = get_object_or_404(
        AtlsHottestEvent,
        slug=slug,
        status="approved",
    )

    package_choices = EventPromotionOrder.PACKAGE_CHOICES

    if request.method == "POST":
        producer_name = request.POST.get("producer_name", "").strip()
        producer_email = request.POST.get("producer_email", "").strip()
        package = request.POST.get("package", "").strip()
        requested_start_raw = request.POST.get("requested_start", "").strip()
        requested_end_raw = request.POST.get("requested_end", "").strip()
        notes = request.POST.get("notes", "").strip()

        valid_packages = {value for value, label in package_choices}

        errors = []
        quoted_amount = 0

        if not producer_name:
            errors.append("Please enter the producer or organizer name.")

        if not producer_email:
            errors.append("Please enter the organizer email address.")
        elif producer_email.lower() != event.organizer_email.lower():
            errors.append(
                "The email entered does not match the organizer email "
                "associated with this event."
            )

        if package not in valid_packages:
            errors.append("Please select a promotion package.")
        elif package != "custom":
            promotion_rate = (
                EventPromotionRate.objects
                .filter(package=package, is_active=True)
                .first()
            )

            if promotion_rate is None or promotion_rate.amount <= 0:
                errors.append(
                    "This promotion package is not currently available for purchase."
                )
            else:
                quoted_amount = promotion_rate.amount

        requested_start = None
        if requested_start_raw:
            requested_start = parse_datetime(requested_start_raw)

        if requested_start is None:
            requested_start = timezone.now()
        elif timezone.is_naive(requested_start):
            requested_start = timezone.make_aware(requested_start)

        requested_end = None
        if requested_end_raw:
            requested_end = parse_datetime(requested_end_raw)
            if requested_end and timezone.is_naive(requested_end):
                requested_end = timezone.make_aware(requested_end)

        if package == "24_hours":
            requested_end = requested_start + timedelta(hours=24)

        elif package == "3_days":
            requested_end = requested_start + timedelta(days=3)

        elif package == "7_days":
            requested_end = requested_start + timedelta(days=7)

        elif package == "custom":
            if requested_end is None:
                errors.append(
                    "Please choose an ending date and time for a custom campaign."
                )

        if requested_end and requested_end <= requested_start:
            errors.append(
                "The promotion ending time must be later than the starting time."
            )

        if errors:
            for error in errors:
                messages.error(request, error)

        else:
            EventPromotionOrder.objects.create(
                event=event,
                producer_name=producer_name,
                producer_email=producer_email,
                package=package,
                requested_start=requested_start,
                requested_end=requested_end,
                quoted_amount=quoted_amount,
                notes=notes,
                status="pending",
            )

            messages.success(
                request,
                "Your promotion request has been received. "
                "ATL's Hottest will confirm availability, pricing, and payment details."
            )

            return redirect("event_promote", slug=event.slug)

    return render(
        request,
        "ballot/event_promote.html",
        {
            "event": event,
            "package_choices": package_choices,
        },
    )



def _activate_event_promotion_order(order):
    """
    Activate a promotion order using the same rules for both
    staff activation and verified Stripe payments.

    Returns:
        (success: bool, message: str)
    """
    event = order.event

    if order.status != "paid":
        return (
            False,
            "This promotion must be marked Paid before it can be activated.",
        )

    if order.quoted_amount <= 0 and not order.is_complimentary:
        return (
            False,
            "This $0.00 campaign cannot activate unless staff explicitly "
            "authorizes it as complimentary.",
        )

    if event.status != "approved":
        return (
            False,
            "The event must be approved before homepage promotion can activate.",
        )

    if not order.requested_start or not order.requested_end:
        return (
            False,
            "This promotion order is missing a valid campaign schedule.",
        )

    if order.requested_end <= order.requested_start:
        return (
            False,
            "The campaign ending time must be later than its starting time.",
        )

    event.homepage_package = order.package
    event.homepage_amount_paid = order.quoted_amount
    event.homepage_payment_status = (
        "comp" if order.is_complimentary else "paid"
    )
    event.homepage_promotion_start = order.requested_start
    event.homepage_promotion_end = order.requested_end
    event.show_on_homepage = True

    event.save(
        update_fields=[
            "homepage_package",
            "homepage_amount_paid",
            "homepage_payment_status",
            "homepage_promotion_start",
            "homepage_promotion_end",
            "show_on_homepage",
            "updated_at",
        ]
    )

    order.status = "activated"
    order.save(update_fields=["status", "updated_at"])

    return True, f"{event.title}: premium homepage promotion ACTIVATED."


def event_promotion_payment(request, token):
    """
    Secure producer-facing payment/status page.

    The UUID token prevents sequential promotion order IDs
    from being exposed publicly.
    """
    order = get_object_or_404(
        EventPromotionOrder.objects.select_related("event"),
        public_token=token,
    )

    return render(
        request,
        "ballot/event_promotion_payment.html",
        {
            "order": order,
            "checkout_success": request.GET.get("success") == "1",
            "checkout_cancelled": request.GET.get("cancelled") == "1",
        },
    )


@require_POST
def event_promotion_checkout(request, token):
    """
    Create or reuse a Stripe-hosted Checkout Session.

    Only Awaiting Payment orders with a positive server-side
    quote may enter Checkout.
    """
    order = get_object_or_404(
        EventPromotionOrder.objects.select_related("event"),
        public_token=token,
    )

    if not django_settings.STRIPE_SECRET_KEY:
        logger.error(
            "Stripe checkout requested but STRIPE_SECRET_KEY is not configured."
        )
        messages.error(
            request,
            "Online payment is temporarily unavailable. Please contact ATL's Hottest."
        )
        return redirect(
            "event_promotion_payment",
            token=order.public_token,
        )

    if order.status != "awaiting_payment":
        messages.error(
            request,
            "This promotion order is not currently awaiting payment."
        )
        return redirect(
            "event_promotion_payment",
            token=order.public_token,
        )

    if order.is_complimentary:
        messages.error(
            request,
            "This promotion has been authorized as complimentary and does not require Stripe payment."
        )
        return redirect(
            "event_promotion_payment",
            token=order.public_token,
        )

    if order.quoted_amount <= 0:
        messages.error(
            request,
            "This promotion does not yet have a valid payment amount."
        )
        return redirect(
            "event_promotion_payment",
            token=order.public_token,
        )

    if order.event.status != "approved":
        messages.error(
            request,
            "This event must be approved before payment can be collected."
        )
        return redirect(
            "event_promotion_payment",
            token=order.public_token,
        )

    if (
        not order.requested_start
        or not order.requested_end
        or order.requested_end <= order.requested_start
    ):
        messages.error(
            request,
            "This promotion does not have a valid campaign schedule."
        )
        return redirect(
            "event_promotion_payment",
            token=order.public_token,
        )

    stripe.api_key = django_settings.STRIPE_SECRET_KEY

    # Reuse an existing open Checkout Session instead of creating
    # multiple simultaneously payable sessions for the same order.
    if order.stripe_checkout_session_id:
        try:
            existing_session = stripe.checkout.Session.retrieve(
                order.stripe_checkout_session_id
            )

            if (
                existing_session.get("status") == "open"
                and existing_session.get("url")
            ):
                return redirect(existing_session.url)

        except Exception:
            logger.exception(
                "Unable to retrieve existing Stripe Checkout Session %s",
                order.stripe_checkout_session_id,
            )

    amount_cents = int(
        order.quoted_amount * Decimal("100")
    )

    success_url = request.build_absolute_uri(
        reverse(
            "event_promotion_payment_success",
            kwargs={"token": order.public_token},
        )
    )

    cancel_url = request.build_absolute_uri(
        reverse(
            "event_promotion_payment_cancel",
            kwargs={"token": order.public_token},
        )
    )

    try:
        checkout_session = stripe.checkout.Session.create(
            mode="payment",
            payment_method_types=["card"],
            customer_email=order.producer_email,
            client_reference_id=str(order.pk),
            metadata={
                "event_promotion_order_id": str(order.pk),
                "event_promotion_public_token": str(order.public_token),
            },
            line_items=[
                {
                    "price_data": {
                        "currency": "usd",
                        "product_data": {
                            "name": (
                                "ATL's Hottest Homepage Promotion — "
                                f"{order.get_package_display()}"
                            ),
                            "description": order.event.title,
                        },
                        "unit_amount": amount_cents,
                    },
                    "quantity": 1,
                }
            ],
            success_url=(
                success_url
                + "?success=1&session_id={CHECKOUT_SESSION_ID}"
            ),
            cancel_url=cancel_url + "?cancelled=1",
        )

    except Exception:
        logger.exception(
            "Stripe Checkout Session creation failed for promotion order #%s",
            order.pk,
        )
        messages.error(
            request,
            "We could not open the secure payment page. Please try again."
        )
        return redirect(
            "event_promotion_payment",
            token=order.public_token,
        )

    order.stripe_checkout_session_id = checkout_session.id
    order.stripe_payment_status = (
        checkout_session.payment_status or "unpaid"
    )
    order.save(
        update_fields=[
            "stripe_checkout_session_id",
            "stripe_payment_status",
            "updated_at",
        ]
    )

    return redirect(checkout_session.url)


def event_promotion_payment_success(request, token):
    """
    Informational return page only.

    IMPORTANT:
    Reaching this URL does NOT mark an order paid.
    Only the verified Stripe webhook can do that.
    """
    order = get_object_or_404(
        EventPromotionOrder.objects.select_related("event"),
        public_token=token,
    )

    return render(
        request,
        "ballot/event_promotion_payment.html",
        {
            "order": order,
            "checkout_success": True,
            "checkout_cancelled": False,
        },
    )


def event_promotion_payment_cancel(request, token):
    order = get_object_or_404(
        EventPromotionOrder.objects.select_related("event"),
        public_token=token,
    )

    return render(
        request,
        "ballot/event_promotion_payment.html",
        {
            "order": order,
            "checkout_success": False,
            "checkout_cancelled": True,
        },
    )


@csrf_exempt
@require_POST
def stripe_event_promotion_webhook(request):
    """
    Verified Stripe webhook for paid homepage event promotions.

    Stripe is the source of truth for payment confirmation.
    Success-page redirects never fulfill an order.
    """
    webhook_secret = django_settings.STRIPE_WEBHOOK_SECRET

    if not webhook_secret:
        logger.error(
            "Stripe webhook received but STRIPE_WEBHOOK_SECRET is not configured."
        )
        return HttpResponse(status=503)

    stripe.api_key = django_settings.STRIPE_SECRET_KEY

    payload = request.body
    signature = request.META.get("HTTP_STRIPE_SIGNATURE", "")

    try:
        stripe_event = stripe.Webhook.construct_event(
            payload,
            signature,
            webhook_secret,
        )
    except (ValueError, stripe.SignatureVerificationError):
        logger.warning("Rejected Stripe webhook with invalid signature.")
        return HttpResponse(status=400)

    # stripe-python 15.x returns StripeObject instances.
    # Convert the verified event and nested objects to plain dictionaries
    # before using dict-style .get() access below.
    if hasattr(stripe_event, "to_dict"):
        stripe_event = stripe_event.to_dict()

    if stripe_event.get("type") != "checkout.session.completed":
        return HttpResponse(status=200)

    session = stripe_event["data"]["object"]

    if session.get("payment_status") != "paid":
        logger.info(
            "Checkout session %s completed without paid payment_status.",
            session.get("id"),
        )
        return HttpResponse(status=200)

    metadata = session.get("metadata") or {}
    order_id = metadata.get("event_promotion_order_id")

    if not order_id:
        logger.warning(
            "Stripe Checkout Session %s missing promotion order metadata.",
            session.get("id"),
        )
        return HttpResponse(status=400)

    try:
        order_id = int(order_id)
    except (TypeError, ValueError):
        return HttpResponse(status=400)

    try:
        with transaction.atomic():
            order = (
                EventPromotionOrder.objects
                .select_for_update()
                .select_related("event")
                .get(pk=order_id)
            )

            session_id = session.get("id", "")

            # A Checkout Session must belong to the same order that
            # originally generated it.
            if (
                not order.stripe_checkout_session_id
                or order.stripe_checkout_session_id != session_id
            ):
                logger.warning(
                    "Stripe session mismatch for promotion order #%s.",
                    order.pk,
                )
                return HttpResponse(status=400)

            session_token = metadata.get(
                "event_promotion_public_token",
                ""
            )

            if session_token != str(order.public_token):
                logger.warning(
                    "Stripe public-token mismatch for promotion order #%s.",
                    order.pk,
                )
                return HttpResponse(status=400)

            expected_amount = int(
                order.quoted_amount * Decimal("100")
            )

            if session.get("currency") != "usd":
                logger.warning(
                    "Stripe currency mismatch for promotion order #%s.",
                    order.pk,
                )
                return HttpResponse(status=400)

            if session.get("amount_total") != expected_amount:
                logger.warning(
                    "Stripe amount mismatch for promotion order #%s. "
                    "Expected %s cents, received %s cents.",
                    order.pk,
                    expected_amount,
                    session.get("amount_total"),
                )
                return HttpResponse(status=400)

            # Webhook idempotency: Stripe can retry the same event.
            if order.status in {"activated", "completed"}:
                return HttpResponse(status=200)

            if order.status not in {"awaiting_payment", "paid"}:
                logger.warning(
                    "Paid Stripe session received for promotion order #%s "
                    "with unexpected status %s.",
                    order.pk,
                    order.status,
                )
                return HttpResponse(status=200)

            order.stripe_payment_intent_id = (
                session.get("payment_intent") or ""
            )
            order.stripe_payment_status = "paid"
            order.paid_at = order.paid_at or timezone.now()
            order.status = "paid"

            order.save(
                update_fields=[
                    "stripe_payment_intent_id",
                    "stripe_payment_status",
                    "paid_at",
                    "status",
                    "updated_at",
                ]
            )

            activated, activation_message = (
                _activate_event_promotion_order(order)
            )

            if not activated:
                # Payment is still safely recorded as Paid.
                # Staff can resolve the schedule/event issue and
                # activate manually afterward.
                logger.warning(
                    "Promotion order #%s was paid but not automatically "
                    "activated: %s",
                    order.pk,
                    activation_message,
                )

    except EventPromotionOrder.DoesNotExist:
        logger.warning(
            "Stripe webhook referenced unknown promotion order #%s.",
            order_id,
        )
        return HttpResponse(status=400)

    return HttpResponse(status=200)



def _send_event_promotion_payment_email(order, payment_url):
    """
    Email the producer their secure event-promotion payment link.

    Email delivery failure must never destroy or roll back the
    promotion order. Staff still retains the payment link inside
    Revenue Command as a manual fallback.
    """
    subject = (
        "Complete Your ATL's Hottest Homepage Promotion Payment"
    )

    producer_name = order.producer_name or "Event Producer"
    event_title = order.event.title
    package_name = order.get_package_display()
    amount = f"${order.quoted_amount:.2f}"

    plain_message = f"""Hello {producer_name},

Your ATL's Hottest homepage promotion request for:

{event_title}

has been approved for payment.

Promotion Package: {package_name}
Amount Due: {amount}

Complete your secure payment here:
{payment_url}

Your promotion will not be activated from the return page alone.
Payment must first be securely confirmed through Stripe.

Thank you,
ATL's Hottest Awards
"""

    html_message = f"""
    <!doctype html>
    <html>
      <body style="
          margin:0;
          padding:0;
          background:#050505;
          color:#ffffff;
          font-family:Arial,Helvetica,sans-serif;
      ">
        <div style="
            max-width:640px;
            margin:0 auto;
            padding:32px 18px;
        ">
          <div style="
              background:#0d0d0d;
              border:1px solid rgba(212,175,55,.55);
              border-radius:20px;
              overflow:hidden;
          ">
            <div style="
                padding:28px 24px;
                text-align:center;
                background:linear-gradient(
                    135deg,
                    #220000,
                    #090909
                );
                border-bottom:1px solid #292929;
            ">
              <div style="
                  color:#d8b64c;
                  font-size:12px;
                  font-weight:800;
                  letter-spacing:2px;
                  text-transform:uppercase;
                  margin-bottom:8px;
              ">
                ATL'S HOTTEST AWARDS
              </div>

              <h1 style="
                  margin:0;
                  color:#ffffff;
                  font-size:28px;
              ">
                Your Promotion Is Ready For Payment
              </h1>
            </div>

            <div style="padding:28px 24px;">
              <p style="
                  margin-top:0;
                  color:#dddddd;
                  font-size:16px;
                  line-height:1.6;
              ">
                Hello {escape(producer_name)},
              </p>

              <p style="
                  color:#dddddd;
                  font-size:16px;
                  line-height:1.6;
              ">
                Your homepage promotion request for
                <strong style="color:#ffffff;">
                  {escape(event_title)}
                </strong>
                has been approved for payment.
              </p>

              <div style="
                  margin:24px 0;
                  padding:18px;
                  background:#151515;
                  border:1px solid #292929;
                  border-radius:14px;
              ">
                <div style="
                    margin-bottom:12px;
                    color:#aaaaaa;
                    font-size:14px;
                ">
                  Promotion Package
                  <div style="
                      margin-top:4px;
                      color:#ffffff;
                      font-size:17px;
                      font-weight:700;
                  ">
                    {escape(package_name)}
                  </div>
                </div>

                <div style="
                    color:#aaaaaa;
                    font-size:14px;
                ">
                  Amount Due
                  <div style="
                      margin-top:4px;
                      color:#e1c35a;
                      font-size:24px;
                      font-weight:800;
                  ">
                    {escape(amount)}
                  </div>
                </div>
              </div>

              <div style="text-align:center;margin:28px 0;">
                <a
                  href="{escape(payment_url)}"
                  style="
                      display:inline-block;
                      padding:16px 28px;
                      border-radius:10px;
                      background:#b9151d;
                      color:#ffffff;
                      text-decoration:none;
                      font-size:16px;
                      font-weight:800;
                  "
                >
                  Pay Securely
                </a>
              </div>

              <p style="
                  color:#999999;
                  font-size:13px;
                  line-height:1.6;
                  text-align:center;
              ">
                Secure payment processing is provided through Stripe.
                Your promotion activates only after verified payment
                confirmation.
              </p>
            </div>
          </div>
        </div>
      </body>
    </html>
    """

    from_email = getattr(
        django_settings,
        "DEFAULT_FROM_EMAIL",
        "ATL's Hottest <noreply@localhost>",
    )

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=plain_message,
            from_email=from_email,
            to=[order.producer_email],
        )

        email_msg.attach_alternative(
            html_message,
            "text/html",
        )

        sent_count = email_msg.send(
            fail_silently=False
        )

        logger.info(
            "Promotion payment email sent for order #%s to %s. Result=%s",
            order.pk,
            order.producer_email,
            sent_count,
        )

        return bool(sent_count)

    except Exception:
        logger.exception(
            "Promotion payment email failed for order #%s to %s",
            order.pk,
            order.producer_email,
        )
        return False


@staff_member_required
@require_POST
def event_promotion_order_action(request, pk):
    """
    Staff controls for producer promotion orders.

    Status workflow:
    Pending Review -> Awaiting Payment -> Paid -> Activated -> Completed

    Homepage activation is deliberately guarded:
    an order must already be PAID before it can activate an event.
    """
    order = get_object_or_404(
        EventPromotionOrder.objects.select_related("event"),
        pk=pk,
    )

    action = request.POST.get("action", "").strip()
    event = order.event

    if action == "awaiting_payment":
        order.status = "awaiting_payment"
        order.save(update_fields=["status", "updated_at"])

        payment_url = request.build_absolute_uri(
            reverse(
                "event_promotion_payment",
                kwargs={"token": order.public_token},
            )
        )

        email_sent = _send_event_promotion_payment_email(
            order,
            payment_url,
        )

        if email_sent:
            messages.success(
                request,
                f"{event.title}: awaiting payment. "
                "Secure payment link emailed to the producer."
            )
        else:
            messages.warning(
                request,
                f"{event.title}: awaiting payment, but the payment "
                "email could not be delivered. Use Copy Payment Link "
                "in Revenue Command."
            )

    elif action == "paid":
        # SECURITY / REVENUE RULE:
        # Normal paid promotions may only become Paid through the
        # verified Stripe webhook. Staff cannot manually simulate
        # successful customer payment.
        if not order.is_complimentary:
            messages.error(
                request,
                "Paid status is controlled by verified Stripe payment. "
                "This order cannot be manually marked paid."
            )
            return redirect("event_approval_center")

        # Complimentary campaigns are explicitly staff-authorized and
        # do not represent collected revenue.
        order.status = "paid"
        order.stripe_payment_status = ""
        order.save(
            update_fields=[
                "status",
                "stripe_payment_status",
                "updated_at",
            ]
        )

        messages.success(
            request,
            f"{event.title}: complimentary promotion authorized for activation."
        )

    elif action == "activate":
        activated, activation_message = _activate_event_promotion_order(order)

        if activated:
            messages.success(request, activation_message)
        else:
            messages.error(request, activation_message)

    elif action == "complete":
        order.status = "completed"
        order.save(update_fields=["status", "updated_at"])
        messages.success(
            request,
            f"{event.title}: promotion order marked completed."
        )

    elif action == "cancel":
        order.status = "cancelled"
        order.save(update_fields=["status", "updated_at"])
        messages.success(
            request,
            f"{event.title}: promotion order cancelled."
        )

    elif action == "pending":
        order.status = "pending"
        order.save(update_fields=["status", "updated_at"])
        messages.success(
            request,
            f"{event.title}: promotion order returned to Pending Review."
        )

    else:
        messages.error(request, "Unknown promotion order action.")

    return redirect("event_approval_center")



# =========================================================
# 009-A2D — AMBE DELIVERY ACKNOWLEDGEMENT
# =========================================================

import json
import uuid

from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST


@require_POST
def acknowledge_advertising_play(request):
    """
    Browser/player acknowledgement for one completed AMBE appearance.

    IMPORTANT:
    Rendering/selecting an advertisement is not Proof of Play.

    Only a completed presentation may call this endpoint. The
    authoritative state transition remains owned by
    record_advertising_appearance_play().
    """
    from ballot.models import (
        AdvertisingPlayoutReservation,
        record_advertising_appearance_play,
    )

    try:
        payload = json.loads(request.body or b"{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse(
            {
                "ok": False,
                "reason": "invalid_json",
            },
            status=400,
        )

    appearance_value = payload.get("appearance_id")
    placement = payload.get("placement")

    if not appearance_value:
        return JsonResponse(
            {
                "ok": False,
                "reason": "appearance_id_required",
            },
            status=400,
        )

    if not placement:
        return JsonResponse(
            {
                "ok": False,
                "reason": "placement_required",
            },
            status=400,
        )

    try:
        appearance_id = uuid.UUID(str(appearance_value))
    except (TypeError, ValueError, AttributeError):
        return JsonResponse(
            {
                "ok": False,
                "reason": "invalid_appearance_id",
            },
            status=400,
        )

    reservations = list(
        AdvertisingPlayoutReservation.objects
        .filter(appearance_id=appearance_id)
        .order_by("sequence_number", "pk")
    )

    if not reservations:
        return JsonResponse(
            {
                "ok": False,
                "reason": "unknown_appearance",
            },
            status=404,
        )

    reservation_placements = {
        reservation.placement
        for reservation in reservations
    }

    if reservation_placements != {placement}:
        return JsonResponse(
            {
                "ok": False,
                "reason": "placement_mismatch",
            },
            status=409,
        )

    # The client does not choose the authoritative Proof-of-Play
    # timestamp. The server records when acknowledgement arrives.
    played_at = timezone.now()

    try:
        result = record_advertising_appearance_play(
            appearance_id=appearance_id,
            played_at=played_at,
        )
    except ValidationError as exc:
        return JsonResponse(
            {
                "ok": False,
                "reason": "play_rejected",
                "errors": exc.messages,
            },
            status=409,
        )

    return JsonResponse(
        {
            "ok": True,
            "recorded": result["recorded"],
            "reason": result["reason"],
            "appearance_id": str(appearance_id),
            "placement": placement,
            "slot_count": result.get("slot_count"),
            "played_at": (
                result.get("played_at").isoformat()
                if result.get("played_at")
                else None
            ),
        }
    )


# ============================================================
# 009-B3 — AUTHORITATIVE ADVERTISING DELIVERY DASHBOARD
# ============================================================

@staff_member_required
def advertising_delivery_dashboard(request):
    """
    Staff operations cockpit for authoritative AMBE campaign delivery.

    This view intentionally delegates all delivery accounting to
    advertising_campaign_delivery_analytics().  Presentation code must
    never independently reconstruct Proof-of-Play or spend totals.
    """
    from ballot.advertising_analytics import (
        advertising_campaign_delivery_analytics,
    )
    from ballot.models import AdvertisingCampaign

    campaigns = list(
        AdvertisingCampaign.objects
        .all()
        .order_by("-created_at", "-pk")
    )

    campaign_rows = []

    for campaign in campaigns:
        analytics = advertising_campaign_delivery_analytics(campaign)

        campaign_rows.append({
            "campaign": campaign,
            "analytics": analytics,
        })

    return render(
        request,
        "ballot/advertising_delivery_dashboard.html",
        {
            "campaign_rows": campaign_rows,
            "campaign_count": len(campaign_rows),
        },
    )


@staff_member_required
def advertising_campaign_delivery_report(request, campaign_id):
    """
    Staff drill-down for one campaign's authoritative delivery record.
    """
    from ballot.advertising_analytics import (
        advertising_campaign_delivery_analytics,
    )
    from ballot.models import AdvertisingCampaign

    campaign = get_object_or_404(
        AdvertisingCampaign,
        pk=campaign_id,
    )

    analytics = advertising_campaign_delivery_analytics(campaign)

    return render(
        request,
        "ballot/advertising_campaign_delivery_report.html",
        {
            "campaign": campaign,
            "analytics": analytics,
        },
    )

# =========================================================
# 009-B4
# Secure Advertiser Verified Proof-of-Play Report
# =========================================================

def advertising_advertiser_delivery_report(request, token):
    """
    Secure advertiser-facing delivery report.

    Access is granted by the campaign's unguessable UUID report
    token. The report deliberately reuses the authoritative B2
    delivery analytics service used by Operations reporting.
    """

    from django.shortcuts import get_object_or_404, render

    from ballot.advertising_analytics import (
        advertising_campaign_delivery_analytics,
    )
    from ballot.models import AdvertisingCampaign

    campaign = get_object_or_404(
        AdvertisingCampaign,
        advertiser_report_token=token,
        advertiser_report_enabled=True,
    )

    analytics = advertising_campaign_delivery_analytics(
        campaign
    )

    context = {
        "campaign": campaign,
        "analytics": analytics,
        "report_token": token,
        "verified_proof_of_play": True,
    }

    return render(
        request,
        "ballot/advertising_advertiser_delivery_report.html",
        context,
    )
