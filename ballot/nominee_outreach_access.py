from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

OUTREACH_GROUP = "Awards Patrol Outreach Team"


def is_outreach_member(user):
    return bool(
        user.is_authenticated
        and user.is_active
        and not user.is_staff
        and not user.is_superuser
        and user.groups.filter(
            name=OUTREACH_GROUP
        ).exists()
    )


def can_access_outreach(user):
    if not (
        user.is_authenticated
        and user.is_active
    ):
        return False

    if user.is_superuser and user.is_staff:
        return True

    return is_outreach_member(user)


def outreach_required(view):
    @login_required
    @wraps(view)
    def protected_view(request, *args, **kwargs):
        if not can_access_outreach(request.user):
            raise PermissionDenied(
                "Awards Patrol Outreach access required."
            )

        return view(request, *args, **kwargs)

    return protected_view
