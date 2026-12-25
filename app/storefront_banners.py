"""Optional, theme-owned banner calendar. Only image overrides belong to the storefront draft."""
from datetime import date, timedelta
import re

SEASONS = {"spring": "Mar – May", "summer": "Jun – Aug", "autumn": "Sep – Nov", "winter": "Dec – Feb"}
FOCUS = ("center", "top", "bottom", "left", "right")
MAX_SLOTS = 40


def valid_key(key):
    return (isinstance(key, str) and key != "constructor"
            and re.fullmatch(r"[a-z][a-z0-9-]{0,47}", key))


def check_calendar(slots, assets):
    """Require a complete fallback year, packaged images and bounded, explicit holiday windows."""
    if not isinstance(slots, dict) or len(slots) > MAX_SLOTS or (slots and not SEASONS.keys() <= slots.keys()):
        raise ValueError("Supply all four seasons and up to 36 holidays.")
    for key, row in slots.items():
        if (not valid_key(key) or not isinstance(row, dict)
                or not isinstance(row.get("label"), str) or not 1 <= len(row["label"].strip()) <= 60
                or not isinstance(row.get("alt"), str) or not 1 <= len(row["alt"].strip()) <= 220
                or row.get("image") not in assets or not row["image"].endswith((".jpg", ".jpeg", ".png", ".webp"))):
            raise ValueError("Each banner needs a key, label, description and listed image.")
        if key in SEASONS:
            if row.keys() & {"on", "before", "after"}:
                raise ValueError("Seasons are the default between holidays.")
            continue
        for field in ("before", "after"):
            n = row.get(field, 0)
            if type(n) is not int or not 0 <= n <= 60:
                raise ValueError("Use up to 60 days on either side of a holiday.")
        # A moving holiday can specify a local month/day for each year. No calendar
        # service, executable template logic, or system-wide country settings.
        days = row.get("on")
        if isinstance(days, str):
            days = {"2001": days}  # Reject Feb 29 as an every-year rule.
        if not isinstance(days, dict) or not 1 <= len(days) <= 200:
            raise ValueError("Choose a date for each holiday.")
        for year, day in days.items():
            if (not isinstance(year, str) or not re.fullmatch(r"[1-9][0-9]{3}", year)
                    or not isinstance(day, str) or not re.fullmatch(r"[0-9]{2}-[0-9]{2}", day)):
                raise ValueError("Use a month and day like 12-25 for each holiday.")
            date.fromisoformat(year + "-" + day)
    return slots


def window(row, today):
    """Current or next window, including the previous and next year's overlapping days."""
    for year in range(today.year - 1, today.year + 3):
        on = row["on"]
        if isinstance(on, dict):
            on = on.get(str(year))
        if on:
            event = date.fromisoformat(f"{year:04d}-{on}")
            end = event + timedelta(days=row.get("after", 0))
            if end >= today:
                return event - timedelta(days=row.get("before", 0)), event, end
    return None


def active(slots, overrides, today):
    # The closest occasion wins a shared window. Manifest order settles ties.
    selected = ("winter", "spring", "summer", "autumn")[(today.month % 12) // 3]
    nearest = None
    for key, row in slots.items():
        if key in SEASONS or overrides.get(key, {}).get("skip"):
            continue
        span = window(row, today)
        if span and span[0] <= today:
            distance = abs((span[1] - today).days)
            if nearest is None or distance < nearest:
                selected, nearest = key, distance
    return selected


def editor(slots, shop, now):
    today = now.date()
    items = []
    for key, row in slots.items():
        period = SEASONS.get(key)
        if not period:
            span = window(row, today)
            period = (f"{span[0]:%b %d} – {span[2]:%b %d, %Y}" if span else "No upcoming dates")
        items.append({"key": key, "label": row["label"], "image": row["image"].removeprefix("assets/"),
                      "period": period, "holiday": key not in SEASONS})
    return {"slots": items, "active": active(slots, shop.get("banners", {}), today),
            "day": today.isoformat(), "zone": str(now.tzinfo)}
