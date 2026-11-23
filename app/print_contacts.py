"""Format captured and POS contact information for printed documents."""

from dataclasses import dataclass
from html import escape, unescape
import json
import re


BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
EMAIL = re.compile(r"(?:e-?mail\s*:\s*)?[^\s@]+@[^\s@]+\.[^\s@]+", re.IGNORECASE)
PHONE_NUMBER = (r"(?:\+?1[ .-]?)?(?:\(\d{3}\)[ .-]?|\d{3}[ .-]?)?\d{3}[ .-]?\d{4}"
                r"(?:\s*(?:ext\.?|x|#)\s*\d+)?")
PHONE = re.compile(r"(?:phone|tel|telephone|mobile|home|cell|fax)\s*:\s*.+|"
                   + PHONE_NUMBER + r"(?:\s*[-–]\s*[^\d]+)?", re.IGNORECASE)
CARD_NUMBER = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
ZIP = re.compile(r"\d{5}(?:-\d{4})?")
STATE_ZIP = re.compile(r"[A-Z]{2} \d{5}(?:-\d{4})?", re.IGNORECASE)
US_COUNTRY = {"us", "u.s.", "usa", "u.s.a.", "united states", "united states of america"}


def lines(*values):
    unique = {}
    for value in values:
        for line in BREAK.sub("\n", unescape(str(value or ""))).splitlines():
            line = " ".join(line.split())
            if line and not CARD_NUMBER.search(line):
                unique.setdefault(line.casefold(), line)
    return tuple(unique.values())


def markup(values):
    return "<br>".join(escape(value) for value in values)


def postal_lines(address):
    result = []
    for line in lines(address):
        pieces = [part.strip() for part in line.split(",")]
        # The archive stores street, city, state and ZIP as a comma-delimited field.
        country = []
        if pieces[-1].casefold() in US_COUNTRY and len(pieces) >= 4:
            country = [pieces.pop()]
        separate_zip = len(pieces) >= 3 and ZIP.fullmatch(pieces[-1]) and all(pieces[-3:])
        if separate_zip:
            pieces[-2:] = [f"{pieces[-2]} {pieces[-1]}"]
        if len(pieces) >= 2 and (separate_zip or STATE_ZIP.fullmatch(pieces[-1]) or country):
            if len(pieces) > 2:
                result.append(", ".join(pieces[:-2]))
            result.append(f"{pieces[-2]}, {pieces[-1]}")
            result.extend(country)
        else:
            result.append(line)
    return tuple(result)


def has_postal_address(address):
    parts = [part for part in postal_lines(address) if part.casefold() not in US_COUNTRY | {"canada", "ca"}]
    postal_code = r"(?:\d{5}(?:-\d{4})?|[A-Z]\d[A-Z] ?\d[A-Z]\d)"
    if not parts or not re.search(r"(?<!\w)" + postal_code + r"$", parts[-1], re.IGNORECASE):
        return False
    return len(parts) > 1 or bool(re.match(r"^(?:\d+\s+\S+|P\.?\s*O\.?\s+Box\s+\d+)\s+",
                                            parts[0], re.IGNORECASE))


def postal_and_channels(values):
    postal, channels = [], []
    for line in values:
        if EMAIL.fullmatch(line) or PHONE.fullmatch(line):
            channels.append(line)
        elif line.casefold() in US_COUNTRY and postal and re.search(r"\b\d{5}(?:-\d{4})?$", postal[-1]):
            continue
        else:
            postal.append(line)
    return tuple(postal), tuple(channels)


@dataclass(frozen=True)
class Contact:
    postal: tuple
    channels: tuple = ()

    def html(self, *, include_channels=False):
        values = self.postal
        if include_channels:
            values += self.channels
        return markup(values)


