from django.contrib import admin

from .models import NomineeLetterDelivery


@admin.register(NomineeLetterDelivery)
class NomineeLetterDeliveryAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "verification",
        "purpose",
        "status",
        "attempted_at",
        "accepted_at",
        "requested_by",
    )

    list_filter = (
        "status",
        "purpose",
        "attempted_at",
    )

    search_fields = (
        "verification__nominee__name",
        "recipient_email",
    )

    ordering = ("-attempted_at",)

    actions = None

    list_per_page = 50

    def get_readonly_fields(self, request, obj=None):
        return tuple(
            field.name
            for field in self.model._meta.fields
        )

    def has_module_permission(self, request):
        return self.has_view_permission(request)

    def has_view_permission(self, request, obj=None):
        user = request.user

        return bool(
            user.is_authenticated
            and user.is_active
            and user.is_staff
            and user.is_superuser
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
