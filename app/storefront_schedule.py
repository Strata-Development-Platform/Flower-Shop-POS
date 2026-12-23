"""Per-location website fulfillment rules. All deadlines use the selling shop's clock."""
import hashlib
import json
import re
from contextlib import closing
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

if __package__:
    from . import staff
else:
    import staff

KEY = "website_schedule"
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SUBSTITUTIONS = ("Our designers will make every effort to create your arrangement as closely as possible "
                 "to the design pictured or requested. Flowers, colors, greenery or containers may be "
                 "substituted based on availability. We will work to preserve the style, beauty and value of your arrangement.")
SAME_DAY = ("We will make every effort to deliver your order today. Depending on order volume, flower availability "
            "and delivery conditions, your order may arrive on the next available delivery day.")
DAY = timedelta(days=1)


def defaults():
    weekday = dict(mode="both", start="09:00", end="17:00", delivery="14:00", pickup="16:00")
    return dict(enabled=False, week=[weekday.copy() for _ in range(5)] + [
        dict(weekday, end="13:00", delivery="11:00", pickup="12:00"), dict(weekday, mode="closed")],
        exceptions=[], lead=60, policy="strict", today_pickup=True, timer=False, same_day=True,
        same_text=SAME_DAY, substitutions=False, substitution_text=SUBSTITUTIONS, scope="all", products=[])


def check(condition, message):
    if not condition:
        raise ValueError(message)


def iso(value):
    check(isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value), "Enter a valid date.")
    return date.fromisoformat(value)


