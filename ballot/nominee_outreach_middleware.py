from django.contrib.auth import logout
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import reverse, resolve, Resolver404
from django.utils.cache import add_never_cache_headers

from .nominee_outreach_access import OUTREACH_GROUP


class OutreachAccountRestrictionMiddleware:

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)

        if not (
            user
            and user.is_authenticated
            and user.is_active
            and user.groups.filter(
                name=OUTREACH_GROUP
            ).exists()
        ):
            return self.get_response(request)

        # Fail closed if an Outreach account has
        # accidentally received additional privileges.
        if (
            user.is_staff
            or user.is_superuser
            or user.user_permissions.exists()
            or user.groups.exclude(
                name=OUTREACH_GROUP
            ).exists()
            or user.groups.filter(
                permissions__isnull=False
            ).exists()
        ):
            logout(request)

            response = HttpResponseForbidden(
                "Outreach account permissions require "
                "administrator review."
            )

            add_never_cache_headers(response)
            return response

        dashboard = reverse(
            "nominee_outreach_dashboard"
        )

        record = reverse(
            "record_nominee_outreach"
        )

        logout_url = reverse("logout")

        allowed_paths = {
            dashboard,
            record,
            logout_url,
        }

        if request.path_info in allowed_paths:
            return self.get_response(request)

        # Public nominee profiles are available only
        # through safe, anonymous read-only requests.
        if request.method in {"GET", "HEAD"}:
            try:
                match = resolve(request.path_info)
            except Resolver404:
                match = None

            if match and match.url_name == "nominee_detail":
                original_user = request.user

                try:
                    request.user = AnonymousUser()
                    response = self.get_response(request)
                finally:
                    request.user = original_user

                add_never_cache_headers(response)
                return response


        if request.method in {"GET", "HEAD"}:
            response = redirect(dashboard)
        else:
            response = HttpResponseForbidden(
                "This account is restricted to the "
                "Awards Patrol Outreach Center."
            )

        add_never_cache_headers(response)

        return response
