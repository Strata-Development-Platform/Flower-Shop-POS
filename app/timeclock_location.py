"""One mobile clock-in fix per shift. Never infer a punch from the selected work location."""
from contextlib import closing
from http.client import HTTPSConnection, HTTPException
import json
from math import asin, cos, isfinite, radians, sin, sqrt
import os
from urllib.parse import urlencode

if __package__:
    from . import staff, timeclock as tc
else:
    import staff
    import timeclock as tc


def number(value, limit):
    return type(value) in (int, float) and -limit <= value <= limit and isfinite(value)


def coordinates(point):
    return (isinstance(point, dict) and number(point.get("latitude"), 90)
            and number(point.get("longitude"), 180))


def validate(gps, now):
    if (not coordinates(gps) or not number(gps.get("accuracy"), 20_040_000)
            or gps["accuracy"] <= 0 or type(gps.get("captured")) is not int):
        raise tc.TimeError("Allow precise location on this phone and try Clock in again.")
    if not now - 60 <= gps["captured"] <= now + 15:
        raise tc.TimeError("The location reading is out of date. Check the phone clock and try again.")


def record(db, card, gps, now, sample):
    address = source = None
    if sample:
        # Public visitors share one shop. Never retain a visitor's real coordinates.
        if __package__:
            from . import demo_customers as shop
        else:
            import demo_customers as shop
        gps = {"latitude": shop.SHOP_LAT, "longitude": shop.SHOP_LON, "accuracy": 10, "captured": now}
        address, source = f"{shop.SHOP_STREET}, {shop.SHOP_LOCALITY}", "sample"
    else:
        validate(gps, now)
    db.execute("""INSERT INTO time_checkins(card,latitude,longitude,accuracy,captured,recorded,address,source)
        VALUES(?,?,?,?,?,?,?,?)""", (card, gps["latitude"], gps["longitude"], gps["accuracy"],
                                    gps["captured"], now, address, source))


def distance(point, lat, lon):
    a, b = radians(point["latitude"]), radians(lat)
    h = sin((a-b)/2)**2 + cos(a)*cos(b)*sin(radians(point["longitude"]-lon)/2)**2
    return 12742000 * asin(sqrt(min(h, 1)))


def registered_address(pos, db, loc):
    settings = pos.read_settings(db, location=loc)
    street = str(settings.get("shop_addr1") or "").strip()
    locality = str(settings.get("shop_addr2") or "").strip()
    return ", ".join(filter(None, [street, locality])) if street else ""


def nearby_shop(pos, db, point):
    # Only use an explicitly pinned site, and never apply a pin to a changed address.
    matches = []
    for (loc,) in db.execute("SELECT id FROM locations WHERE active=1"):
        pin = staff.location_settings(db, loc).get("timeclock_pin")
        if not coordinates(pin) or not pin.get("address") or pin["address"] != registered_address(pos, db, loc):
            continue
        meters = distance(point, pin["latitude"], pin["longitude"])
        if meters <= 50 and point["accuracy"] <= 100:
            matches.append((meters, pin["address"]))
    return min(matches)[1] if matches else None


def provider_key():
    return os.getenv("POS_TIMECLOCK_GEOCODIO_KEY", "").strip()


def reverse(point, key):
    """Send only the coordinates to the explicitly configured provider."""
    query = urlencode({"q": "%.7f,%.7f" % (point["latitude"], point["longitude"]), "limit": 5})
    connection = HTTPSConnection("api.geocod.io", timeout=3)
    try:
        connection.request("GET", "/v2.2/reverse?" + query, headers={"Authorization": "Bearer " + key})
        response = connection.getresponse()
        if response.status != 200:
            return None
        payload = json.loads(response.read(65536))
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            return None
        matches = []
        for result in results:
            if not isinstance(result, dict):
                continue
            address, loc = result.get("formatted_address"), result.get("location")
            if (not isinstance(address, str) or not address.strip() or len(address) > 500 or
                    not isinstance(loc, dict) or not number(loc.get("lat"), 90) or not number(loc.get("lng"), 180)):
                continue
            if result.get("accuracy_type") in ("place", "nearest_place", "state", "county", "zip", "country"):
                continue
            matches.append((distance(point, loc["lat"], loc["lng"]), " ".join(address.split())))
        return min(matches)[1] if matches else None
    except (OSError, HTTPException, ValueError, RecursionError):
        return None
    finally:
        connection.close()


def resolve(pos, card, now):
    """Claim a pending lookup before network I/O. Never hold a write lock during the request."""
    if getattr(pos, "DEMO_MODE", False) or getattr(pos, "LIVE_DEMO", False):
        return
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        point = tc.row(db, "SELECT * FROM time_checkins WHERE card=? AND address IS NULL AND retry_at<=?", (card, now))
        if not point:
            return
        address = nearby_shop(pos, db, point)
        if address:
            db.execute("UPDATE time_checkins SET address=?,source='shop' WHERE card=?", (address, card))
            return
        key = provider_key()
        delay = (60, 300, 1800, 21600, 86400)[min(point["attempts"], 4)]
        db.execute("UPDATE time_checkins SET attempts=attempts+1,retry_at=? WHERE card=?",
                   (now + (delay if key else 86400), card))
    if key:
        address = reverse(point, key)
        if address:
            with closing(pos.get_rw()) as db, db:
                db.execute("""UPDATE time_checkins SET address=?,source='geocodio'
                    WHERE card=? AND recorded=? AND latitude=? AND longitude=? AND address IS NULL""",
                           (address, card, point["recorded"], point["latitude"], point["longitude"]))


def stamp(db, card):
    return tc.row(db, """SELECT latitude,longitude,accuracy,captured,recorded,address,source
                         FROM time_checkins WHERE card=?""", (card,))


def pin_shop(pos, db, actor, data, now):
    loc = tc.integer(data.get("location"), "location")
    if not db.execute("SELECT 1 FROM locations WHERE id=? AND active", (loc,)).fetchone():
        raise tc.TimeError("Choose an active location.")
    settings = staff.location_settings(db, loc)
    before = settings.pop("timeclock_pin", None)
    if data.get("remove") is not True:
        address = registered_address(pos, db, loc)
        if not address or data.get("address") != address:
            raise tc.TimeError("Check the store address in Staff & locations, then refresh.")
        if not coordinates(data):
            raise tc.TimeError("Enter the latitude and longitude of this work location.")
        settings["timeclock_pin"] = {"address": address, "latitude": data["latitude"], "longitude": data["longitude"]}
        db.execute("UPDATE time_checkins SET retry_at=? WHERE address IS NULL", (now,))
    db.execute("UPDATE locations SET settings=? WHERE id=?", (json.dumps(settings), loc))
    tc.history(db, actor, "timeclock_pin", now, before={"location": loc, "pin": before},
               after={"location": loc, "pin": settings.get("timeclock_pin")})
    return {"ok": True}


def retry_pending(pos, now):
    if getattr(pos, "DEMO_MODE", False) or getattr(pos, "LIVE_DEMO", False):
        return
    with closing(pos.get_db()) as db:
        cards = [r[0] for r in db.execute("""SELECT card FROM time_checkins
            WHERE address IS NULL AND retry_at<=? ORDER BY retry_at,card LIMIT 8""", (now,))]
    for card in cards:
        resolve(pos, card, now)
