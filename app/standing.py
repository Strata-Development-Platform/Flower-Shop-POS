"""Shop-local recurring dates, reusable order details and shared reminders."""
import calendar
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

if __package__:
    from . import order_pricing, staff
else:
    import order_pricing, staff

FREQUENCIES = {"weekly", "biweekly", "monthly", "weekday", "last", "quarterly", "yearly"}
CONTACT = ("recipient_name", "shipping_address", "recipient_phone", "delivery_instructions",
           "card_message", "occasion", "pickup_time", "sender_phone", "billing_address", "original")
DAY = timedelta(days=1)


def today(db, location):
    return datetime.now(ZoneInfo(staff.location_time_zone(db, location))).date()


def day(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\d', value):
        raise ValueError("Enter a valid schedule date.")
    return date.fromisoformat(value)


def text(value):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 5000:
        raise ValueError("Use text up to 5,000 characters per field.")
    return value.strip()


def advance(d, freq, anchor, step=1, weekdays=()):
    if freq in ("weekly", "biweekly"):
        for wd in sorted(weekdays):
            if wd > d.weekday():
                return d + timedelta(days=wd - d.weekday())
        first = min(weekdays) if weekdays else d.weekday()
        return d + timedelta(days=7 * step * (2 if freq == "biweekly" else 1) + first - d.weekday())
    if freq not in FREQUENCIES:
        raise ValueError("Choose a supported repeat schedule.")
    months = step * {"quarterly": 3, "yearly": 12}.get(freq, 1)
    year, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    month = m + 1
    last = calendar.monthrange(year, month)[1]
    if freq == "last":
        end = date(year, month, last)
        return end - timedelta(days=(end.weekday() - d.weekday()) % 7)
    if freq == "weekday":
        first = date(year, month, 1)
        return first + timedelta(days=(d.weekday() - first.weekday()) % 7 + 7 * ((d.day - 1) // 7))
    return date(year, month, min(anchor, last))


def unpack(raw):
    r = dict(raw)
    r["activity"] = json.loads(r.pop("schedule_activity", None) or "{}")
    r["revision"] = hashlib.sha256(json.dumps(r, sort_keys=True).encode()).hexdigest()
    config = json.loads(r.pop("schedule_config", None) or "{}")
    # Recognize an explicit legacy ordinal only when the saved date agrees.
    if not config and r["frequency"] == "monthly":
        match = re.search(r'\b(first|second|third|fourth|last) (Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) of each month\b',
                          r["description"] or "", re.I)
        if match and r["next_date"]:
            try:
                d = day(r["next_date"])
            except ValueError:
                return r
            ordinal = match[1].lower()
            agrees = (d.day + 7 > calendar.monthrange(d.year, d.month)[1] if ordinal == "last"
                      else (d.day - 1) // 7 == ["first", "second", "third", "fourth"].index(ordinal))
            if agrees and calendar.day_name[d.weekday()].lower() == match[2].lower():
                r["frequency"] = "last" if ordinal == "last" else "weekday"
                r["inferred"] = True
    r.update(config)
    return r


def clean(body, old=None):
    old = old or {}
    r = {**old, **body}
    name, desc = text(r.get("customer_name")), text(r.get("description"))
    if not name:
        raise ValueError("Enter the sender name.")
    freq = r.get("frequency", "monthly")
    status = r.get("status", "active")
    if not isinstance(freq, str) or freq not in FREQUENCIES or status not in ("active", "paused", "ended"):
        raise ValueError("Choose a valid frequency and status.")
    d = day(r.get("next_date"))
    end = day(r["end_date"]) if r.get("end_date") else None
    if freq == "weekday" and d.day > 28:
        raise ValueError("For a fifth weekday, choose the last weekday of the month instead.")
    if freq == "last" and d.day + 7 <= calendar.monthrange(d.year, d.month)[1]:
        raise ValueError("Choose the last occurrence of that weekday in the month.")
    step = r.get("interval", 1)
    if type(step) is not int or not 1 <= step <= 99:
        raise ValueError("Repeat every 1 to 99 intervals.")
    weekdays = r.get("weekdays", []) if freq in ("weekly", "biweekly") else []
    if not isinstance(weekdays, list) or any(type(w) is not int or not 0 <= w <= 6 for w in weekdays):
        raise ValueError("Choose valid weekdays.")
    if weekdays and d.weekday() not in weekdays:
        raise ValueError("Include the first scheduled date’s weekday.")
    if status == "active" and end and end < d:
        raise ValueError("Choose an end date on or after the next occurrence, or mark the schedule ended.")
    if status == "active" and str(d) in old.get("activity", {}) and old["activity"][str(d)].get("result"):
        raise ValueError("That occurrence was already processed or skipped. Choose another date.")
    config = {k: text(r.get(k)) for k in CONTACT}
    mode = r.get("fulfillment", "delivery")
    if mode == "pickup" and status == "active" and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", config["pickup_time"]):
        raise ValueError("Enter a pickup time.")
    if mode not in ("pickup", "delivery"):
        raise ValueError("Choose pickup or delivery.")
    config.update(interval=step, weekdays=sorted(set(weekdays)), end_date=str(end) if end else None,
                  fulfillment=mode, delivery_charge=str(order_pricing.amount(r.get("delivery_charge"), "Delivery charge")))
    items = body.get("items", old.get("items"))
    if items is None or "description" in body and "items" not in body:
        items = [dict(name=desc, price=r.get("price"), qty=1)]
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise ValueError("Include 1 to 100 products.")
    lines = []
    total = 0
    for item in items:
        if not isinstance(item, dict) or not text(item.get("name")):
            raise ValueError("Enter each product description.")
        qty = order_pricing.amount(item.get("qty", 1), "Quantity")
        price = order_pricing.amount(item.get("price"), "Price")
        if not qty:
            raise ValueError("Enter a positive quantity.")
        total += order_pricing.cents(qty * price)
        lines.append(dict(name=text(item["name"]), price=str(price), qty=str(qty)))
    if old.get("restart_source"):
        config["restart_source"] = old["restart_source"]
    config["items"] = lines
    desc = " / ".join(i["name"] for i in lines)
    anchor = old.get("anchor_day") if str(d) == old.get("next_date") and freq == old.get("frequency") else None
    return dict(customer_id=r.get("customer_id"), customer_name=name, description=desc, frequency=freq,
                next_date=str(d), anchor_day=anchor or d.day, price=str(total), status=status,
                notes=text(r.get("notes")), schedule_config=json.dumps(config))


def next_day(r, d):
    return advance(d, r["frequency"], r.get("anchor_day") or d.day, r.get("interval", 1), r.get("weekdays", []))


def state(r, now):
    end = r.get("end_date")
    if end and (end < str(now) or r["next_date"] > end):
        return "ended"
    return r["status"]


def calendar_rows(r, now, horizon):
    """Include prepared tickets so processing early cannot swallow a day-of reminder."""
    entries = {}
    if r["status"] == "active":
        for key, event in r["activity"].items():
            if event.get("result") == "draft" and str(now) <= key <= str(horizon):
                entries[key] = event["order"]
    if state(r, now) == "active" and r.get("next_date"):
        d = day(r["next_date"])
        end = min(horizon, day(r["end_date"])) if r.get("end_date") else horizon
        while d <= end:
            key = str(d)
            if not r["activity"].get(key, {}).get("result") and (d >= now or key == r["next_date"]):
                entries[key] = None
            d = next_day(r, d)
    result = []
    for key, order in sorted(entries.items()):
        phase = "today" if key == str(now) else "tomorrow" if key == str(now + DAY) else None
        result.append(dict(id=r["id"], date=key, order=order, phase=phase,
                           acknowledged=r["activity"].get(key, {}).get(phase),
                           customer_name=r["customer_name"], recipient_name=r.get("recipient_name"),
                           description=r["description"], price=r["price"], location_id=r.get("location_id") or 1,
                           actionable=not order and key == r["next_date"]))
    return result


def draft(r):
    pickup = r.get("fulfillment") == "pickup"
    data = {k: r.get(k) for k in CONTACT if k != "original"}
    data.update(customer_id=r["customer_id"], customer_name=r["customer_name"],
                order_type="In-Store Pickup" if pickup else "Subscription / Standing Order",
                delivery_date=r["next_date"], items=r.get("items") or [
                    dict(name=r["description"], qty=1, price=r["price"])])
    if pickup or "delivery_charge" in r:
        data["delivery_charge"] = "0" if pickup else r["delivery_charge"]
    data["recipient_text"] = "\n".join(filter(None, (data["recipient_name"], data["shipping_address"], data["recipient_phone"])))
    return data


def references(db, location):
    # A tagged internal note is historical evidence only. Restart requires a separate, explicitly reviewed schedule.
    rows = db.execute("""SELECT o.entity_id,o.increment_id,o.customer_name,o.shipping_name,o.grand_total,n.text,
        coalesce(o.selling_location_id,1) AS location_id FROM notes n JOIN orders o ON o.entity_id=n.entity_id
        WHERE n.source='clone' AND n.kind='Note' AND n.text LIKE 'Standing order ended %'
        AND (? IS NULL OR coalesce(o.selling_location_id,1)=?) ORDER BY n.id DESC""", (location, location))
    result = {}
    for row in rows:
        match = re.fullmatch(r'Standing order ended (\d{4}-\d\d-\d\d)\. (.+)', row["text"], re.S)
        if match:
            result.setdefault(row["entity_id"], dict(row, end_date=match[1], description=match[2]))
    return list(result.values())
