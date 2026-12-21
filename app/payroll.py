"""Payroll review, immutable export revisions, and provider reconciliation."""
from collections import defaultdict
from contextlib import closing
import csv
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import io
import json

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import staff, timeclock as tc, timeclock_api as clock, timeclock_sheet as sheet
    from .request_payloads import json_object
else:
    import staff
    import timeclock as tc
    import timeclock_api as clock
    import timeclock_sheet as sheet
    from request_payloads import json_object

SCHEMA = {
    "payroll_settings": """CREATE TABLE IF NOT EXISTS payroll_settings (
        schedule INTEGER PRIMARY KEY REFERENCES time_schedules(id),
        employer_key TEXT NOT NULL, overtime TEXT NOT NULL, independent INTEGER NOT NULL)""",
    "payroll_workers": """CREATE TABLE IF NOT EXISTS payroll_workers (
        worker INTEGER PRIMARY KEY REFERENCES staff_accounts(id),
        external_id TEXT UNIQUE NOT NULL, overtime_eligible INTEGER NOT NULL)""",
    "payroll_runs": """CREATE TABLE IF NOT EXISTS payroll_runs (
        id INTEGER PRIMARY KEY, period INTEGER NOT NULL REFERENCES time_periods(id),
        adjustment_of INTEGER REFERENCES payroll_runs(id), revision INTEGER NOT NULL,
        status TEXT NOT NULL, prepared_by INTEGER NOT NULL REFERENCES staff_accounts(id),
        snapshot TEXT NOT NULL, digest TEXT NOT NULL, hours_only INTEGER NOT NULL DEFAULT 0,
        provider_ref TEXT COLLATE NOCASE UNIQUE, paid_on TEXT, actual_cents INTEGER,
        UNIQUE(period,revision))""",
    "payroll_lines": """CREATE TABLE IF NOT EXISTS payroll_lines (
        id INTEGER PRIMARY KEY, period INTEGER NOT NULL REFERENCES time_periods(id),
        run INTEGER REFERENCES payroll_runs(id), worker INTEGER NOT NULL REFERENCES staff_accounts(id),
        code TEXT NOT NULL, seconds INTEGER NOT NULL, cents INTEGER NOT NULL,
        reason TEXT NOT NULL, actor INTEGER NOT NULL REFERENCES staff_accounts(id))""",
    "payroll_events": """CREATE TABLE IF NOT EXISTS payroll_events (
        id INTEGER PRIMARY KEY, run INTEGER NOT NULL REFERENCES payroll_runs(id),
        actor INTEGER NOT NULL REFERENCES staff_accounts(id), happened INTEGER NOT NULL,
        action TEXT NOT NULL, details TEXT NOT NULL)""",
    "payroll_exports": """CREATE TABLE IF NOT EXISTS payroll_exports (
        run INTEGER NOT NULL REFERENCES payroll_runs(id), kind TEXT NOT NULL, version INTEGER NOT NULL,
        payload TEXT NOT NULL, checksum TEXT NOT NULL, PRIMARY KEY(run,kind))""",
}
PRIVATE = {"Cache-Control": "private, no-store"}
ACTIONS = {"prepare": "payroll_prepare", "line": "payroll_prepare", "remove_line": "payroll_prepare",
           "adjustment": "payroll_prepare", "approve": "payroll_approve", "return": "payroll_approve",
           "submit": "payroll_reconcile", "paid": "payroll_reconcile", "reject": "payroll_reconcile",
           "void": "payroll_reconcile", "mark_paid": "payroll_reconcile", "close": "payroll_reconcile"}


def migrate(db):
    for sql in SCHEMA.values():
        db.execute(sql)
    db.execute("CREATE INDEX IF NOT EXISTS payroll_lines_period ON payroll_lines(period,run)")
    db.execute("CREATE INDEX IF NOT EXISTS payroll_events_run ON payroll_events(run,id)")


def fail(message, status=409):
    raise tc.TimeError(message, status)


def setting(db, schedule):
    return tc.row(db, "SELECT * FROM payroll_settings WHERE schedule=?", (schedule["id"],)) or {
        "schedule": schedule["id"], "employer_key": "", "overtime": "provider", "independent": 0,
    }


def employer_schedules(db, schedule):
    config = setting(db, schedule)
    if not config["employer_key"]:
        return [schedule]
    return tc.rows(db, """SELECT s.* FROM time_schedules s JOIN payroll_settings p ON p.schedule=s.id
                          WHERE p.employer_key=? ORDER BY s.id""", (config["employer_key"],))


def scope(db, schedule):
    members = employer_schedules(db, schedule)
    ids = [member["id"] for member in members]
    slots = ",".join("?" for _ in ids)
    return {row[0] for row in db.execute(f"""
        SELECT location FROM time_cards WHERE schedule IN ({slots})
        UNION SELECT location FROM time_corrections WHERE schedule IN ({slots})
        UNION SELECT l.location_id FROM staff_locations l
          WHERE l.grant_name IN ('time_self','timeclock_only') AND l.staff_id IN (
            SELECT worker FROM time_profiles WHERE schedule IN ({slots})
            UNION SELECT worker FROM time_profile_terms WHERE schedule IN ({slots}))
        """, ids * 4)}


def allowed(user, locations, permission):
    return user.admin or bool(locations) and all(user.allows(permission, location) for location in locations)


def partial_allowed(user, locations, permission):
    return allowed(user, locations, permission) or any(user.allows(permission, location) for location in locations)


def request_id(value, label):
    try:
        return tc.integer(int(value) if isinstance(value, str) and value.isascii() and value.isdecimal() else value, label)
    except ValueError:
        fail(f"Choose a valid {label}.", 400)


def period_at(db, schedule, day):
    saved = tc.row(db, """SELECT * FROM time_periods WHERE schedule=? AND start_day<=? AND end_day>=?""",
                   (schedule["id"], day.isoformat(), day.isoformat()))
    if saved:
        return saved
    previews = tc.previews(schedule, day.isoformat(), 0)
    return {**previews[0], "id": None, "schedule": schedule["id"], "closed": None} if previews else None


