"""Order taker preferences and in-store pickup scheduling."""

from datetime import date, time
import re

if __package__:
    from . import financials, staff
else:
    import financials
    import staff


# Shared occasion choices for POS and public checkout. Keep imported event IDs stable.
EVENT_NAMES = {0: "Not chosen", 1: "Anniversary", 2: "Birthday", 3: "Congratulations",
               4: "Get Well", 5: "I'm Sorry", 6: "Love and Romance", 7: "Sympathy and Funeral",
               8: "Thank You", 9: "Graduation", 11: "Thinking Of You", 20: "Holiday", 21: "Other"}
OCCASION_CHOICES = tuple(sorted((name for event_id, name in EVENT_NAMES.items() if event_id), key=str.casefold))


# Floranext can supply the shipping method without an order type. Keep the
# original channel and never infer a local delivery from an address or fee.
LEGACY_HAND_DELIVERY_SQL = """(
    lower(trim(coalesce(order_type,''))) IN ('','unspecified')
    AND lower(trim(shipping_information)) IN ('hand delivery','hand delivery - hand delivery')
    AND trim(coalesce(pickup_time,'')) = ''
    AND lower(trim(coalesce(channel_suffix,''))) NOT GLOB 'pu*'
    AND lower(coalesce(increment_id,'')) NOT GLOB '*-pu*'
    AND replace(replace(lower(coalesce(channel_suffix,'') || ' ' || coalesce(increment_id,'')
        || ' ' || coalesce(detail_status,'')), ' ', ''), '-', '') NOT LIKE '%wireout%'
    AND lower(trim(coalesce(detail_status,''))) NOT IN ('pickup','picked up','ready for pickup','taken')
    AND lower(trim(coalesce(channel_suffix,''))) NOT GLOB 'taken*'
    AND lower(coalesce(increment_id,'')) NOT GLOB '*-taken*'
)"""
EFFECTIVE_TYPE_SQL = f"CASE WHEN {LEGACY_HAND_DELIVERY_SQL} THEN 'Imported / Delivery' ELSE order_type END"


def repair_hand_deliveries(con):
    # The caller holds the schema upgrade transaction. Once repaired, the
    # explicit type excludes the row from subsequent upgrades.
    con.execute(f"""INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new)
        SELECT strftime('%Y-%m-%dT%H:%M:%SZ','now'),'legacy fulfillment repair',
               'orders',entity_id,'order_type',order_type,'Imported / Delivery'
        FROM orders WHERE {LEGACY_HAND_DELIVERY_SQL}""")
    con.execute(f"UPDATE orders SET order_type='Imported / Delivery' WHERE {LEGACY_HAND_DELIVERY_SQL}")


def migrate(con):
    repair_hand_deliveries(con)
    con.execute("""CREATE TABLE IF NOT EXISTS order_taker_preferences (
        administrator INTEGER NOT NULL REFERENCES staff_accounts(id),
        location INTEGER NOT NULL REFERENCES locations(id),
        employee INTEGER NOT NULL REFERENCES staff_accounts(id),
        PRIMARY KEY(administrator, location)
    )""")


def taker_choices(con, user):
    sales_roles = sorted(role for role, permissions in staff.ROLE_PERMISSIONS.items() if "sell" in permissions)
    slots = ",".join("?" for _ in sales_roles)
    employees = [dict(row) for row in con.execute(f"""SELECT a.id,a.name FROM staff_accounts a
        WHERE a.active AND (a.company_role IN ('owner','admin') OR EXISTS (
            SELECT 1 FROM staff_locations s WHERE s.staff_id=a.id AND s.location_id=? AND s.grant_name IN ({slots})
        )) ORDER BY a.name COLLATE NOCASE,a.id""", (user.location, *sales_roles))]
    saved = con.execute("SELECT employee FROM order_taker_preferences WHERE administrator=? AND location=?",
                        (user.id, user.location)).fetchone()
    selected = saved[0] if saved and any(row["id"] == saved[0] for row in employees) else None
    return {"employees": employees, "selected_id": selected}


def selected_taker(choices, employee_id):
    if type(employee_id) is int:
        for employee in choices["employees"]:
            if employee["id"] == employee_id:
                return employee
    raise ValueError("Choose an active employee who can take orders at this location.")


def save_taker(con, user, employee_id):
    choices = taker_choices(con, user)
    selected_taker(choices, employee_id)
    con.execute("""INSERT INTO order_taker_preferences(administrator,location,employee) VALUES(?,?,?)
        ON CONFLICT(administrator,location) DO UPDATE SET employee=excluded.employee""",
                (user.id, user.location, employee_id))
    return choices["selected_id"]


