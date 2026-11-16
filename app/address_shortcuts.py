import re

"""Saved delivery addresses managed by the shop."""

SCHEMA = """CREATE TABLE IF NOT EXISTS shortcut_addresses (
  entity_id INTEGER PRIMARY KEY, company TEXT, street TEXT, city TEXT, postcode TEXT,
  telephone TEXT, full_address TEXT, geocode_lat TEXT, geocode_lng TEXT, status INTEGER,
  source TEXT DEFAULT 'live-capture'
)"""
REMOVED_IMPORT = "removed-live-capture"


def list_active(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='shortcut_addresses' AND type='table'").fetchone():
        return []
    venues = [dict(row) for row in db.execute(
        "SELECT entity_id,company,street,city,postcode,telephone,full_address FROM shortcut_addresses "
        "WHERE status=1 ORDER BY company COLLATE NOCASE,street COLLATE NOCASE,entity_id")]
    shipping = [row[0] for row in db.execute(
        "SELECT DISTINCT shipping_raw FROM customers WHERE shipping_raw IS NOT NULL AND shipping_raw<>''")]
    for venue in venues:
        street = str(venue["street"] or "").strip()
        city = str(venue["city"] or "").strip()
        postal = str(venue["postcode"] or "").strip()
        if not street or not city or not postal:
            continue
        pattern = re.compile(r"^" + re.escape(street) + r"[,\s]+" + re.escape(city)
                             + r"[,\s]+([A-Za-z][A-Za-z ]{1,40})\s+" + re.escape(postal) + r"(?:\s|$)", re.I)
        regions = {match.group(1).strip() for value in shipping if (match := pattern.search(value.strip()))}
        if len({region.casefold() for region in regions}) == 1:
            venue["region"] = sorted(regions)[0]
    return venues


def address_fields(body):
    if not isinstance(body, dict):
        raise ValueError("Send an address shortcut.")
    fields = (
        ("company", "Shortcut name", 120, True), ("street", "Street address", 200, True),
        ("city", "City", 100, True), ("region", "State or province", 100, False),
        ("postcode", "ZIP or postal code", 24, False), ("country", "Country", 100, False),
        ("telephone", "Phone", 40, False),
    )
    address = {}
    for key, label, limit, required in fields:
        value = body.get(key, "")
        if not isinstance(value, str) or len(value) > limit or any(ord(char) < 32 for char in value):
            raise ValueError(f"{label} must be a single line of up to {limit} characters.")
        address[key] = value.strip()
        if required and not address[key]:
            raise ValueError(f"Enter the {label.lower()}.")
    locality = ", ".join(filter(None, (address["city"], address.pop("region"))))
    locality = " ".join(filter(None, (locality, address["postcode"])))
    address["full_address"] = ", ".join(filter(None, (address["street"], locality, address.pop("country"))))
    return address


def add(db, body):
    address = address_fields(body)
    db.execute(SCHEMA)
    # Source imports use positive IDs. Keep shop-added shortcuts in their own range.
    eid = db.execute("SELECT MIN(0, COALESCE(MIN(entity_id), 0)) - 1 FROM shortcut_addresses").fetchone()[0]
    db.execute(
        "INSERT INTO shortcut_addresses(entity_id,company,street,city,postcode,telephone,full_address,status,source) "
        "VALUES (:entity_id,:company,:street,:city,:postcode,:telephone,:full_address,1,'clone')",
        {**address, "entity_id": eid},
    )
    return {"entity_id": eid, **address}


def get(db, eid):
    return db.execute(
        "SELECT entity_id,company,street,city,postcode,telephone,full_address FROM shortcut_addresses "
        "WHERE entity_id=? AND status=1", (eid,)).fetchone()


def update(db, eid, body):
    address = address_fields(body)
    db.execute("""UPDATE shortcut_addresses SET company=:company,street=:street,city=:city,postcode=:postcode,
        telephone=:telephone,full_address=:full_address,source='clone',
        geocode_lat=CASE WHEN full_address IS :full_address THEN geocode_lat END,
        geocode_lng=CASE WHEN full_address IS :full_address THEN geocode_lng END
        WHERE entity_id=:entity_id AND status=1""",
        {**address, "entity_id": eid})
    return {"entity_id": eid, **address}


def remove(db, eid):
    db.execute(SCHEMA)
    row = get(db, eid)
    if row is None:
        return None
    db.execute("UPDATE shortcut_addresses SET status=0,source=CASE WHEN source='live-capture' THEN ? ELSE source END "
               "WHERE entity_id=?", (REMOVED_IMPORT, eid))
    return dict(row)