def nearby(db, schedule, period, today):
    if schedule["frequency"] == "custom":
        previous = tc.row(db, "SELECT start_day FROM time_periods WHERE schedule=? AND end_day<? ORDER BY end_day DESC LIMIT 1",
                          (schedule["id"], period["start_day"]))
        following = tc.row(db, """SELECT start_day FROM time_periods WHERE schedule=? AND start_day>? AND start_day<=?
                                 ORDER BY start_day LIMIT 1""", (schedule["id"], period["end_day"], today.isoformat()))
        return (previous or {}).get("start_day"), (following or {}).get("start_day")
    first, last = tc.day(period["start_day"]), tc.day(period["end_day"])
    following = last + timedelta(days=1)
    return (first - timedelta(days=1)).isoformat() if first.year > 1900 else None, (
        following.isoformat() if following <= today else None)


def period_choices(db, schedule, today):
    """Offer recent calculated periods and saved custom periods without creating rows."""
    saved = tc.rows(db, """SELECT id,start_day,end_day,pay_day,closed FROM time_periods
                            WHERE schedule=? AND start_day<=? ORDER BY start_day DESC LIMIT 120""",
                    (schedule["id"], today.isoformat()))
    dates = {p["start_day"]: p for p in saved}
    day = today
    for _ in range(14):
        if schedule["frequency"] == "custom" or day.year <= 1900:
            break
        period = period_at(db, schedule, day)
        dates.setdefault(period["start_day"], period)
        day = tc.day(period["start_day"]) - timedelta(days=1)
    return sorted(dates.values(), key=lambda p: p["start_day"], reverse=True)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def cents(value):
    return int((value * 100).quantize(Decimal("1"), ROUND_HALF_UP))


def compensation(db, schedule, period, now, lines, selected_location=None):
    """Allocate compensable time to an employer workweek before applying period/location filters."""
    start, end = tc.period_times(period, schedule)
    config = setting(db, schedule)
    cards = clock.cards_for_period(db, schedule["id"], start, end)
    if selected_location is not None:
        cards = [card for card in cards if card["location"] == selected_location]
    workers = {card["worker"]: card["name"] for card in cards}
    profile_rows = tc.rows(db, """SELECT p.worker,a.name FROM time_profiles p JOIN staff_accounts a ON a.id=p.worker
        WHERE a.active AND p.enabled ORDER BY a.name,p.worker""")
    if selected_location is None:
        workers.update({p["worker"]: p["name"] for p in profile_rows
                        if clock.profile(db, p["worker"], min(end - 1, now))["schedule"] == schedule["id"]
                        and (end > now or db.execute("""SELECT 1 FROM time_rates WHERE worker=? AND starts<=?
                               UNION ALL SELECT 1 FROM time_cards WHERE worker=? AND started<? LIMIT 1""",
                               (p["worker"], period["end_day"], p["worker"], end)).fetchone())})
    for line in lines:
        workers[line["worker"]] = line["name"]
    profiles = {row["worker"]: row for row in tc.rows(db, "SELECT * FROM payroll_workers")}
    by_worker = defaultdict(list)
    breaks = {}
    for card in cards:
        breaks[card["id"]] = tc.card_breaks(db, card["id"])
        by_worker[card["worker"]].append(card)
    group = employer_schedules(db, schedule)
    target_cards = {card["id"] for card in cards}
    all_weeks = {}
    for marker in {tc.workweek(schedule, start), tc.workweek(schedule, end - 1)}:
        all_weeks[marker] = tc.week_boundary(schedule, marker)
    week_start = min(all_weeks.values())
    week_end = tc.week_boundary(schedule, max(all_weeks) + timedelta(days=7))
    rules_match = all((member["zone"], member["week_start"], member["week_time"], member["currency"]) ==
                      (schedule["zone"], schedule["week_start"], schedule["week_time"], schedule["currency"])
                      for member in group)
    comparable = (config["overtime"] == "standard" and bool(config["employer_key"]) and rules_match
                  and schedule["jurisdiction"].upper().split("-")[0] == "US" and selected_location is None)
    overtime_cards = defaultdict(list)
    for member in group:
        for card in clock.cards_for_period(db, member["id"], week_start, week_end):
            if card["worker"] in workers:
                overtime_cards[card["worker"]].append(card)
    entries = []
    for worker, name in sorted(workers.items(), key=lambda entry: (entry[1].casefold(), entry[0])):
        terms = clock.profile(db, worker, min(end - 1, now))
        profile = profiles.get(worker)
        rates = tc.rows(db, "SELECT * FROM time_rates WHERE worker=? ORDER BY id", (worker,))
        recorded = by_worker[worker]
        relationships = {card["relationship"] for card in recorded}
        relationship = next(iter(relationships)) if len(relationships) == 1 else terms["relationship"]
        bases = {card["basis"] for card in recorded} or {terms["basis"]}
        notices = set()
        details = []
        paid = worked = approved = overtime = 0
        straight = premium = Decimal(0)
        if len(relationships) > 1 or len(bases) > 1:
            notices.add("Pay terms changed during this period")
        for card in recorded:
            view = clock.card_view(db, card, now, start, min(end, now), clip=True)
            paid += view["paid"]
            worked += view["worked"]
            if view["is_approved"] and card["ended"] is not None:
                approved += view["paid"]
            flags = set(view["issues"])
            if not view["is_approved"]:
                flags.add("Timecard needs approval")
            if tc.overlaps(db, worker, card["started"], card["ended"], card["id"]):
                flags.add("Overlapping shift")
            pieces = []
            for day, _, week, a, b, _, unpaid in tc.segments(
                    {**card, "ended": min(now, card["ended"] or now)}, breaks[card["id"]], schedule, start, end):
                rate = tc.rate_at(rates, card, day, schedule["currency"])
                duration = b - a - unpaid
                if duration and rate is None:
                    notices.add("Missing pay rate")
                if rate and rate["unit"] == "hour":
                    straight += Decimal(rate["amount"]) * duration / 3600
                pieces.append({"start": a, "end": b, "paid": duration, "week": week,
                               "rate": rate["amount"] if rate else None, "rate_id": rate["id"] if rate else None,
                               "unit": rate["unit"] if rate else None})
            details.append({"id": card["id"], "revision": card["revision"], "location": card["location_name"],
                            "started": card["started"], "ended": card["ended"], "paid": view["paid"],
                            "approved": card["approved"], "flags": sorted(flags), "segments": pieces})
        person_lines = [line for line in lines if line["worker"] == worker]
        hourly = bases == {"hourly"}
        salaried = bases == {"salary"}
        flat = bases == {"flat"}
        if salaried:
            salary = sheet.period_summary(db, terms, schedule, period, now, None)
            if salary["earnings"] is None or clock.profile(db, worker, start)["schedule"] != terms["schedule"]:
                notices.add("Salary amount needs review")
            else:
                straight = Decimal(salary["earnings"])
        if flat:
            if paid and not any(line["code"] == "Job fee" for line in person_lines):
                notices.add("Confirm completed job fees")
        elif relationship == "employee" and paid:
            if profile is None or profile["overtime_eligible"] == -1:
                notices.add("Confirm overtime eligibility")
            elif profile["overtime_eligible"]:
                if not comparable or not hourly or person_lines:
                    notices.add("Overtime requires provider review")
                else:
                    chunks = defaultdict(list)
                    for card in overtime_cards[worker]:
                        if card["relationship"] != "employee":
                            continue
                        ranges = sorted({week_start, week_end, *[point for point in (start, end) if week_start < point < week_end]})
                        # Clip again at the period boundaries so trailing workweek time is not exported twice.
                        for left, right in zip(ranges, ranges[1:]):
                            for day, _, week, a, b, _, unpaid in tc.segments(
                                    {**card, "ended": min(card["ended"] or now, now)},
                                    breaks.get(card["id"]) or tc.card_breaks(db, card["id"]),
                                    schedule, left, right):
                                amount = tc.rate_at(rates, card, day, schedule["currency"])
                                chunks[week].append((a, b, b - a - unpaid, amount, card))
                    for week, items in chunks.items():
                        if not any(start <= a < end and card["id"] in target_cards for a, _, _, _, card in items):
                            continue
                        begin = tc.week_boundary(schedule, tc.day(week))
                        finish = tc.week_boundary(schedule, tc.day(week) + timedelta(days=7))
                        values = {rate["amount"] for _, _, duration, rate, _ in items if duration and rate and rate["unit"] == "hour"}
                        ordered = sorted(items, key=lambda item: item[0])
                        if (finish > now or finish - begin != 168 * 3600 or len(values) != 1
                                or any(prior[1] > following[0] for prior, following in zip(ordered, ordered[1:]))
                                or any(duration and (rate is None or rate["unit"] != "hour") for _, _, duration, rate, _ in items)
                                or any(card["ended"] is None or card["jurisdiction"] != schedule["jurisdiction"]
                                       for _, _, _, _, card in items)):
                            notices.add("Workweek overtime requires provider review")
                            continue
                        elapsed = 0
                        for a, _, duration, rate, card in ordered:
                            extra = max(0, elapsed + duration - 144000) - max(0, elapsed - 144000)
                            elapsed += duration
                            if extra and start <= a < end and card["id"] in target_cards:
                                overtime += extra
                                premium += Decimal(rate["amount"]) * extra / 7200
        if any(card["ended"] is None for card in recorded):
            notices.add("Open shift estimate")
        if not recorded and hourly and not person_lines:
            flags = ["Confirm zero hours"]
        else:
            flags = []
        if selected_location is not None and not hourly:
            notices.add("Salary and job fees are shown in the full period")
            straight = Decimal(0)
        amount = cents(straight + premium) + sum(line["cents"] for line in person_lines)
        # No shift segments exist to display the rate for a zero-hour employee.
        default_rate = tc.rate_at(rates, {"basis": "hourly", "location": None, "job": ""},
                                  period["end_day"], schedule["currency"]) if hourly and not recorded else None
        entries.append({"worker": worker, "name": name, "external_id": (profile or {}).get("external_id") or f"POS-{worker}",
                        **({"hourly_rate": default_rate["amount"]} if default_rate else {}),
                        "relationship": relationship, "worked": worked, "paid": paid, "approved": approved,
                        "regular": None if notices or not hourly else paid - overtime,
                        "overtime": None if notices or not hourly else overtime,
                        "gross": None if notices else amount, "known_cents": amount, "warnings": sorted(notices),
                        "flags": flags, "cards": details, "lines": person_lines})
    return entries


