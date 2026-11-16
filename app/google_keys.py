"""Write-only Google API credentials for the POS server."""

import os
from pathlib import Path
import re
import tempfile


SERVICES = {"places": "POS_GOOGLE_PLACES_API_KEY", "routes": "POS_GOOGLE_ROUTES_API_KEY"}


def source(directory, service):
    # Resolve only fixed service names. Saved keys override deployment defaults.
    if (directory / ("google-" + service + "-key")).is_file():
        return "saved"
    return "environment" if os.environ.get(SERVICES[service]) else "missing"


def read(directory, service):
    try:
        return (directory / ("google-" + service + "-key")).read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return os.environ.get(SERVICES[service])


def save(directory, service, value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", value.strip()):
        raise ValueError("Enter a valid Google API key.")
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = directory / ("google-" + service + "-key")
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".google-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(value.strip().encode("ascii"))
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def remove(directory, service):
    (directory / ("google-" + service + "-key")).unlink(missing_ok=True)