def is_pickup(order):
    return (bool(re.search(r"\bpick[\s-]*up\b", str(order.get("order_type") or ""), re.IGNORECASE))
            or str(order.get("channel_suffix") or "").strip().casefold().split("-")[0] == "pu")


def validate_fulfillment_date(day):
    try:
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("Enter a valid fulfillment date.") from None
    return day


def validate_pickup(day, clock):
    try:
        if date.fromisoformat(day).isoformat() != day or not re.fullmatch(r"[0-9]{2}:[0-9]{2}", clock):
            raise ValueError
        time.fromisoformat(clock)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid pickup date and time.") from None


def pickup_schedule(order):
    day = financials.date_text(order.get("delivery_date")) or financials.date_text(order.get("delivery_date_disp"))
    clock = order.get("pickup_time")
    if not clock:
        # Archived delivery dates can carry a time. Midnight was used for date-only captures.
        match = re.match(r"^\d{4}-\d{2}-\d{2}[T ](\d{2}:\d{2})", order.get("delivery_date") or "")
        if match and match[1] != "00:00":
            clock = match[1]
    try:
        local_time = time.fromisoformat(clock).strftime("%I:%M %p").lstrip("0")
    except (TypeError, ValueError):
        local_time = None
    if not day and not local_time:
        return "Date and time pending"
    return f"{day or 'Date not recorded'} · {local_time or 'Time not recorded'}"


def needs_recipient(order):
    return not is_pickup(order) and not re.search(r"(?:^|/)\s*Taken\s*$", str(order.get("order_type") or ""), re.I)


def contact_parts(body, role, buyer=None, billing_address=""):
    """Resolve explicit fields, captured contact blocks, then matching buyer data.

    An explicitly cleared field must stay empty; a different sender must never
    silently inherit the buyer's address or phone. Local placeholders are allowed.
    """
    if __package__:
        from . import print_contacts
    else:
        import print_contacts
    buyer = buyer or {}
    raw = body.get(role + "_lines")
    if isinstance(raw, str):
        import json
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    raw = raw if isinstance(raw, list) and raw else str(body.get(role + "_text") or "").splitlines()
    values = [part.strip() for line in raw if isinstance(line, str)
              for part in print_contacts.BREAK.sub("\n", line).splitlines() if part.strip()]
    channels = [line for line in values if print_contacts.PHONE.fullmatch(line)]
    postal = [line for line in values if not print_contacts.PHONE.fullmatch(line)
              and not print_contacts.EMAIL.fullmatch(line)]
    sender = role == "sender"
    fallback_name = (body.get("customer_name") or buyer.get("name") or body.get("billing_name")) if sender else body.get("shipping_name")
    def explicit(key, fallback):
        value = body[key] if key in body else fallback
        if value is None:
            return ""
        if not isinstance(value, str) or "\0" in value or len(value) > 5000:
            raise ValueError(f"Enter a valid {role} contact.")
        return value.strip()
    name = explicit(role + "_name", postal[0] if postal else fallback_name)
    same_buyer = sender and name.casefold() == str(fallback_name or "").strip().casefold()
    fallback_address = billing_address or body.get("billing_addr_raw") if same_buyer else ""
    fallback_phone = buyer.get("phone") if same_buyer else ""
    if not sender:
        fallback_address = body.get("shipping_addr_raw")
        fallback_phone = (body.get("wire_out") or {}).get("phone")
    address = explicit("sender_address" if sender else "shipping_address",
                       "\n".join(postal[1:]) if len(postal) > 1 else fallback_address)
    phone = explicit(role + "_phone", channels[0] if channels else fallback_phone)
    return {"name": name, "address": address, "phone": phone}


def validate_contacts(contacts, *, recipient=True):
    for role in ("sender", "recipient") if recipient else ("sender",):
        for key in ("name", "address", "phone"):
            if not contacts[role][key]:
                raise ValueError(f"Enter the {role} {key} before completing the order.")


def checkout_contacts(body, buyer=None, billing_address=""):
    contacts = {role: contact_parts(body, role, buyer, billing_address) for role in ("sender", "recipient")}
    validate_contacts(contacts, recipient=needs_recipient(body))
    return contacts


def contact_text(contact, company=None):
    # Label a deliberate short placeholder so future edits/printing can still
    # distinguish the phone from the address, even when all three say 'x'.
    phone = contact["phone"]
    if __package__:
        from . import print_contacts
    else:
        import print_contacts
    if phone and not print_contacts.PHONE.fullmatch(phone):
        phone = "Phone: " + phone
    return "\n".join(str(part).strip() for part in (contact["name"], company, contact["address"], phone) if part)