def lines_for(db, period_id, run=None):
    return tc.rows(db, """SELECT l.*,a.name FROM payroll_lines l JOIN staff_accounts a ON a.id=l.worker
                          WHERE l.period=? AND l.run IS ? ORDER BY l.id""", (period_id, run))


def snapshot(db, schedule, period, now, run=None, location=None):
    lines = lines_for(db, period["id"], run["id"] if run and run["adjustment_of"] else None)
    if run and run["adjustment_of"]:
        grouped = defaultdict(list)
        for line in lines:
            grouped[line["worker"]].append(line)
        workers = []
        for worker, values in sorted(grouped.items()):
            person = tc.row(db, "SELECT external_id FROM payroll_workers WHERE worker=?", (worker,))
            original = tc.row(db, "SELECT snapshot FROM payroll_runs WHERE id=?", (run["adjustment_of"],))
            relationship = next((w["relationship"] for w in json.loads(original["snapshot"])["workers"] if w["worker"] == worker),
                                clock.profile(db, worker)["relationship"])
            workers.append({"worker": worker, "name": values[0]["name"], "relationship": relationship,
                            "external_id": (person or {}).get("external_id") or f"POS-{worker}", "worked": 0, "paid": 0,
                            "approved": 0, "regular": None, "overtime": None, "warnings": [], "flags": [], "cards": [],
                            "known_cents": sum(l["cents"] for l in values), "gross": sum(l["cents"] for l in values),
                            "lines": values})
    else:
        workers = compensation(db, schedule, period, now, lines if location is None else [], location)
    start, end = tc.period_times(period, schedule)
    pending = clock.pending_corrections(db, schedule["id"], start, end) if location is None else db.execute(
        """SELECT count(*) FROM time_corrections WHERE schedule=? AND location=? AND status='pending'
           AND started<? AND ended>?""", (schedule["id"], location, end, start)).fetchone()[0]
    entries = [w for w in workers if w["relationship"] == "employee"]
    contractors = [w for w in workers if w["relationship"] == "contractor"]
    return {"period": {key: period[key] for key in ("id", "start_day", "end_day", "pay_day")},
            "schedule": schedule, "policy": setting(db, schedule), "workers": workers,
            "pending_corrections": 0 if run and run["adjustment_of"] else pending,
            "totals": {**{k: sum(w[k] for w in entries) for k in ("worked", "paid", "approved")},
                       "gross": sum(w["gross"] for w in entries) if all(w["gross"] is not None for w in entries) else None,
                       "known_cents": sum(w["known_cents"] for w in entries),
                       "contractor": sum(w["gross"] for w in contractors) if all(w["gross"] is not None for w in contractors) else None}}


