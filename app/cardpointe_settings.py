"""Private deployment-local configuration; not included in database backups."""
import json
import os
import re
import stat
import tempfile
import fcntl
from contextlib import contextmanager
from urllib.parse import urlsplit

ENVIRONMENTS = ("uat", "production")
FIELDS = ("site", "merchant_id", "username", "password")

def normalize_site(value):
    """Normalize an assigned site, hostname or HTTPS API URL to its site ID."""
    error = "Enter the assigned CardPointe hostname, HTTPS API URL or site identifier."
    # urlsplit discards some control characters. Reject them before parsing so
    # a malformed address cannot be silently changed into an accepted host.
    if not isinstance(value, str) or not value.isprintable():
        raise ValueError(error)
    value = value.strip()
    if re.fullmatch(r"[a-zA-Z0-9-]{1,63}", value):
        return value.lower()
    if "?" in value or "#" in value:
        raise ValueError(error)
    try:
        url = urlsplit(value if "://" in value else "https://" + value)
    except ValueError:
        raise ValueError(error) from None
    match = re.fullmatch(r"([a-zA-Z0-9-]{1,63})\.cardconnect\.com", url.netloc, re.I | re.ASCII)
    if (url.scheme.lower() != "https" or not match or url.path not in
            ("", "/", "/cardconnect/rest", "/cardconnect/rest/") or url.query or url.fragment):
        raise ValueError(error)
    return match.group(1).lower()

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
    data = dict(data)
    data["site"] = normalize_site(data["site"])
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

@contextmanager
def lock(base):
    """Serialize credential changes with processor operations across worker processes."""
    path=base.with_name(base.name+"-credentials.lock")
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077:
            raise ValueError("Unsafe gateway configuration lock.")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)

def validate_environment(data,environment):
    if environment not in ENVIRONMENTS:
        raise ValueError("Choose UAT or production.")
    data=validate(data)
    if data["site"].lower().endswith("-uat") != (environment=="uat"):
        raise ValueError("Use the assigned gateway site for the selected environment.")
    return data

def ensure_identity_preserved(db,old,new,environment):
    """Credentials may rotate, but historical transaction identity must survive."""
    if old and new and (old["site"].casefold(),old["merchant_id"])==(new["site"].casefold(),new["merchant_id"]):
        return
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_payment_attempts'").fetchone():
        return
    merchants={row[0] for row in db.execute(
        "SELECT DISTINCT merchant FROM gateway_payment_attempts WHERE provider='cardpointe' AND environment=?",
        (environment,))}
    if merchants and (not new or not old or merchants!={new["merchant_id"]} or
                      old["site"].casefold()!=new["site"].casefold()):
        raise ValueError("Existing gateway transactions require the original merchant and site for reconciliation.")