def clean(raw):
    check(isinstance(raw, dict) and raw.keys() == defaults().keys(), "Review schedule settings.")
    for key in ("enabled", "today_pickup", "timer", "same_day", "substitutions"):
        check(type(raw[key]) is bool, "Review schedule switches.")
    check(raw["policy"] in ("strict", "best", "advance"), "Choose the same-day delivery policy.")
    check(raw["scope"] in ("all", "designer", "selected"), "Choose which arrangements require acknowledgment.")
    check(type(raw["lead"]) is int and 0 <= raw["lead"] <= 1440, "Enter 0–1440 preparation minutes.")
    check(isinstance(raw["products"], list) and len(raw["products"]) <= 3000 and
          all(isinstance(p, str) and 0 < len(p) <= 240 for p in raw["products"]), "Check selected products.")
    if raw["substitutions"] and raw["scope"] == "selected":
        check(raw["products"], "Select at least one product.")
    for key in ("substitution_text", "same_text"):
        check(isinstance(raw[key], str) and 0 < len(raw[key].strip()) <= 800, "Enter each policy in 1–800 characters.")
        raw[key] = raw[key].strip()
    if raw["timer"] or raw["policy"] == "best":
        raw["same_day"] = True
    check(isinstance(raw["week"], list) and len(raw["week"]) == 7, "Set hours for all seven days.")
    check(isinstance(raw["exceptions"], list) and len(raw["exceptions"]) <= 120, "Use up to 120 special schedules.")
    extra = {"name", "first", "last", "notice", "announce", "annual"}
    intervals = []
    for i, row in enumerate(raw["week"] + raw["exceptions"]):
        check(isinstance(row, dict) and row.keys() == ({"mode","start","end","delivery","pickup"} |
              (extra if i >= 7 else set())), "Review the schedule row.")
        mode = row["mode"]
        check(mode in ("closed", "pickup", "delivery", "both"), "Choose an availability option.")
        for key in ("start", "end", "delivery", "pickup"):
            check(isinstance(row[key], str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", row[key]),
                  "Enter valid hours and cutoffs.")
        if i >= 7:
            check(isinstance(row["name"], str) and 0 < len(row["name"].strip()) <= 80 and
                  type(row["annual"]) is bool and isinstance(row["notice"], str) and len(row["notice"]) <= 400
                  and type(row["announce"]) is int and 0 <= row["announce"] <= 90,
                  "Enter a holiday name, announcement and 0–90 advance notice days.")
            first, last = iso(row["first"]), iso(row["last"])
            check(first.year > 1 and last.year < 9999, "Review the special schedule year.")
            check(0 <= (last-first).days < 366, "Check the special schedule dates (one year maximum).")
            intervals.append(row)
        label = DAYS[i] if i < 7 else row["name"]
        if mode != "closed":
            check(row["start"] < row["end"], f"{label} must close after opening.")
            for service in ("delivery", "pickup"):
                if mode in ("both", service):
                    check(row[service] <= row["end"], f"{label} {service} cutoff must be at or before closing.")
    # Reject conflicting overrides, including annual recurrences across New Year.
    for i, row in enumerate(intervals):
        for other in intervals[:i]:
            a, b = (row, other) if other["annual"] else (other, row)
            first, last = iso(a["first"]), iso(a["last"])
            if a["annual"] and b["annual"] and first.year < iso(b["first"]).year:
                a, b = b, a
                first, last = iso(a["first"]), iso(a["last"])
            for year in range(first.year-1, last.year+1):
                period = occurrence(b, year)
                check(not period or period[1] < first or period[0] > last,
                      "Special dates overlap. Use one schedule for each date.")
    return raw


def occurrence(row, year):
    first, last = iso(row["first"]), iso(row["last"])
    if not row["annual"]:
        return first, last
    if year < first.year:
        return None
    try:
        return first.replace(year=year), last.replace(year=year + last.year - first.year)
    except ValueError:  # Feb 29 has no occurrence in an ordinary year.
        return None


def clock(db, location):
    return datetime.now(ZoneInfo(staff.location_time_zone(db, location)))


def configuration(db, location):
    return staff.location_settings(db, location).get(KEY)


def periods(cfg, today):
    if cfg["enabled"]:
        for row in cfg["exceptions"]:
            for year in range(today.year - 1, today.year + 2):
                span = occurrence(row, year)
                if span and span[1] >= today and span[0] <= today + timedelta(days=365):
                    yield *span, row
                if not row["annual"]:
                    break


def at(day, value, zone):
    return datetime.combine(day, datetime.strptime(value, "%H:%M").time(), zone)


def pretty(day):
    return day.strftime("%A, %B ") + str(day.day)


def hours(row):
    if row["mode"] == "closed":
        return "Closed"
    times = [datetime.strptime(row[k], "%H:%M").strftime("%I:%M %p").lstrip("0") for k in ("start", "end")]
    kind = "" if row["mode"] == "both" else " · " + row["mode"].title() + " only"
    return " – ".join(times) + kind


def availability(cfg, now):
    """Compact calendar. Each entry is [service, opening, closing] or null."""
    today = now.date()
    overrides = {}
    for first, last, rule in periods(cfg, today):
        for i in range((last-first).days+1):
            overrides[first+DAY*i] = rule
    def rule(day):
        return overrides.get(day, cfg["week"][day.weekday()])
    current = rule(today)
    calendar = {}
    next_delivery = None
    for index in range(366):
        day = today + index*DAY
        row = rule(day)
        if row["mode"] == "closed":
            continue
        calendar[day.isoformat()] = [row["mode"], row["start"], row["end"]]
        if index and not next_delivery and row["mode"] in ("both", "delivery"):
            next_delivery = pretty(day)
    def deadline(key):
        return int(at(today, current[key], now.tzinfo).timestamp())
    return dict(calendar=calendar, cutoff=deadline("delivery"),
                delivery_until=0 if cfg["policy"] == "advance" else deadline("end" if cfg["policy"] == "best" else "delivery"),
                pickup_until=deadline("pickup") if cfg["today_pickup"] else 0,
                lead=cfg["lead"], timer=cfg["timer"], fallback=next_delivery,
                same_text=cfg["same_text"] if cfg["same_day"] else "")


def applies(cfg, product):
    if not cfg["substitutions"] or product.get("checkout_addon"):
        return False
    if cfg["scope"] == "selected":
        return product.get("sku") in cfg["products"]
    if cfg["scope"] == "designer":
        return any(re.search(r"\bdesigner(?:['’]?s)?[ -]+choice\b", product.get(k, ""), re.I)
                   for k in ("title", "collection", "additional_collections", "category"))
    return True


def context(db, stores):
    configs = {}
    catalog = None
    for store in stores:
        location = store["id"]
        cfg = configuration(db, location)
        if not cfg or not (cfg["enabled"] or cfg["substitutions"]):
            continue
        now = clock(db, location)
        info = dict(today=now.date().isoformat(), now=int(now.timestamp()), zone=str(now.tzinfo))
        if cfg["enabled"]:
            info.update(availability(cfg, now))
        if cfg["substitutions"]:
            if catalog is None:
                catalog = products(db)
            info.update(substitution_text=cfg["substitution_text"],
                        affected=[p["slug"] for p in catalog if applies(cfg, p)])
        configs[str(location)] = info
    return {"schedules": configs} if configs else {}


def catalog_rules(data):
    """Explicit category IDs supersede legacy category names."""
    categories = {c["id"]: c["name"] for c in data.get("collections", []) if c.get("id")}
    for product in data["products"]:
        if "category_ids" in product:
            yield {**product, "collection": "", "additional_collections": "\n".join(
                categories.get(key, "") for key in product["category_ids"])}
        else:
            yield product


def products(db):
    row = db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
    return list(catalog_rules(json.loads(row[0]))) if row and row[0] else []


def required(db, location, body, now):
    cfg = configuration(db, location)
    day = iso(body["delivery_date"])
    today = now.date()
    check(today <= day <= today + timedelta(days=365), "Choose a new date for this order.")
    if not cfg:
        return {}
    required_text = {}
    if cfg["enabled"]:
        service = "pickup" if body["order_type"] == "Website / Pickup" else "delivery"
        plan = availability(cfg, now)
        slot = plan["calendar"].get(day.isoformat())
        check(slot and slot[0] in ("both", service), f"Choose an available {service} date.")
        if day == today:
            check(now.timestamp() < plan[service+"_until"], f"Today's {service} cutoff has passed. Choose a new date.")
            if service == "delivery" and plan["same_text"]:
                fallback = plan["fallback"]
                check(fallback, "Contact the shop for delivery availability.")
                required_text["same_day"] = plan["same_text"] + " Next available delivery day: " + fallback + "."
        if service == "pickup":
            pickup = at(day, body["pickup_time"], now.tzinfo)
            check(slot[1] <= body["pickup_time"] < slot[2] and
                  pickup.timestamp() >= now.timestamp()+60*cfg["lead"],
                  "Choose a pickup time during business hours with enough preparation time.")
    if cfg["substitutions"]:
        slugs = {item["product_slug"] for item in body["items"]}
        if any(p["slug"] in slugs and applies(cfg, p) for p in products(db)):
            required_text["substitution"] = cfg["substitution_text"]
    return required_text


class AvailabilityChanged(ValueError):
    """No payment quote has been created for the changed fulfillment request."""


def record(db, location, body, raw):
    now = clock(db, location)
    try:
        expected = required(db, location, body, now)
    except ValueError as exc:
        raise AvailabilityChanged(str(exc)) from None
    accepted = raw.get("acknowledgments", {})
    if not (isinstance(accepted, dict) and accepted == {k: {"checked": True, "text": v} for k,v in expected.items()}
            and all(a["checked"] is True for a in accepted.values())):
        raise AvailabilityChanged("Review the current policies and check each required acknowledgment before checkout.")
    if expected:
        body["acknowledgments"] = {"accepted_at": now.isoformat(timespec="seconds"), "policies": expected}


def recheck(db, location, body):
    expected = required(db, location, body, clock(db, location))
    check(body.get("acknowledgments", {}).get("policies", {}) == expected,
          "The shop's policies changed. Review the order and check the current acknowledgments.")


def revision(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def affected_tickets(pos, db, stores, targets, cfg):
    """Warn about existing tickets without editing or invalidating any booked orders."""
    found = []
    for target in targets:
        location = int(target)
        now = clock(db, location)
        old = configuration(db, location)
        if not cfg["enabled"] or old == cfg:
            continue
        before = availability(old, now)["calendar"] if old and old["enabled"] else None
        after = availability(cfg, now)["calendar"]
        for row in db.execute("""SELECT increment_id,delivery_date,order_type,status,detail_status,
                pickup_time,channel_suffix FROM orders
                WHERE coalesce(fulfillment_location_id,selling_location_id,1)=? AND NOT is_draft
                AND delivery_date>=? AND delivery_date<? ORDER BY delivery_date,entity_id""",
                (location, now.date().isoformat(), (now.date()+366*DAY).isoformat())):
            if pos.financials.is_cancelled(row["status"], row["detail_status"]):
                continue
            day = pos.financials.date_text(row["delivery_date"])
            if not day:
                continue
            service = "pickup" if pos.order_intake.is_pickup(dict(row)) else "delivery"
            pickup = str(row["pickup_time"] or "")[:5] if service == "pickup" else ""
            def fits(calendar):
                slot = calendar.get(day)
                return slot and slot[0] in ("both", service) and (not pickup or slot[1] <= pickup < slot[2])
            if (before is None or fits(before)) and not fits(after):
                found.append(f'{stores[location]["name"]} · {day} · {service} #{row["increment_id"]}')
    return found


def manage(pos, change=None):
    with closing(pos.get_rw() if change is not None else pos.get_db()) as db, db:
        db.execute("BEGIN IMMEDIATE" if change is not None else "BEGIN")
        rows = [dict(row) for row in db.execute("SELECT id,name FROM locations WHERE active=1 ORDER BY id")]
        stores = {row["id"]: row for row in rows}
        if change is not None:
            check(isinstance(change, dict), "Review the schedule.")
            targets = change.get("targets")
            check(isinstance(targets, dict) and targets and set(targets) <= set(map(str, stores)), "Choose active locations.")
            cfg = clean(change.get("schedule"))
            affected = affected_tickets(pos, db, stores, targets, cfg)
            if affected and change.get("reviewed") != revision(affected):
                return dict(conflicts=affected, review=revision(affected))
            for target, version in targets.items():
                location = int(target)
                settings = staff.location_settings(db, location)
                previous = settings.get(KEY)
                check(revision(previous) == version, "A schedule changed in another window. Reload before saving.")
                settings[KEY] = cfg
                db.execute("UPDATE locations SET settings=? WHERE id=?", (json.dumps(settings), location))
                pos.audit(db, "locations", location, KEY, json.dumps(previous), json.dumps(cfg))
        for store in rows:
            cfg = configuration(db, store["id"])
            now = clock(db, store["id"])
            store.update(schedule=cfg or defaults(), revision=revision(cfg), zone=str(now.tzinfo),
                         today=now.date().isoformat())
        return {"stores": rows, "products": [{"sku": p["sku"], "title": p["title"]} for p in products(db)
                                            if p.get("sku") and not p.get("checkout_addon")]}


def decorate(db, data, stores):
    """Only add public text to the in-memory rendering copy, never to a publication or feed."""
    for store in stores:
        cfg = configuration(db, store["id"])
        if not cfg:
            continue
        prefix = store["name"] + " · " if len(stores) > 1 else ""
        if cfg["substitutions"]:
            for item, rule in zip(data["products"], catalog_rules(data)):
                if applies(cfg, rule):
                    item.setdefault("_policies", []).append(prefix + cfg["substitution_text"])
        if not cfg["enabled"]:
            continue
        today = clock(db, store["id"]).date()
        weekly = [f"{day}: {hours(rule)}" for day, rule in zip(DAYS, cfg["week"])]
        special, schema = [], []
        for first, last, rule in sorted(periods(cfg, today), key=lambda x:x[0]):
            dates = pretty(first) + (" through " + pretty(last) if last != first else "")
            text = f'{rule["name"]} · {dates} · {hours(rule)}'
            special.append(text)
            schema.append({"@type":"OpeningHoursSpecification", "validFrom":first.isoformat(),
                           "validThrough":last.isoformat(), "opens":rule["start"] if rule["mode"]!="closed" else "00:00",
                           "closes":rule["end"] if rule["mode"]!="closed" else "00:00"})
            if today >= first - DAY * rule["announce"]:
                closed = rule["mode"] == "closed"
                status = {"closed": "Closed", "both": "Special hours",
                          "pickup": "Pickup only", "delivery": "Delivery only"}[rule["mode"]]
                data.setdefault("_notices", []).append({
                    "store": store["name"] if len(stores) > 1 else "",
                    "name": rule["name"], "status": status,
                    "first": first.isoformat(), "last": last.isoformat(),
                    "hours": "" if closed else hours({**rule, "mode": "both"}),
                    "message": rule["notice"].strip() or ("Order online for another available date." if closed else ""),
                })
        data.setdefault("_hours", []).append((prefix + "Shop hours", weekly + special))
        for location in data["locations"]:
            if location.get("review_store"):
                if str(store["id"]) != str(location["review_store"]):
                    continue
            elif not (len(stores) == len(data["locations"]) == 1 or
                      location["name"].casefold() == store["name"].casefold()):
                continue
            location.update(hours="\n".join(weekly), special_hours="\n".join(special), _special=schema,
                            weekly_hours="\n".join(f'{day[:2]} {rule["start"]}-{rule["end"]}'
                                for day, rule in zip(DAYS, cfg["week"]) if rule["mode"] != "closed"))
