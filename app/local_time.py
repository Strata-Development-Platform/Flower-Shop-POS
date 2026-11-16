"""Time zones and timestamp formatting for shop-facing displays."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_ZONE = "America/New_York"


def zone_name(value):
    try:
        return ZoneInfo(value).key
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise ValueError("Enter an IANA time zone such as America/New_York.") from None


def timestamp_label(value, zone):
    if not value:
        return ""
    try:
        instant = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return str(value)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(ZoneInfo(zone)).strftime("%b %d, %Y %I:%M %p %Z")
