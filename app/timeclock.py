"""Timeclock records, calendar boundaries and approved-hours exports."""

import calendar
import csv
import io
import json
import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class TimeError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


PUNCH_LOCATION_SCHEMA = """CREATE TABLE IF NOT EXISTS time_punch_locations (
    card INTEGER NOT NULL REFERENCES time_cards(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK (action IN ('in','out')),
    latitude REAL NOT NULL, longitude REAL NOT NULL, accuracy REAL NOT NULL,
    captured INTEGER NOT NULL, recorded INTEGER NOT NULL, address TEXT,
    source TEXT, attempts INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(card,action))"""


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS time_schedules (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, employer TEXT NOT NULL, zone TEXT NOT NULL,
        jurisdiction TEXT NOT NULL, currency TEXT NOT NULL, locale TEXT NOT NULL, frequency TEXT NOT NULL,
        anchor TEXT NOT NULL, semimonthly_day INTEGER NOT NULL, pay_lag INTEGER,
        week_start INTEGER NOT NULL, week_time TEXT NOT NULL, day_time TEXT NOT NULL,
        long_shift_hours INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS time_profiles (
        worker INTEGER PRIMARY KEY REFERENCES staff_accounts(id), enabled INTEGER NOT NULL,
        relationship TEXT NOT NULL, basis TEXT NOT NULL, schedule INTEGER NOT NULL REFERENCES time_schedules(id))""",
    """CREATE TABLE IF NOT EXISTS time_profile_terms (
        worker INTEGER NOT NULL REFERENCES time_profiles(worker), effective INTEGER NOT NULL,
        relationship TEXT NOT NULL, basis TEXT NOT NULL, schedule INTEGER NOT NULL REFERENCES time_schedules(id),
        PRIMARY KEY(worker,effective))""",
    """CREATE TABLE IF NOT EXISTS time_rates (
        id INTEGER PRIMARY KEY, worker INTEGER NOT NULL REFERENCES time_profiles(worker),
        location INTEGER REFERENCES locations(id), job TEXT NOT NULL, unit TEXT NOT NULL,
        amount TEXT NOT NULL, currency TEXT NOT NULL, starts TEXT NOT NULL, ends TEXT)""",
    """CREATE TABLE IF NOT EXISTS time_jobs (
        id INTEGER PRIMARY KEY, worker INTEGER NOT NULL REFERENCES time_profiles(worker),
        name TEXT NOT NULL COLLATE NOCASE, active INTEGER NOT NULL, UNIQUE(worker,name))""",
    """CREATE TABLE IF NOT EXISTS time_cards (
        id INTEGER PRIMARY KEY, worker INTEGER NOT NULL REFERENCES time_profiles(worker),
        location INTEGER NOT NULL REFERENCES locations(id), schedule INTEGER NOT NULL REFERENCES time_schedules(id),
        relationship TEXT NOT NULL, basis TEXT NOT NULL, zone TEXT NOT NULL, jurisdiction TEXT NOT NULL,
        job TEXT NOT NULL, invoice TEXT NOT NULL DEFAULT '', started INTEGER NOT NULL, ended INTEGER,
        revision INTEGER NOT NULL DEFAULT 1, approved INTEGER, approved_at INTEGER,
        long_reviewed INTEGER, CHECK(ended IS NULL OR ended>started))""",
    "CREATE UNIQUE INDEX IF NOT EXISTS time_one_open_card ON time_cards(worker) WHERE ended IS NULL",
    "CREATE INDEX IF NOT EXISTS time_cards_scope ON time_cards(schedule,location,started)",
    "CREATE INDEX IF NOT EXISTS time_cards_worker_start ON time_cards(worker,started)",
    """CREATE TABLE IF NOT EXISTS time_breaks (
        id INTEGER PRIMARY KEY, card INTEGER NOT NULL REFERENCES time_cards(id), kind TEXT NOT NULL,
        started INTEGER NOT NULL, ended INTEGER, CHECK(ended IS NULL OR ended>=started))""",
    "CREATE UNIQUE INDEX IF NOT EXISTS time_one_open_break ON time_breaks(card) WHERE ended IS NULL",
    """CREATE TABLE IF NOT EXISTS time_corrections (
        id INTEGER PRIMARY KEY, card INTEGER REFERENCES time_cards(id), worker INTEGER NOT NULL REFERENCES time_profiles(worker),
        location INTEGER NOT NULL REFERENCES locations(id), schedule INTEGER NOT NULL REFERENCES time_schedules(id),
        relationship TEXT NOT NULL, revision INTEGER, started INTEGER NOT NULL, ended INTEGER NOT NULL,
        job TEXT NOT NULL, invoice TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
        submitted INTEGER NOT NULL, reviewed_by INTEGER, reviewed_at INTEGER, review_note TEXT, breaks TEXT)""",
    """CREATE TABLE IF NOT EXISTS time_periods (
        id INTEGER PRIMARY KEY, schedule INTEGER NOT NULL REFERENCES time_schedules(id), start_day TEXT NOT NULL,
        end_day TEXT NOT NULL, pay_day TEXT, closed INTEGER, UNIQUE(schedule,start_day))""",
    """CREATE TABLE IF NOT EXISTS time_exports (
        id INTEGER PRIMARY KEY, period INTEGER NOT NULL REFERENCES time_periods(id), actor INTEGER NOT NULL,
        generated INTEGER NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS time_history (
        id INTEGER PRIMARY KEY, card INTEGER REFERENCES time_cards(id),
        actor INTEGER NOT NULL, action TEXT NOT NULL, happened INTEGER NOT NULL,
        before_data TEXT, after_data TEXT, reason TEXT NOT NULL)""",
    PUNCH_LOCATION_SCHEMA,
    """CREATE INDEX IF NOT EXISTS punch_location_retry ON time_punch_locations(retry_at) WHERE address IS NULL""",
    """CREATE TABLE IF NOT EXISTS time_app_credentials (
        worker INTEGER PRIMARY KEY REFERENCES staff_accounts(id) ON DELETE CASCADE,
        password_hash TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS time_challenges (
        digest TEXT PRIMARY KEY, host TEXT NOT NULL, worker INTEGER NOT NULL,
        location INTEGER NOT NULL, register INTEGER, credential TEXT NOT NULL,
        expires INTEGER NOT NULL, request_key TEXT, fingerprint TEXT, result TEXT)""",
    """CREATE TABLE IF NOT EXISTS time_attempts (
        scope TEXT PRIMARY KEY, expires INTEGER NOT NULL, attempts INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS time_break_policy (
        id INTEGER PRIMARY KEY CHECK(id=1), paid INTEGER NOT NULL CHECK(paid IN (0,1)),
        unpaid INTEGER NOT NULL CHECK(unpaid IN (0,1)))""",
)


def migrate(db):
    for sql in SCHEMA:
        db.execute(sql)
    if __package__:
        from . import payroll
    else:
        import payroll
    payroll.migrate(db)


def break_policy(db):
    result = row(db, "SELECT paid,unpaid FROM time_break_policy WHERE id=1")
    return {key: bool(value) for key, value in result.items()} if result else {"paid": True, "unpaid": True}


def row(db, query, parameters=()):
    item = db.execute(query, parameters).fetchone()
    return dict(item) if item is not None else None


def rows(db, query, parameters=()):
    return [dict(item) for item in db.execute(query, parameters)]


def integer(value, label, low=1, high=2**53 - 1):
    if type(value) is not int or not low <= value <= high:
        raise TimeError(f"Choose a valid {label}.")
    return value


def plain(value, label, maximum=120, *, optional=False):
    if not isinstance(value, str) or len(value.strip()) > maximum or (not optional and not value.strip()):
        raise TimeError(f"Enter a valid {label} (up to {maximum} characters).")
    return value.strip()


def day(value):
    try:
        result = date.fromisoformat(value)
        if not 1900 <= result.year <= 2199 or result.isoformat() != value:
            raise ValueError
        return result
    except (ValueError, TypeError):
        raise TimeError("Enter a calendar date in YYYY-MM-DD format.") from None


def zone(value):
    try:
        return ZoneInfo(value)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise TimeError("Enter an IANA time zone such as America/New_York.") from None


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError
        seconds = int(parsed.timestamp())
        if not 1900 <= parsed.year <= 2199:
            raise ValueError
        return seconds
    except (ValueError, TypeError, OverflowError):
        raise TimeError("Enter a date and time with its UTC offset.") from None


def correction_timestamp(value, timezone_name, occurrence=None):
    """Resolve a local clock reading, including repeats and gaps due to daylight saving."""
    try:
        parsed = datetime.fromisoformat(value)
        if not 1900 <= parsed.year <= 2199 or len(value) <= 10:
            raise ValueError
    except (ValueError, TypeError):
        raise TimeError("Enter a date and time for each shift and break.") from None
    if parsed.tzinfo is not None:
        return timestamp(value)
    parsed = parsed.replace(microsecond=0)
    tz = zone(timezone_name)
    candidates = set()
    for fold in (0, 1):
        seconds = int(parsed.replace(tzinfo=tz, fold=fold).timestamp())
        if datetime.fromtimestamp(seconds, tz).replace(tzinfo=None) == parsed:
            candidates.add(seconds)
    if not candidates:
        raise TimeError(f"{value} does not exist in {timezone_name}. Choose another time.")
    if len(candidates) == 1:
        return candidates.pop()
    if occurrence not in ("first", "second"):
        raise TimeError(f"{value} occurs twice in {timezone_name}. Choose the first or second occurrence.")
    return min(candidates) if occurrence == "first" else max(candidates)


def local_time(value, timezone_name):
    return datetime.fromtimestamp(value, zone(timezone_name))


def midnight(value, timezone_name):
    return int(datetime.combine(value, time(), zone(timezone_name)).timestamp())


def history(db, actor, action, happened, *, card=None, before=None, after=None, reason=""):
    db.execute("""INSERT INTO time_history(card,actor,action,happened,before_data,after_data,reason)
                  VALUES(?,?,?,?,?,?,?)""",
               (card, actor, action, happened, json.dumps(before), json.dumps(after), reason))


def get_schedule(db, schedule):
    result = row(db, "SELECT * FROM time_schedules WHERE id=?", (schedule,))
    if result is None:
        raise TimeError("Pay schedule not found.", 404)
    return result


def schedule_values(data):
    frequency = data.get("frequency")
    if frequency not in ("weekly", "biweekly", "semimonthly", "monthly", "custom"):
        raise TimeError("Choose a pay frequency.")
    currency = data.get("currency", "")
    if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
        raise TimeError("Use a three-letter currency code such as USD.")
    locale = data.get("locale", "en-US")
    if not isinstance(locale, str) or not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,4}", locale):
        raise TimeError("Enter a display locale such as en-US or fr-CA.")
    week_time, day_time = data.get("week_time", "00:00"), data.get("day_time", "00:00")
    for value in (week_time, day_time):
        if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise TimeError("Enter valid workday and workweek start times.")
    lag = data.get("pay_lag")
    return {
        "name": plain(data.get("name"), "schedule name"), "employer": plain(data.get("employer"), "employer"),
        "zone": zone(data.get("zone")).key, "jurisdiction": plain(data.get("jurisdiction"), "work jurisdiction"),
        "currency": currency, "locale": locale, "frequency": frequency, "anchor": day(data.get("anchor")).isoformat(),
        "semimonthly_day": integer(data.get("semimonthly_day", 15), "first cutoff day", 1, 27),
        "pay_lag": integer(lag, "days after period end", 0, 90) if lag is not None else None,
        "week_start": integer(data.get("week_start", 0), "workweek start day", 0, 6), "week_time": week_time,
        "day_time": day_time, "long_shift_hours": integer(data.get("long_shift_hours", 16), "long-shift threshold", 1, 168),
    }


def month_date(value, offset, day_of_month):
    year, month = divmod(value.year * 12 + value.month - 1 + offset, 12)
    return date(year, month + 1, min(day_of_month, calendar.monthrange(year, month + 1)[1]))


def period_bounds(schedule, target):
    """Return dates with an inclusive start and exclusive end."""
    anchor = day(schedule["anchor"])
    frequency = schedule["frequency"]
    if frequency == "custom":
        return None
    if frequency in ("weekly", "biweekly"):
        step = timedelta(days=7 if frequency == "weekly" else 14)
        start = anchor + ((target - anchor) // step) * step
        return start, start + step
    if frequency == "semimonthly":
        first = target.replace(day=1)
        cutoff = target.replace(day=schedule["semimonthly_day"] + 1)
        return (first, cutoff) if target < cutoff else (cutoff, month_date(first, 1, 1))
    start = month_date(target, 0, anchor.day)
    if start > target:
        start = month_date(target, -1, anchor.day)
    return start, month_date(start, 1, anchor.day)


def previews(schedule, start, today):
    target = day(start) if start else local_time(today, schedule["zone"]).date()
    result = []
    for _ in range(3):
        bounds = period_bounds(schedule, target)
        if bounds is None:
            break
        first, end = bounds
        last = end - timedelta(days=1)
        lag = schedule["pay_lag"]
        result.append({"start_day": first.isoformat(), "end_day": last.isoformat(),
                       "pay_day": (last + timedelta(days=lag)).isoformat() if lag is not None else None})
        target = end
    return result


def period_times(period, schedule):
    return midnight(day(period["start_day"]), schedule["zone"]), midnight(day(period["end_day"]) + timedelta(days=1), schedule["zone"])


# An approved payroll snapshot must stay stable even while payments are pending.
# Existing closed periods (including legacy hours exports) stay locked.
PERIOD_LOCKED = """(p.closed IS NOT NULL OR EXISTS (
    SELECT 1 FROM payroll_runs r WHERE r.period=p.id AND r.adjustment_of IS NULL
    AND r.status IN ('approved','submitted','paid','rejected','voided')))"""


def closed_overlap(db, schedule, start, end):
    for period in rows(db, f"SELECT p.* FROM time_periods p WHERE p.schedule=? AND {PERIOD_LOCKED}", (schedule["id"],)):
        a, b = period_times(period, schedule)
        if start < b and end > a:
            return True
    return False


def require_open(db, schedule, start, end):
    if closed_overlap(db, schedule, start, end):
        raise TimeError("These hours are locked. Return unsubmitted payroll for correction or record an adjustment.", 409)


def overlaps(db, worker, start, end, except_card=None):
    return db.execute("""SELECT 1 FROM time_cards WHERE worker=? AND id IS NOT ?
                         AND started<? AND (ended IS NULL OR ended>?) LIMIT 1""",
                      (worker, except_card, 2**53 - 1 if end is None else end, start)).fetchone() is not None


def week_boundary(schedule, start):
    return int(datetime.combine(start, time.fromisoformat(schedule["week_time"]), zone(schedule["zone"])).timestamp())


def workweek(schedule, instant):
    current = local_time(instant, schedule["zone"])
    start = current.date() - timedelta(days=(current.weekday() - schedule["week_start"]) % 7)
    if instant < week_boundary(schedule, start):
        start -= timedelta(days=7)
    return start


def exact_amount(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,10}(?:\.\d{1,4})?", value):
        raise TimeError("Enter a non-negative amount with up to four decimal places.")
    return str(Decimal(value))


def safe_csv(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    if isinstance(value, str) and value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def card_breaks(db, card):
    return rows(db, "SELECT * FROM time_breaks WHERE card=? ORDER BY started,id", (card,))


def card_snapshot(db, card):
    return {**card, "breaks": card_breaks(db, card["id"])}


def seconds_in_breaks(breaks, start, end, kind):
    return sum(max(0, min(end, item["ended"] if item["ended"] is not None else end) - max(start, item["started"]))
               for item in breaks if item["kind"] == kind)


def card_issues(db, card, now):
    issues = []
    if card["ended"] is None:
        issues.append("Open shift")
    threshold = get_schedule(db, card["schedule"])["long_shift_hours"]
    if (card["ended"] or now) - card["started"] > threshold * 3600 and card["long_reviewed"] != card["revision"]:
        issues.append("Long shift")
    if db.execute("SELECT 1 FROM time_corrections WHERE card=? AND status='pending'", (card["id"],)).fetchone():
        issues.append("Correction pending")
    return issues


def allow_rate_unit(basis, unit):
    return unit in {"hourly": ("hour",), "salary": ("annual", "period"), "flat": ("job",)}.get(basis, ())


def rate_at(rates, card, day_text, currency):
    eligible = [r for r in rates if (r["location"] is None or r["location"] == card["location"])
                and r["job"].casefold() in ("", card["job"].casefold()) and r["starts"] <= day_text
                and (r["ends"] is None or r["ends"] >= day_text) and r["currency"] == currency
                and allow_rate_unit(card["basis"], r["unit"])]
    return max(eligible, key=lambda r: (bool(r["job"]), r["location"] is not None), default=None)


def segments(card, breaks, schedule, start, end):
    """Split exact elapsed time at local day boundaries so rates can change overnight."""
    cursor = max(start, card["started"])
    end = min(end, card["ended"])
    while cursor < end:
        current_day = local_time(cursor, card["zone"]).date()
        next_day = midnight(current_day + timedelta(days=1), card["zone"])
        day_start = time.fromisoformat(schedule["day_time"])
        boundary = int(datetime.combine(current_day, day_start, zone(card["zone"])).timestamp())
        work_day = current_day if cursor >= boundary else current_day - timedelta(days=1)
        if boundary <= cursor:
            boundary = int(datetime.combine(current_day + timedelta(days=1), day_start, zone(card["zone"])).timestamp())
        week = workweek(schedule, cursor)
        next_week = week_boundary(schedule, week + timedelta(days=7))
        stop = min(point for point in (end, next_day, next_week, boundary) if point > cursor)
        paid_break = seconds_in_breaks(breaks, cursor, stop, "paid")
        unpaid = seconds_in_breaks(breaks, cursor, stop, "unpaid")
        yield current_day.isoformat(), work_day.isoformat(), week.isoformat(), cursor, stop, paid_break, unpaid
        cursor = stop


def export_csv(db, cards, schedule, start, end, *, contractor):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("Worker ID", "Worker", "Employer", "Location", "Jurisdiction", "Time zone", "Local date",
                     "Workday", "Workweek start", "Start", "End", "Worked seconds", "Paid break seconds", "Unpaid break seconds",
                     "Paid seconds", "Pay basis", "Rate ID", "Rate unit", "Rate amount", "Currency",
                     "Straight-time estimate", "Job", "Invoice reference", "Timecard ID", "Revision"))
    for card in cards:
        if (card["relationship"] == "contractor") != contractor:
            continue
        rates = rows(db, "SELECT * FROM time_rates WHERE worker=?", (card["worker"],))
        for local_day, work_day, week, a, b, paid_break, unpaid in segments(card, card_breaks(db, card["id"]), schedule, start, end):
            paid = b - a - unpaid
            rate = rate_at(rates, card, local_day, schedule["currency"])
            estimate = ""
            if rate and rate["unit"] == "hour":
                estimate = str((Decimal(rate["amount"]) * paid / 3600).quantize(Decimal(".0001"), ROUND_HALF_UP))
            values = (card["worker"], card["name"], schedule["employer"], card["location_name"], card["jurisdiction"],
                      card["zone"], local_day, work_day, week, local_time(a, card["zone"]).isoformat(), local_time(b, card["zone"]).isoformat(),
                      paid - paid_break, paid_break, unpaid, paid, card["basis"], rate["id"] if rate else "",
                      rate["unit"] if rate else "", rate["amount"] if rate else "", schedule["currency"], estimate,
                      card["job"], card["invoice"], card["id"], card["revision"])
            writer.writerow(map(safe_csv, values))
    return output.getvalue()
