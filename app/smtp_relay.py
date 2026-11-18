"""Configure the shop SMTP relay and share connection handling for tests and delivery."""

from contextlib import contextmanager

from dataclasses import dataclass
from email.errors import HeaderParseError
from email.headerregistry import Address
from ipaddress import ip_address
import json
from pathlib import Path
import re
import smtplib
import ssl
import tempfile
import os

if __package__:
    from .network_access import is_local
else:
    from network_access import is_local


SETTINGS = {
    "smtp_enabled": ("0", "Enable SMTP relay", "bool"),
    "smtp_host": ("", "Relay host", "text"),
    "smtp_port": ("587", "Port", "int"),
    "smtp_security": ("starttls", "Encryption", "text"),
    "smtp_username": ("", "SMTP username", "text"),
    "smtp_from_address": ("", "From email address", "text"),
    "smtp_from_name": ("", "From name", "text"),
    "smtp_reply_to": ("", "Reply-to email address", "text"),
}
SECURITY = [("starttls", "TLS (STARTTLS)"), ("tls", "SSL/TLS (implicit)"),
            ("plain", "Plain (private LAN relay)")]
STANDARD_PORTS = {"starttls": "587", "tls": "465"}
PROVIDERS = {
    "gmail": {"label": "Gmail / Google Workspace", "host": "smtp.gmail.com", "security": "starttls",
              "help": "Enter your full email address and a Google app password. App passwords require 2-Step Verification when available for your account."},
    "yahoo": {"label": "Yahoo Mail", "host": "smtp.mail.yahoo.com", "security": "tls",
              "help": "Enter your full Yahoo Mail address and a Yahoo app password."},
    "aol": {"label": "AOL Mail", "host": "smtp.aol.com", "security": "tls",
            "help": "Enter your full AOL Mail address and an AOL app password."},
    "icloud": {"label": "iCloud Mail", "host": "smtp.mail.me.com", "security": "starttls",
               "help": "Enter your full iCloud Mail address and an Apple app-specific password."},
}
PASSWORD_FILE_PREFIX = "\0smtp-password-v1\n"
PASSWORD_MAX_BYTES = 1024


@dataclass(frozen=True)
class Relay:
    host: str
    port: int
    security: str
    username: str


def validate_address(value, label):
    try:
        address = Address(addr_spec=value)
        if not address.username or not address.domain:
            raise ValueError
    except (ValueError, HeaderParseError):
        raise ValueError(f"Enter a valid {label.lower()}.") from None


def encryption_mode(value):
    mode = str(value).strip().lower()
    return "tls" if mode == "ssl" else mode


def validated_settings(settings, *, test=False):
    values = {key: str(settings.get(key, default)).strip() for key, (default, _, _) in SETTINGS.items()}
    security = values["smtp_security"] = encryption_mode(values["smtp_security"])
    if "smtp_port" not in settings and security in STANDARD_PORTS:
        values["smtp_port"] = STANDARD_PORTS[security]
    host = values["smtp_host"]
    if host:
        try:
            ip_address(host)
        except ValueError:
            try:
                host = host.encode("idna").decode("ascii")
            except UnicodeError:
                raise ValueError("Enter an SMTP hostname or IP address.") from None
            if len(host) > 253 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.I)
                                      for label in host.rstrip(".").split(".")):
                raise ValueError("Enter an SMTP hostname or IP address.") from None
            values["smtp_host"] = host
    try:
        port = int(values["smtp_port"])
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError("Enter an SMTP port between 1 and 65535.") from None
    values["smtp_port"] = str(port)
    if values["smtp_security"] not in dict(SECURITY):
        raise ValueError("Choose a supported SMTP encryption option.")
    if values["smtp_security"] == "plain" and ((host and not is_local(host)) or values["smtp_username"]):
        raise ValueError("Plain SMTP requires a private LAN IP address and an empty username.")
    for key in ("smtp_username", "smtp_from_name", "smtp_from_address", "smtp_reply_to"):
        if any(ord(c) < 32 or ord(c) == 127 for c in values[key]) or len(values[key]) > 254:
            raise ValueError(f"Enter a valid {SETTINGS[key][1].lower()}.")
    for key in ("smtp_from_address", "smtp_reply_to"):
        if values[key]:
            validate_address(values[key], SETTINGS[key][1])
    if (test or values["smtp_enabled"] == "1") and not (host and values["smtp_from_address"]):
        raise ValueError("Enter the relay host and from email address.")
    return values