def event(db, run, user, now, action, **details):
    db.execute("INSERT INTO payroll_events(run,actor,happened,action,details) VALUES (?,?,?,?,?)",
               (run, user.id, now, action, json.dumps(details, sort_keys=True)))


def current_run(db, period_id, run_id=None, *, full=False):
    cols = "*" if full else "id,period,adjustment_of,revision,status,prepared_by,digest,hours_only,provider_ref,paid_on,actual_cents"
    return tc.row(db, f"""SELECT {cols} FROM payroll_runs WHERE period=? AND (? IS NULL OR id=?)
                          ORDER BY revision DESC LIMIT 1""", (period_id, run_id, run_id))


def schedule_for(db, query):
    return tc.get_schedule(db, request_id(query.get("schedule"), "pay schedule"))


def period_for_query(db, schedule, query, now):
    today = tc.local_time(now, schedule["zone"]).date()
    day = tc.day(query["date"]) if query.get("date") else today
    if day > today:
        fail("Choose today or a past date.", 400)
    return today, period_at(db, schedule, day)


def access(db, user, schedule, permission, location=None):
    locations = scope(db, schedule)
    if location is not None:
        if location not in locations or not user.allows(permission, location):
            fail("Payroll access is required for this location.", 403)
    elif not allowed(user, locations, permission):
        fail("Payroll access is required across this schedule's locations.", 403)
    return locations


def configuration(db, user, data, now):
    if not user.admin:
        fail("An owner or administrator must configure payroll.", 403)
    if data["action"] == "worker":
        worker = request_id(data.get("worker"), "staff member")
        clock.profile(db, worker)
        external = tc.plain(data.get("external_id"), "payroll employee ID", 80, optional=True) or f"POS-{worker}"
        prefix, _, suffix = external.upper().partition("-")
        if prefix == "POS" and suffix.isascii() and suffix.isdecimal() and external != f"POS-{worker}":
            fail("That default POS employee ID belongs to another account.", 400)
        eligible = data.get("overtime_eligible")
        if type(eligible) is not int or eligible not in (-1, 0, 1):
            fail("Choose overtime eligibility.", 400)
        if db.execute("SELECT 1 FROM payroll_workers WHERE external_id=? AND worker<>?", (external, worker)).fetchone():
            fail("This payroll employee ID already belongs to another worker.")
        db.execute("""INSERT INTO payroll_workers VALUES (?,?,?) ON CONFLICT(worker) DO UPDATE SET
                      external_id=excluded.external_id,overtime_eligible=excluded.overtime_eligible""",
                   (worker, external, eligible))
        tc.history(db, user.id, "payroll_worker_saved", now, after={"worker": worker, "external_id": external, "overtime_eligible": eligible})
        return {"worker": worker}
    schedule = schedule_for(db, data)
    key = tc.plain(data.get("employer_key"), "employer identifier", 80)
    overtime = data.get("overtime")
    independent = data.get("independent")
    if overtime not in ("provider", "standard") or type(independent) is not bool:
        fail("Choose a supported payroll policy.", 400)
    db.execute("""INSERT INTO payroll_settings VALUES (?,?,?,?) ON CONFLICT(schedule) DO UPDATE SET
                  employer_key=excluded.employer_key,overtime=excluded.overtime,independent=excluded.independent""",
               (schedule["id"], key, overtime, independent))
    tc.history(db, user.id, "payroll_policy_saved", now, after={"schedule": schedule["id"], "employer_key": key,
                                                               "overtime": overtime, "independent": independent})
    return {"schedule": schedule["id"]}


def line_change(db, user, data, now, schedule, period, run):
    if (period["closed"] and not (run and run["adjustment_of"] and run["status"] in ("open", "ready"))
            or run and run["status"] not in ("open", "ready", "returned")):
        fail("Return the approved run or open an adjustment before changing earnings.")
    run_id = run["id"] if run and run["adjustment_of"] else None
    if data["action"] == "remove_line":
        deleted = db.execute("DELETE FROM payroll_lines WHERE id=? AND period=? AND run IS ?",
                             (request_id(data.get("line"), "earnings line"), period["id"], run_id))
        if deleted.rowcount != 1:
            fail("Earnings line is unavailable.", 404)
        return {"period": period["id"]}
    worker = request_id(data.get("worker"), "staff member")
    terms = clock.profile(db, worker, tc.period_times(period, schedule)[1] - 1)
    if terms["schedule"] != schedule["id"] and not any(w["worker"] == worker for w in
                                                      clock.cards_for_period(db, schedule["id"], *tc.period_times(period, schedule))):
        fail("Choose a worker in this pay period.", 400)
    code = tc.plain(data.get("code"), "pay code", 60)
    reason = tc.plain(data.get("reason"), "reason", 500)
    seconds = tc.integer(data.get("seconds", 0), "earnings seconds", -8640000 if run_id else 0, 8640000)
    amount = tc.integer(data.get("cents", 0), "earnings cents", -1_000_000_000 if run_id else 0, 1_000_000_000)
    if code == "Zero hours" and (seconds or amount):
        fail("A zero-hours confirmation cannot include pay.", 400)
    if code == "Job fee" and (terms["relationship"] != "contractor" or not amount):
        fail("A job fee requires a contractor and an amount.", 400)
    prior = tc.row(db, """SELECT id,seconds,cents FROM payroll_lines WHERE period=? AND run IS ? AND worker=? AND code=?
                         AND reason=? AND (code='Job fee' OR (seconds=? AND cents=?))""",
                   (period["id"], run_id, worker, code, reason, seconds, amount))
    if prior:
        if (prior["seconds"], prior["cents"]) != (seconds, amount):
            fail("That contractor job fee is already recorded. Remove it before replacing it.")
        return {"period": period["id"], "line": prior["id"]}
    entry = db.execute("INSERT INTO payroll_lines(period,run,worker,code,seconds,cents,reason,actor) VALUES(?,?,?,?,?,?,?,?)",
               (period["id"], run_id, worker, code, seconds, amount, reason, user.id))
    tc.history(db, user.id, "payroll_line_saved", now, after={"period": period["id"], "worker": worker},
               reason=reason)
    return {"period": period["id"], "line": entry.lastrowid}


