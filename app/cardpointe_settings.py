"""Private deployment-local configuration; not included in database backups."""
import json
import os
import re
import stat
import tempfile

ENVIRONMENTS = ("uat", "production")
FIELDS = ("site", "merchant_id", "username", "password")

def path_for(base, environment):
    if environment not in ENVIRONMENTS:
        raise ValueError("Choose UAT or production.")
    return base.with_name(base.name + "-" + environment)

def read(base, environment):
    path = path_for(base, environment)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("Credential file permissions are unsafe.")
        data = json.loads(handle.read(8193))
    return validate(data)

def validate(data):
    if not isinstance(data, dict) or set(data) != set(FIELDS):
        raise ValueError("Provide site, merchant ID, username and password.")
    for key in FIELDS:
        value = data[key]
        if not isinstance(value, str) or not 1 <= len(value) <= 1024 or not value.isprintable():
            raise ValueError("Invalid credential field.")
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,63}", data["site"]):
        raise ValueError("Enter the assigned gateway site identifier.")
    if not re.fullmatch(r"[0-9]{1,32}", data["merchant_id"]):
        raise ValueError("Enter a valid merchant ID.")
    if ":" in data["username"]:
        raise ValueError("Invalid API username.")
    return dict(data)

def save(base, environment, data):
    path = path_for(base, environment)
    data = validate(data)
    fd, temp = tempfile.mkstemp(prefix=".cardpointe-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def public_status(base):
    environments = {}
    for environment in ENVIRONMENTS:
        data = read(base, environment)
        environments[environment] = {"configured": data is not None,
                                     "site": data["site"] if data else "",
                                     "merchant_id": data["merchant_id"] if data else "",
                                     "username": data["username"] if data else ""}
    return {"provider": "offline", "activation_available": False, "environments": environments}
