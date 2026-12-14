from datetime import datetime
from zoneinfo import ZoneInfo
from django.utils import timezone


def registration_open():
    eastern = ZoneInfo("America/New_York")
    now = timezone.now()
    return (
        datetime(2026, 12, 7, tzinfo=eastern)
        <= now
        < datetime(2026, 12, 20, 18, tzinfo=eastern)
    )