def save_run(db, user, period, run, data, now, schedule):
    if run and run["status"] not in ("open", "returned", "ready"):
        fail("This payroll revision has already been approved.")
    if period["closed"] and not (run and run["adjustment_of"]):
        fail("This period is locked. Use an adjustment for submitted payroll.")
    if tc.period_times(period, schedule)[1] > now:
        fail("Wait until the period ends before sending it for approval.")
    capture = snapshot(db, schedule, period, now, run)
    signature = digest(capture)
    if run and run["status"] == "ready" and run["digest"] == signature and run["prepared_by"] == user.id:
        return {"run": run["id"]}
    if run and run["status"] in ("open", "ready"):
        run_id = run["id"]
        db.execute("UPDATE payroll_runs SET status='ready',prepared_by=?,snapshot=?,digest=? WHERE id=?",
                   (user.id, json.dumps(capture, sort_keys=True), signature, run_id))
    else:
        revision = db.execute("SELECT coalesce(max(revision),0)+1 FROM payroll_runs WHERE period=?", (period["id"],)).fetchone()[0]
        run_id = db.execute("""INSERT INTO payroll_runs(period,revision,status,prepared_by,snapshot,digest)
                               VALUES (?,?,'ready',?,?,?)""", (period["id"], revision, user.id,
                                                               json.dumps(capture, sort_keys=True), signature)).lastrowid
    event(db, run_id, user, now, "prepared", digest=signature)
    return {"run": run_id}


def approve(db, user, run, period, schedule, data, now):
    if run["status"] == "approved" and data.get("digest") == run["digest"]:
        return {"run": run["id"]}
    if run["status"] != "ready" or data.get("digest") != run["digest"]:
        fail("Reload the prepared revision before approving.")
    if setting(db, schedule)["independent"] and run["prepared_by"] == user.id:
        fail("A different authorized user must approve this payroll.")
    if not run["adjustment_of"] and period["closed"]:
        fail("This period was closed outside Payroll. Review its export before approving.")
    capture = snapshot(db, schedule, period, now, run)
    if digest(capture) != run["digest"]:
        fail("Timecards, rates, or earnings changed. Prepare the period again.")
    if capture["pending_corrections"] or any(w["flags"] or any(c["flags"] for c in w["cards"]) for w in capture["workers"]):
        fail("Resolve outstanding timecards, requests, and zero-hours confirmations first.")
    if run["adjustment_of"] and not capture["workers"]:
        fail("Add an earnings adjustment before approving.")
    hours_only = data.get("hours_only") is True
    if any(w["warnings"] for w in capture["workers"]) and not hours_only:
        fail("Resolve pay estimate warnings or approve an hours-only handoff.")
    reason = tc.plain(data.get("reason", ""), "handoff reason", 500, optional=not hours_only)
    db.execute("UPDATE payroll_runs SET status='approved',hours_only=? WHERE id=?", (hours_only, run["id"]))
    checksums = {}
    for kind in ("employees", "contractors"):
        payload = export_bytes(run, capture, kind, hours_only)
        checksums[kind] = sha256(payload.encode()).hexdigest()
        db.execute("INSERT INTO payroll_exports VALUES (?,?,1,?,?)", (run["id"], kind, payload, checksums[kind]))
    event(db, run["id"], user, now, "approved", hours_only=hours_only, reason=reason, digest=run["digest"],
          checksums=checksums)
    return {"run": run["id"]}


def payments(db, run_id):
    """Reuse the immutable run audit trail, including in backups and adjustments."""
    result = {}
    for (payload,) in db.execute("""SELECT details FROM payroll_events
            WHERE run=? AND action='payment_recorded' ORDER BY id""", (run_id,)):
        record = json.loads(payload)
        for worker in record["workers"]:
            result[worker] = record["paid_on"]
    return result


def manual_payment(db, user, run, schedule, data, now):
    if run["status"] != "approved" or run["hours_only"] or run["adjustment_of"] or run["provider_ref"]:
        fail("Only an approved, fully calculated payroll can record manual payments.")
    if data.get("confirmed") is not True:
        fail("Confirm that the selected people have already been paid.", 400)
    paid_on = tc.day(data.get("paid_on"))
    snapshot_data = json.loads(run["snapshot"])
    if not tc.day(snapshot_data["period"]["end_day"]) <= paid_on <= tc.local_time(now, schedule["zone"]).date():
        fail("Enter the actual payment date from the end of the period through today.", 400)
    people = snapshot_data["workers"]
    if not people or any(w["gross"] is None or w["gross"] < 0 for w in people):
        fail("Resolve missing or invalid pay amounts first.")
    due = {w["worker"] for w in people if w["gross"]}
    prior = payments(db, run["id"])
    if data.get("all") is True and data.get("worker") is None:
        selected = due - prior.keys()
    else:
        worker = request_id(data.get("worker"), "employee")
        if worker not in due or worker in prior:
            fail("This employee has no outstanding pay on this revision.")
        selected = {worker}
    event(db, run["id"], user, now, "payment_recorded", workers=sorted(selected), paid_on=paid_on.isoformat())
    if due <= prior.keys() | selected:
        last = max([paid_on.isoformat(), *prior.values()])
        db.execute("UPDATE payroll_runs SET status='paid',paid_on=?,actual_cents=? WHERE id=?",
                   (last, snapshot_data["totals"]["gross"], run["id"]))
        event(db, run["id"], user, now, "paid", method="manual", paid_on=last)
    return {"run": run["id"]}


