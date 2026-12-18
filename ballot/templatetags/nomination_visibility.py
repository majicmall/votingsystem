from django import template
from django.conf import settings

register = template.Library()


@register.simple_tag
def public_nominee_submissions_enabled():
    return settings.PUBLIC_NOMINEE_SUBMISSIONS_ENABLED
