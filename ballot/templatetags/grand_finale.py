from django import template
from ballot import grand_finale

register = template.Library()


@register.simple_tag
def grand_finale_available():
    return grand_finale.registration_open()