def close_paid(db, user, run, period, now):
    if run["status"] != "paid" or not run["paid_on"] or run["adjustment_of"]:
        fail("Confirm payment for everyone on the original payroll before closing.")
    if not period["closed"]:
        db.execute("UPDATE time_periods SET closed=? WHERE id=?", (now, period["id"]))
        event(db, run["id"], user, now, "period_closed", paid_on=run["paid_on"])
        tc.history(db, user.id, "pay_period_closed", now, before=period,
                   after={**period, "closed": now, "run": run["id"]})
    return {"run": run["id"], "closed": period["closed"] or now}


def transition(db, user, run, period, data, now):
    action = data["action"]
    original = run["status"]
    if action in ("return", "submit") and payments(db, run["id"]):
        fail("Payment has already begun. Finish recording payments on this revision.")
    if action == "return":
        if original not in ("ready", "approved"):
            fail("Only unsubmitted payroll can be returned.")
        if original == "approved" and not run["adjustment_of"]:
            db.execute("UPDATE time_periods SET closed=NULL WHERE id=?", (period["id"],))
        new = "returned"
        reason = tc.plain(data.get("reason"), "return reason", 500)
        if run["adjustment_of"]:
            revision = db.execute("SELECT max(revision)+1 FROM payroll_runs WHERE period=?", (period["id"],)).fetchone()[0]
            draft = db.execute("""INSERT INTO payroll_runs(period,adjustment_of,revision,status,prepared_by,snapshot,digest)
                                  VALUES (?,?,?,'open',?,'{}','')""",
                               (period["id"], run["adjustment_of"], revision, user.id)).lastrowid
            db.execute("""INSERT INTO payroll_lines(period,run,worker,code,seconds,cents,reason,actor)
                          SELECT period,?,worker,code,seconds,cents,reason,actor FROM payroll_lines WHERE run=?""",
                       (draft, run["id"]))
            db.execute("UPDATE payroll_runs SET status='returned' WHERE id=?", (run["id"],))
            event(db, run["id"], user, now, "returned", reason=reason)
            event(db, draft, user, now, "adjustment_revised", original=run["id"])
            return {"run": draft}
    elif action == "submit":
        if original == "submitted" and data.get("provider_ref") == run["provider_ref"]:
            return {"run": run["id"]}
        if original != "approved":
            fail("Approve the payroll revision before recording submission.")
        if not db.execute("SELECT 1 FROM payroll_events WHERE run=? AND action='downloaded' AND json_extract(details,'$.kind')='employees'",
                          (run["id"],)).fetchone():
            fail("Download the employee payroll file before recording submission.")
        reference = tc.plain(data.get("provider_ref"), "provider reference", 150)
        if db.execute("SELECT 1 FROM payroll_runs WHERE provider_ref=? AND id<>?", (reference, run["id"])).fetchone():
            fail("This provider reference already belongs to another run.")
        db.execute("UPDATE payroll_runs SET provider_ref=? WHERE id=?", (reference, run["id"]))
        new, reason = "submitted", ""
    elif action == "paid":
        if original == "paid" and data.get("paid_on") == run["paid_on"] and data.get("actual_cents") == run["actual_cents"]:
            return {"run": run["id"]}
        if original != "submitted" or data.get("confirmed") is not True:
            fail("Confirm payment with the provider before marking this run paid.")
        day = tc.day(data.get("paid_on"))
        schedule = tc.get_schedule(db, period["schedule"])
        if day > tc.local_time(now, schedule["zone"]).date():
            fail("Enter today or an earlier confirmed payment date.", 400)
        actual = data.get("actual_cents")
        if actual is not None:
            actual = tc.integer(actual, "provider gross cents", -1_000_000_000 if run["adjustment_of"] else 0, 1_000_000_000)
        expected = json.loads(run["snapshot"])["totals"]["gross"]
        reason = tc.plain(data.get("reason", ""), "reconciliation note", 500,
                          optional=actual is None or actual == expected)
        db.execute("UPDATE payroll_runs SET paid_on=?,actual_cents=? WHERE id=?", (day.isoformat(), actual, run["id"]))
        new = "paid"
    else:
        if original != "submitted":
            fail("Only a submitted run can be rejected or voided.")
        reason = tc.plain(data.get("reason"), "provider review note", 500)
        new = "rejected" if action == "reject" else "voided"
    db.execute("UPDATE payroll_runs SET status=? WHERE id=?", (new, run["id"]))
    event(db, run["id"], user, now, new, reason=reason)
    return {"run": run["id"]}


def action(db, user, data, now):
    operation = data.get("action")
    if not isinstance(operation, str):
        fail("Choose a payroll action.", 400)
    if operation in ("configure", "worker"):
        return configuration(db, user, data, now)
    if operation in ("mark_paid", "close") and not user.admin:
        fail("An administrator must confirm manual payments and close payroll.", 403)
    permission = ACTIONS.get(operation)
    if not permission:
        fail("Choose a payroll action.", 400)
    schedule = schedule_for(db, data)
    access(db, user, schedule, "payroll_view")
    access(db, user, schedule, permission)
    _, period = period_for_query(db, schedule, data, now)
    if not period:
        fail("Save a pay period for the selected date.", 404)
    if period["id"] is None:
        if operation not in ("line", "prepare"):
            fail("Prepare payroll before using this action.")
        ident = clock.save_period(db, period, user.id, now)["id"]
        period = clock.period_for(db, ident)[0]
    run_id = request_id(data["run"], "payroll run") if data.get("run") else None
    run = current_run(db, period["id"], run_id, full=True)
    if run_id and run is None:
        fail("Payroll run is unavailable.", 404)
    if run_id and operation not in ("close", "adjustment") and current_run(db, period["id"])["id"] != run_id:
        fail("Reload the latest payroll revision.")
    if operation in ("line", "remove_line"):
        return line_change(db, user, data, now, schedule, period, run)
    if operation == "prepare":
        return save_run(db, user, period, run, data, now, schedule)
    if not run:
        fail("Prepare payroll first.")
    if operation in ("mark_paid", "close"):
        if not run_id or run["digest"] != data.get("digest"):
            fail("Reload the approved payroll before confirming payment.")
        if operation == "close":
            return close_paid(db, user, run, period, now)
        return manual_payment(db, user, run, schedule, data, now)
    if operation == "approve":
        return approve(db, user, run, period, schedule, data, now)
    if operation == "adjustment":
        if run["status"] not in ("paid", "rejected", "voided"):
            fail("Use a closed provider result to start an adjustment.")
        existing = tc.row(db, "SELECT id FROM payroll_runs WHERE adjustment_of=? AND status IN ('open','ready')", (run["id"],))
        if existing:
            return {"run": existing["id"]}
        revision = db.execute("SELECT coalesce(max(revision),0)+1 FROM payroll_runs WHERE period=?", (period["id"],)).fetchone()[0]
        new = db.execute("""INSERT INTO payroll_runs(period,adjustment_of,revision,status,prepared_by,snapshot,digest)
                            VALUES (?,?,?,'open',?,'{}','')""", (period["id"], run["id"], revision, user.id)).lastrowid
        event(db, new, user, now, "adjustment_opened", original=run["id"])
        return {"run": new}
    return transition(db, user, run, period, data, now)


