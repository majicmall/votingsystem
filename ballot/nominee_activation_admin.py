from django.contrib import admin

from .models import NomineeContactVerification



from django import forms
from django.contrib import messages
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.http import Http404
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html
from django.views.decorators.http import require_http_methods

from .nominee_authorization_service import (
    require_authorization_reviewer,
    review_activation_contact,
)



from .nominee_authorization_workflow import (
    prepare_account_and_verification,
    queue_bound_verification,
)
from .nominee_final_authorization import (
    authorize_verified_nominee,
)

from .nominee_letter_dispatch import (
    dispatch_authorized_nomination_letter,
)
from django.conf import settings
import logging

logger = logging.getLogger(__name__)


class ActivationReviewForm(forms.Form):
    decision = forms.ChoiceField(
        choices=[
            ("review", "Record Identity Review"),
            ("deny", "Deny Activation Request"),
            ("prepare", "Prepare Nominee Account"),
            ("verify", "Send Fresh Verification"),
            ("authorize", "Authorize Profile Access"),
            ("letter", "Send Official Nomination Letter"),


        ]
    )

    contact_role = forms.ChoiceField(
        choices=[
            ("", "Select role when preparing account"),
            ("nominee", "Nominee"),
            ("manager", "Manager"),
            ("agent", "Agent"),
            ("representative", "Authorized Representative"),
        ],
        required=False,
    )

    expected_revision = forms.IntegerField(
        min_value=0,
        widget=forms.HiddenInput,
    )

    notes = forms.CharField(
        min_length=1,
        max_length=4000,
        strip=True,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text=(
            "Document the evidence used to confirm "
            "or reject this activation request."
        ),
    )