def password_identity(settings):
    host = str(settings.get("smtp_host") or "").strip().rstrip(".").casefold()
    return [host, str(settings.get("smtp_username") or "").strip()]


def password_entry(path):
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, ""
    if not content.startswith(PASSWORD_FILE_PREFIX):
        return None, content
    try:
        identity, password = json.loads(content[len(PASSWORD_FILE_PREFIX):])
        if (not isinstance(identity, list) or len(identity) != 2
                or not all(isinstance(part, str) for part in identity) or not isinstance(password, str)):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("The saved SMTP password could not be read. Save the password again.") from None
    return identity, password


def read_password(path, settings=None):
    identity, password = password_entry(path)
    if identity is not None and (settings is None or identity != password_identity(settings)):
        return ""
    return password


def password_configured(path, settings):
    try:
        return bool(password_identity(settings)[1] and read_password(path, settings))
    except (OSError, ValueError):
        return False


def bind_legacy_password(path, settings):
    identity, password = password_entry(path)
    if identity is None and password:
        save_password(path, password, settings)


def save_password(path, password, settings=None):
    if not isinstance(password, str) or not password.strip() or "\0" in password:
        raise ValueError("Enter the SMTP password.")
    encoded = password.encode("utf-8")
    if len(encoded) > PASSWORD_MAX_BYTES:
        raise ValueError("The SMTP password is too long.")
    if settings is not None:
        encoded = (PASSWORD_FILE_PREFIX + json.dumps([password_identity(settings), password])).encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".smtp-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(encoded)
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


class RelayError(Exception):
    pass


def delivery_settings(settings, password):
    if settings.get("smtp_enabled") != "1":
        raise ValueError("Enable the SMTP relay in Settings to send statements.")
    values = validated_settings(settings)
    if values["smtp_username"] and not password:
        raise ValueError("Save the SMTP password in Settings to send statements.")
    return values


def test_connection(settings, password):
    with connected(settings, password):
        pass


@contextmanager
def connected(settings, password):
    values = validated_settings(settings, test=True)
    relay = Relay(values["smtp_host"], int(values["smtp_port"]), values["smtp_security"], values["smtp_username"])
    if relay.username and not password:
        raise ValueError("Save the SMTP password before connecting.")
    context = ssl.create_default_context()
    try:
        if relay.security == "tls":
            connection = smtplib.SMTP_SSL(relay.host, relay.port, timeout=5, context=context)
        else:
            connection = smtplib.SMTP(relay.host, relay.port, timeout=5)
        with connection as client:
            if relay.security == "starttls":
                client.starttls(context=context)
            code, message = client.ehlo()
            if code != 250:
                raise smtplib.SMTPHeloError(code, message)
            if relay.username:
                client.login(relay.username, password)
            yield client
    except smtplib.SMTPAuthenticationError as exc:
        raise RelayError("The SMTP relay rejected authentication.") from exc
    except ssl.SSLCertVerificationError as exc:
        raise RelayError("The SMTP relay certificate could not be verified.") from exc
    except UnicodeError as exc:
        raise RelayError("The SMTP relay's authentication method requires supported credential characters.") from exc
    except (OSError, smtplib.SMTPException) as exc:
        raise RelayError("Could not establish the SMTP session. Check the host, port and encryption setting.") from exc