def export_bytes(run, captured, kind, hours_only):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("Batch", "Revision", "Period start", "Period end", "Payday", "Payroll ID", "Name", "Record type",
                     "Pay code", "Seconds", "Amount", "Currency", "Hours only", "Reason", "Workweek", "Started UTC", "Ended UTC"))
    for worker in captured["workers"]:
        if (worker["relationship"] == "contractor") != (kind == "contractors"):
            continue
        if not worker["paid"] and not worker["lines"] and not worker["gross"]:
            continue
        payroll_id = worker["external_id"] or f'POS-{worker["worker"]}'
        base = (run["id"], run["revision"], captured["period"]["start_day"], captured["period"]["end_day"],
                captured["period"]["pay_day"], payroll_id, worker["name"])
        tail = (captured["schedule"]["currency"], "yes" if hours_only else "no")
        def emit(record, code, seconds, amount=None, reason="", week="", start="", end=""):
            money = "" if amount is None else str((Decimal(amount) / 100).quantize(Decimal(".01")))
            writer.writerow(map(tc.safe_csv, (*base, record, code, seconds, money, *tail, reason, week, start, end)))
        if not run["adjustment_of"]:
            line_sum = sum(line["cents"] for line in worker["lines"])
            gross = None if hours_only or worker["gross"] is None else worker["gross"] - line_sum
            if worker["paid"] or gross:
                emit("Base", "Gross wages" if gross is not None else "Paid hours", worker["paid"], gross)
            if worker["regular"] is not None and worker["paid"]:
                emit("Breakdown", "Regular hours", worker["regular"])
                emit("Breakdown", "Overtime hours", worker["overtime"])
            if hours_only:
                for card in worker["cards"]:
                    for part in card["segments"]:
                        emit("Breakdown", "Paid time", part["paid"], week=part["week"], start=part["start"], end=part["end"])
        for line in worker["lines"]:
            emit("Earnings", line["code"], line["seconds"], line["cents"], line["reason"])
    return output.getvalue()


def download(db, user, run_id, kind, now):
    if kind not in ("employees", "contractors"):
        fail("Choose an export type.", 400)
    run = tc.row(db, "SELECT * FROM payroll_runs WHERE id=?", (request_id(run_id, "payroll run"),))
    if not run:
        fail("Payroll run is unavailable.", 404)
    _, schedule = clock.period_for(db, run["period"])
    access(db, user, schedule, "payroll_view")
    access(db, user, schedule, "payroll_export")
    if run["status"] not in ("approved", "submitted", "paid", "rejected", "voided", "returned"):
        fail("Only an approved revision can be downloaded.")
    saved = tc.row(db, "SELECT payload,checksum FROM payroll_exports WHERE run=? AND kind=?", (run["id"], kind))
    if not saved or sha256(saved["payload"].encode()).hexdigest() != saved["checksum"]:
        fail("The approved payroll file is unavailable or damaged.")
    event(db, run["id"], user, now, "downloaded", kind=kind, sha256=saved["checksum"])
    prefix = "superseded-payroll" if run["status"] == "returned" else "payroll"
    name = f"{prefix}-{run['id']}-r{run['revision']}-{kind}.csv"
    return Response(saved["payload"], media_type="text/csv", headers={**PRIVATE, "Content-Disposition": f'attachment; filename="{name}"'})


def download_legacy(db, user, export_id):
    row = tc.row(db, "SELECT * FROM time_exports WHERE id=?", (request_id(export_id, "hours export"),))
    if not row:
        fail("Hours export is unavailable.", 404)
    _, schedule = clock.period_for(db, row["period"])
    access(db, user, schedule, "payroll_view")
    access(db, user, schedule, "payroll_export")
    filename = f"legacy-hours-{row['id']}.csv"
    return Response(row["payload"], media_type="text/csv",
                    headers={**PRIVATE, "Content-Disposition": f'attachment; filename="{filename}"'})