@admin.register(NomineeContactVerification)
class NomineeAuthorizationAdmin(admin.ModelAdmin):

    list_display = (
        "nominee_name",
        "nominee_category",
        "email",
        "email_confirmed",
        "contact_role",
        "authorization_status",
        "created_at",
        "review_link",
    )

    list_filter = (
        "authorization_status",
        "contact_role",
        ("email_verified_at", admin.EmptyFieldListFilter),
        "nominee__category",
        "created_at",
    )

    search_fields = (
        "nominee__name",
        "email",
        "nominee__category__name",
    )

    ordering = ("-created_at",)

    list_select_related = (
        "nominee",
        "nominee__category",
        "user",
        "reviewed_by",
    )

    list_per_page = 50

    actions = None

    fields = (
        "nominee",
        "email",
        "email_verified_at",
        "contact_role",
        "authorization_status",
        "user",
        "reviewed_by",
        "reviewed_at",
        "review_notes",
        "created_at",
        "updated_at",
    )

    readonly_fields = fields

    def has_module_permission(self, request):
        return bool(
            request.user.is_active
            and request.user.is_superuser
        )

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(
        description="Nominee",
        ordering="nominee__name",
    )
    def nominee_name(self, obj):
        return obj.nominee.name

    @admin.display(
        description="Category",
        ordering="nominee__category__name",
    )
    def nominee_category(self, obj):
        return obj.nominee.category.name

    @admin.display(
        boolean=True,
        description="Email Verified",
        ordering="email_verified_at",
    )
    def email_confirmed(self, obj):
        return obj.email_verified_at is not None


    def get_urls(self):
        custom_urls = [
            path(
                "<int:verification_id>/review/",
                self.admin_site.admin_view(
                    require_http_methods(["GET", "POST"])(
                        self.review_contact_view
                    )
                ),
                name="ballot_nominee_activation_review",
            ),
        ]
        return custom_urls + super().get_urls()

    @admin.display(description="Review")
    def review_link(self, obj):
        if obj.authorization_status not in {
            "pending", "approved"
        }:
            return "Closed"

        url = reverse(
            "admin:ballot_nominee_activation_review",
            args=[obj.pk],
        )

        return format_html(
            '<a class="button" href="{}">Review</a>',
            url,
        )

    def review_contact_view(
        self,
        request,
        verification_id,
    ):
        require_authorization_reviewer(request.user)

        record = (
            NomineeContactVerification.objects
            .select_related("nominee", "nominee__category")
            .filter(pk=verification_id)
            .first()
        )

        if record is None:
            raise Http404

        form = ActivationReviewForm(
            request.POST
            if request.method == "POST"
            else None,
            initial={
                "expected_revision": record.security_revision,
            },
        )

        if request.method == "POST" and form.is_valid():
            from django.db import transaction

            decision = form.cleaned_data["decision"]
            revision = form.cleaned_data["expected_revision"]
            notes = form.cleaned_data["notes"]

            if not getattr(
                settings,
                "NOMINEE_ACTIVATION_ENABLED",
                False,
            ):
                form.add_error(
                    None,
                    "Nominee activation is currently disabled."
                )

            elif decision == "letter":
                try:
                    record.refresh_from_db()

                    if record.security_revision != revision:
                        raise ValidationError(
                            "Request changed. Refresh and review again."
                        )

                    result = dispatch_authorized_nomination_letter(
                        verification_id=record.pk,
                        reviewer=request.user,
                        expected_revision=revision,
                    )

                except ValidationError as exc:
                    form.add_error(None, exc)

                except NomineeContactVerification.DoesNotExist:
                    raise Http404

                except PermissionDenied:
                    raise

                except Exception:
                    logger.warning(
                        "Nomination letter dispatch unsuccessful."
                    )

                    form.add_error(
                        None,
                        "Delivery could not be confirmed. "
                        "Check delivery history before retrying."
                    )

                else:
                    if result == "previously_sent":
                        messages.info(
                            request,
                            "Official nomination letter was "
                            "previously recorded as sent."
                        )
                    else:
                        messages.success(
                            request,
                            "Official nomination letter "
                            "accepted by email service."
                        )

                    return redirect(
                        "admin:ballot_nomineecontactverification_changelist"
                    )

            else:
                return self.process_review_action(
                    request,
                    record,
                    form,
                    decision,
                    revision,
                    notes,
                )

        return self.render_review_form(
            request, record, form
        )

    def process_review_action(
        self, request, record, form,
        decision, revision, notes,
    ):
            from django.db import transaction

            try:
                with transaction.atomic():
                    current = (
                        NomineeContactVerification.objects
                        .select_for_update()
                        .get(pk=record.pk)
                    )

                    if current.security_revision != revision:
                        raise ValidationError(
                            "Request changed. Refresh and review again."
                        )

                    if decision == "prepare":
                        result = prepare_account_and_verification(
                            verification_id=current.pk,
                            reviewer=request.user,
                            contact_role=form.cleaned_data["contact_role"],
                            expected_revision=revision,
                        )

                        message = (
                            "Account prepared. Verification status: "
                            + result["verification_delivery"]
                        )

                    elif decision == "verify":
                        result = queue_bound_verification(
                            verification_id=current.pk,
                            reviewer=request.user,
                        )

                        message = (
                            "Verification status: " + result
                        )

                    elif decision == "authorize":
                        authorize_verified_nominee(
                            verification_id=current.pk,
                            reviewer=request.user,
                            notes=notes,
                            expected_revision=revision,
                        )

                        message = (
                            "Profile access authorized. "
                            "Existing passwords are unchanged. "
                            "Nomination letter delivery is separate."
                        )

                    else:
                        review_activation_contact(
                            verification_id=current.pk,
                            reviewer=request.user,
                            notes=notes,
                            deny=(decision == "deny"),
                        )

                        message = (
                            "Activation review saved. "
                            "Existing account access is unchanged."
                        )

            except ValidationError as exc:
                form.add_error(None, exc)

            except NomineeContactVerification.DoesNotExist:
                raise Http404

            else:
                messages.success(request, message)

                return redirect(
                    "admin:ballot_nomineecontactverification_changelist"
                )

            return self.render_review_form(
                request, record, form
            )

    def render_review_form(self, request, record, form):
        context = {
            **self.admin_site.each_context(request),
            "title": "Nominee Authorization Review",
            "opts": self.model._meta,
            "record": record,
            "form": form,
            "activation_enabled": getattr(
                settings,
                "NOMINEE_ACTIVATION_ENABLED",
                False,
            ),

        }

        return TemplateResponse(
            request,
            "admin/ballot/nomineecontactverification/review.html",
            context,
        )
