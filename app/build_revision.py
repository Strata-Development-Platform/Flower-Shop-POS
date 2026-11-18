"""Read the Git revision stamped into a POS release."""

import re

FILENAME = "build-revision.txt"


def normalize(value):
    value = (value or "").strip().lower()
    return value if re.fullmatch(r"[0-9a-f]{40}", value) else None


def packaged(app_directory):
    try:
        value = (app_directory / FILENAME).read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return None
    return normalize(value)