def overview(db, user, query, now):
    schedules = tc.rows(db, "SELECT * FROM time_schedules ORDER BY employer,name,id")
    if not user.admin and not any("payroll_view" in grants for grants in user.grants.values()):
        fail("Payroll access is required.", 403)
    visible = [s for s in schedules if partial_allowed(user, scope(db, s), "payroll_view")]
    if not visible:
        return {"schedules": [], "admin": user.admin}
    schedule = schedule_for(db, query) if query.get("schedule") else visible[0]
    branches = scope(db, schedule)
    full = allowed(user, branches, "payroll_view")
    scoped = [loc for loc in tc.rows(db, "SELECT id,name FROM locations ORDER BY name,id")
              if loc["id"] in branches and user.allows("payroll_view", loc["id"])]
    location = request_id(query["location"], "location") if query.get("location") else (
        None if full or not scoped else scoped[0]["id"])
    if location is not None:
        access(db, user, schedule, "payroll_view", location)
    elif not full:
        fail("Payroll access is required for this schedule.", 403)
    today, period = period_for_query(db, schedule, query, now)
    dates = period_choices(db, schedule, today) if full else []
    if dates and query.get("due") == "1" and not query.get("date") and not query.get("run"):
        ended = [p for p in dates if p["end_day"] < today.isoformat()]
        # Consider older periods only when there is actual work or a saved run.
        for index, candidate in enumerate(ended):
            if candidate["closed"]:
                continue
            if not index or candidate["id"] or clock.cards_for_period(
                    db, schedule["id"], *tc.period_times(candidate, schedule)):
                period = period_at(db, schedule, tc.day(candidate["start_day"]))
                break
    previous, following = nearby(db, schedule, period, today) if period else (None, None)
    can_manage = {grant: full and location is None and allowed(user, branches, grant) for grant in set(ACTIONS.values()) | {"payroll_export"}}
    result = {"dates": dates, "today": today.isoformat(), "schedules": visible, "schedule": schedule, "period": period, "now": now, "previous": previous,
              "next": following, "locations": scoped, "location": location, "full": full,
              "display_zone": staff.location_time_zone(db, location if location is not None else user.location),
              "can": can_manage, "admin": user.admin, "policy": setting(db, schedule)}
    if user.admin:
        result["workers"] = tc.rows(db, """SELECT p.worker,a.name,w.external_id,w.overtime_eligible
            FROM time_profiles p JOIN staff_accounts a ON a.id=p.worker
            LEFT JOIN payroll_workers w ON w.worker=p.worker ORDER BY a.name,p.worker""")
    if period is None:
        return result
    run_id = request_id(query["run"], "payroll run") if full and location is None and query.get("run") else None
    run = current_run(db, period["id"], run_id, full=True) if full and location is None and period["id"] else None
    if run_id and not run:
        fail("Payroll run is unavailable.", 404)
    versions = tc.rows(db, "SELECT id,revision,status,adjustment_of FROM payroll_runs WHERE period=? ORDER BY revision DESC",
                       (period["id"],)) if full and location is None else []
    legacy = tc.rows(db, "SELECT id,kind,generated FROM time_exports WHERE period=? ORDER BY id DESC",
                     (period["id"],)) if full and location is None else []
    start, end = tc.period_times(period, schedule)
    discrepancies = tc.rows(db, """SELECT c.id,c.worker,c.card,c.location,c.started,c.ended,c.reason,a.name
        FROM time_corrections c JOIN staff_accounts a ON a.id=c.worker
        WHERE c.schedule=? AND c.status='payroll_review' AND c.started<? AND c.ended>?
          AND (? IS NULL OR c.location=?) ORDER BY c.id""", (schedule["id"], end, start, location, location))
    events = tc.rows(db, """SELECT e.action,e.happened,e.details,a.name FROM payroll_events e
                            JOIN staff_accounts a ON a.id=e.actor WHERE e.run=? ORDER BY e.id DESC""",
                     (run["id"],)) if run else []
    if run and (run["status"] not in ("open", "ready", "returned") or run_id and run["status"] == "returned"):
        captured = json.loads(run["snapshot"])
    else:
        captured = snapshot(db, schedule, period, now, run, location)
    changed = bool(run and run["status"] == "ready" and digest(captured) != run["digest"])
    if location is not None:
        # Branch-filtered views never return other branches' inputs or regional overtime totals.
        for worker in captured["workers"]:
            worker["regular"] = worker["overtime"] = None
    display_zones = {loc["id"]: staff.location_time_zone(db, loc["id"]) for loc in scoped}
    for item in discrepancies:
        item["display_zone"] = display_zones.get(item.pop("location"), result["display_zone"])
    card_locations = dict(db.execute("SELECT id,location FROM time_cards WHERE schedule=? AND started<? AND coalesce(ended,?)>?",
                                     (schedule["id"], end, now, start)))
    for worker in captured["workers"]:
        for card in worker["cards"]:
            card["display_zone"] = display_zones.get(card_locations.get(card["id"]), result["display_zone"])
    has_exports = bool(run and db.execute("SELECT 1 FROM payroll_exports WHERE run=?", (run["id"],)).fetchone())
    return {**result, "captured": captured, "run": {k: v for k, v in run.items() if k != "snapshot"} if run else None,
            "has_exports": has_exports,
            "payments": payments(db, run["id"]) if run else {}, "changed": changed,
            "versions": versions, "events": events, "legacy": legacy, "discrepancies": discrepancies}


def install(pos):
    @pos.app.api_route("/api/payroll", methods=["GET", "POST"])
    async def payroll(request: Request):
        if denied := await pos.guard(request):
            return denied
        user = staff.CURRENT.get()
        demo = getattr(pos, "LIVE_DEMO", False)
        if getattr(pos, "DEMO_MODE", False) and not (demo and user.admin):
            return JSONResponse({"error": "Payroll access is required."}, 403, headers=PRIVATE)
        method = request.method
        query = dict(request.query_params)
        data = await json_object(request, 32768) if method == "POST" else None

        def work():
            if demo:
                with closing(pos.get_db()) as db:
                    if not pos.demo.live_sample(db):
                        fail("Payroll requires a disposable demo shop.", 403)
                if data and (data.get("action") in ("submit", "paid", "reject", "void") or data.get("hours_only")):
                    fail("Only sample payments are available in the demo.", 403)
            now = int(clock.time())
            if method == "POST":
                with clock.transaction(pos) as db:
                    return action(db, user, data, now)
            if query.get("download"):
                with clock.transaction(pos) as db:
                    return download(db, user, query["download"], query.get("kind"), now)
            with closing(pos.get_db()) as db, db:
                db.execute("BEGIN")
                if query.get("legacy"):
                    return download_legacy(db, user, query["legacy"])
                return {**overview(db, user, query, now), "demo": demo}

        try:
            result = await run_in_threadpool(work)
        except tc.TimeError as exc:
            return JSONResponse({"error": str(exc)}, exc.status, headers=PRIVATE)
        return result if isinstance(result, Response) else JSONResponse(result, headers=PRIVATE)
