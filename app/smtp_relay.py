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
import socket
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
    "smtp_limit_per_minute": ("0", "POS messages per minute (0 = automatic)", "int"),
    "smtp_limit_per_day": ("0", "POS messages per 24 hours (0 = automatic)", "int"),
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
LIMIT_FIELDS = {"smtp_limit_per_minute": 1000, "smtp_limit_per_day": 10000}
MAILBOX_LIMITS = {
    "smtp.gmail.com": (20, 300),
    "smtp-relay.gmail.com": (60, 1000),
}


def send_limits(settings):
    host = settings["smtp_host"].rstrip(".").casefold()
    defaults = MAILBOX_LIMITS.get(host, (3, 0))
    return tuple(int(settings.get(key, 0)) or default for key, default in zip(LIMIT_FIELDS, defaults))


def limit_delay(exc):
    """Return a cooldown for a relay-wide refusal, including quota-style 5xx replies."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        replies = exc.recipients.values()
    elif isinstance(exc, smtplib.SMTPResponseException):
        replies = [(exc.smtp_code, exc.smtp_error)]
    else:
        return 0
    delay = 0
    for code, response in replies:
        response = response.decode("ascii", errors="replace") if isinstance(response, bytes) else str(response)
        response = response.casefold()
        if re.search(r"daily.{0,60}(?:limit|quota)|(?:limit|quota).{0,60}(?:per day|24.hour)", response):
            return 86400
        if (code == 421 or 400 <= code < 500 and re.search(r"\b4\.7\.\d+\b", response)
                or re.search(r"rate.limit|sending (?:limit|quota)|too many (?:messages|connections)|throttl", response)):
            delay = 900
    return delay


def temporary_refusal(exc):
    """Only retry explicit 4xx replies. A disconnect may follow acceptance."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return bool(exc.recipients) and all(400 <= code < 500 for code, _ in exc.recipients.values())
    return isinstance(exc, smtplib.SMTPResponseException) and 400 <= exc.smtp_code < 500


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
    for key, maximum in LIMIT_FIELDS.items():
        if not re.fullmatch(r"[0-9]{1,5}", values[key]) or int(values[key]) > maximum:
            raise ValueError(f"Enter a whole number from 0 to {maximum} for {SETTINGS[key][1]}.")
        values[key] = str(int(values[key]))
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
    phase = "opening the connection"
    try:
        if relay.security == "tls":
            connection = smtplib.SMTP_SSL(relay.host, relay.port, timeout=5, context=context)
        else:
            connection = smtplib.SMTP(relay.host, relay.port, timeout=5)
        with connection as client:
            if relay.security == "starttls":
                phase = "starting TLS"
                client.starttls(context=context)
            phase = "checking SMTP capabilities"
            code, message = client.ehlo()
            if code != 250:
                raise smtplib.SMTPHeloError(code, message)
            if relay.username:
                phase = "authenticating"
                client.login(relay.username, password)
            phase = "using the session"
            yield client
            phase = "closing the session"
    except smtplib.SMTPAuthenticationError as exc:
        raise RelayError("The SMTP relay rejected authentication. Verify the username and saved password. "
                         "Use an app password if the provider requires one.") from exc
    except socket.gaierror as exc:
        raise RelayError("The POS server could not resolve the SMTP hostname. Check the hostname and server DNS.") from exc
    except ConnectionRefusedError as exc:
        raise RelayError(f"The SMTP connection was refused on port {relay.port}. Check the port and the POS server's outbound access.") from exc
    except ssl.SSLCertVerificationError as exc:
        raise RelayError("The SMTP relay certificate could not be verified.") from exc
    except ssl.SSLError as exc:
        raise RelayError("The SMTP TLS handshake failed. Verify that the port matches the relay's encryption mode.") from exc
    except smtplib.SMTPNotSupportedError as exc:
        if phase == "starting TLS":
            raise RelayError("The SMTP relay did not offer STARTTLS. Verify the provider's port and encryption mode.") from exc
        if phase == "authenticating":
            raise RelayError("The SMTP relay did not offer password authentication on this connection.") from exc
        raise RelayError(f"The SMTP relay did not support the request while {phase}.") from exc
    except smtplib.SMTPResponseException as exc:
        status = f" (SMTP {exc.smtp_code})" if 100 <= exc.smtp_code <= 599 else ""
        raise RelayError(f"The SMTP relay returned an unexpected response while {phase}{status}.") from exc
    except (TimeoutError, smtplib.SMTPServerDisconnected) as exc:
        if isinstance(exc, TimeoutError) or isinstance(exc.__context__, TimeoutError):
            raise RelayError(f"The SMTP connection timed out while {phase} on port {relay.port}. "
                             "Check outbound access from the POS server.") from exc
        raise RelayError(f"The SMTP relay closed the connection while {phase} on port {relay.port}.") from exc
    except UnicodeError as exc:
        raise RelayError("The SMTP relay's authentication method requires supported credential characters.") from exc
    except OSError as exc:
        raise RelayError(f"The POS server encountered an SMTP connection error while {phase} on port {relay.port}. "
                         "Check the relay settings and outbound access from the POS server.") from exc