def profile_contact(name, company, address, *, phone=None, email=None, company_first=False):
    names, companies = lines(name), lines(company)
    if len(names) == len(companies) == 1 and names[0].casefold().endswith(" " + companies[0].casefold()):
        names = lines(names[0][:-len(companies[0])].rstrip(" ,"))
    identity = companies + names if company_first else names + companies
    postal, channels = postal_and_channels(lines(*identity, *postal_lines(address)))
    return Contact(postal, lines(*channels, phone, email))


def comparable(value):
    return " ".join(BREAK.sub(" ", unescape(str(value or ""))).split()).casefold()


def stored_contact(order, role):
    text = order.get(f"{role}_text")
    raw_lines = order.get(f"{role}_lines")
    if isinstance(raw_lines, str):
        try:
            raw_lines = json.loads(raw_lines)
        except ValueError:
            raw_lines = None
    captured = [line for line in raw_lines if isinstance(line, str) and line.strip()] if isinstance(raw_lines, list) else []
    if captured:
        flattened = comparable(" ".join(captured))
        text_key = comparable(text)
        email = comparable(order.get(f"{role}_email"))
        without_email = re.sub(r"(?<!\S)" + re.escape(email) + r"(?!\S)", "", text_key, count=1) if email else text_key
        if not text_key or text_key == flattened or comparable(without_email) == flattened:
            return lines(*captured)
    return lines(text)


def separate_identity(values, name, address):
    if not values or not name:
        return values
    first, *rest = values
    if first.casefold().startswith(name.casefold() + ","):
        return lines(name, *postal_lines(first[len(name) + 1:]), *rest)
    if not rest and first.casefold().startswith(name.casefold() + " "):
        for suffix in (" ".join(postal_lines(address)), " ".join(lines(address))):
            if suffix and first.casefold().endswith(" " + suffix.casefold()):
                company = first[len(name):-len(suffix)].strip(" ,")
                return lines(name, company, *postal_lines(address))
    return values


def order_contact(order, role):
    sender = role == "sender"
    name = (order.get("billing_name") or order.get("customer_name")) if sender else order.get("shipping_name")
    name = " ".join(str(name or "").split())
    address = order.get("billing_addr_raw" if sender else "shipping_addr_raw")
    email = order.get(f"{role}_email")
    captured = separate_identity(stored_contact(order, role), name, address)
    postal, channels = postal_and_channels(lines(*(part for value in captured for part in postal_lines(value))))
    if not postal or (len(postal) == 1 and comparable(postal[0]) == comparable(name)):
        company = order.get("billing_company") if sender else None
        fallback = profile_contact(name, company, address)
        postal = fallback.postal
        channels += fallback.channels
        if sender and not email:
            email = order.get("customer_email")
    return Contact(postal, lines(*channels, email))


def bill_to(order):
    name = order.get("billing_name") or order.get("customer_name")
    address = order.get("billing_addr_raw")
    company = order.get("billing_company")
    billing = profile_contact(name, company, address, email=order.get("customer_email"))
    sender = order_contact(order, "sender")
    if not billing.postal:
        return sender
    # Imported sender lines can retain a business or unit omitted by the billing summary.
    # Use that fuller copy when it identifies the billed person and the same street.
    street = postal_lines(address)
    if order.get("source") != "clone" and street:
        identity = before_street(sender, street[0])
        if identity and comparable(name) in {comparable(identity[0]), comparable(" ".join(identity))}:
            return sender
    return billing


def before_street(contact, street):
    street_key = comparable(street)
    for index, line in enumerate(contact.postal):
        if comparable(line) == street_key:
            return contact.postal[:index]
    return ()


def identity_lines(order, role, fallback=None):
    name = (order.get("billing_name") or order.get("customer_name")) if role == "sender" else order.get("shipping_name")
    address = order.get("billing_addr_raw" if role == "sender" else "shipping_addr_raw")
    street = postal_lines(address)
    contact = order_contact(order, role)
    identity = before_street(contact, street[0]) if street else ()
    return identity or lines(name or fallback) or contact.postal[:1]
