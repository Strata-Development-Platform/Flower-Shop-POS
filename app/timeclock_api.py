"""Shared-terminal authentication, worker timecards, and administration."""

import json
import secrets
from contextlib import closing, contextmanager
from datetime import timedelta
from time import time

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import staff, timeclock as tc
    from . import timeclock_sheet as sheet, timeclock_grid, timeclock_review, timeclock_location
    from .request_payloads import json_object
else:
    import staff
    import timeclock as tc
    import timeclock_sheet as sheet
    import timeclock_grid
    import timeclock_review
    import timeclock_location
    from request_payloads import json_object

MAX_ATTEMPTS = 8
AUTH_SECONDS = 90


@contextmanager
def transaction(pos, *, read_only=False):
    with closing(pos.get_db() if read_only else pos.get_rw()) as db, db:
        db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
        yield db


def profile(db, worker, at=None):
    result = tc.row(db, """SELECT p.*,a.name,a.active,a.must_change_password
        FROM time_profiles p JOIN staff_accounts a ON a.id=p.worker WHERE p.worker=?""", (worker,))
    if result is None:
        raise tc.TimeError("Worker timeclock profile not found.", 404)
    terms = tc.row(db, """SELECT relationship,basis,schedule FROM time_profile_terms
        WHERE worker=? AND effective<=? ORDER BY effective DESC LIMIT 1""", (worker, int(time()) if at is None else at))
    return {**result, **(terms or {})}


def worker_locations(db, worker):
    locations = tc.rows(db, """SELECT l.id,l.name FROM locations l WHERE l.active AND EXISTS (
        SELECT 1 FROM staff_locations s WHERE s.staff_id=? AND s.location_id=l.id
        AND s.grant_name IN ('time_self','timeclock_only')
        UNION ALL SELECT 1 FROM staff_accounts a WHERE a.id=? AND a.company_role IN ('owner','admin'))
        ORDER BY l.name,l.id""", (worker, worker))
    return [{**loc, "display_zone": staff.location_time_zone(db, loc["id"])} for loc in locations]


def worker_at(db, worker, location, *, mobile=False):
    p = profile(db, worker)
    if not p["enabled"] or not p["active"] or (p["must_change_password"] and not mobile):
        raise tc.TimeError("Timeclock access is unavailable for this worker.", 403)
    if location not in {branch["id"] for branch in worker_locations(db, worker)}:
        raise tc.TimeError("This worker does not have timeclock access at this location.", 403)
    return p


def credentials_attempt(db, key, now):
    db.execute("DELETE FROM time_attempts WHERE expires<=?", (now,))
    db.execute("""INSERT INTO time_attempts(scope,expires,attempts) VALUES(?,?,1)
                  ON CONFLICT(scope) DO UPDATE SET attempts=attempts+1""", (key, now + 300))
    return db.execute("SELECT attempts FROM time_attempts WHERE scope=?", (key,)).fetchone()[0]


def terminal(db, token, user):
    current = staff.session(db, token)
    if not current or current.id != user.id or current.must_change_password or current.location != user.location or current.register != user.register:
        raise tc.TimeError("Your POS session changed. Open Timeclock again.", 409)
    if current.location is None:
        raise tc.TimeError("Select the terminal's location before using Timeclock.")
    return current


def open_card(db, worker):
    return tc.row(db, "SELECT * FROM time_cards WHERE worker=? AND ended IS NULL", (worker,))


def status(db, worker, location, *, allow_transfer=False):
    current = open_card(db, worker)
    on_break = current and db.execute("SELECT 1 FROM time_breaks WHERE card=? AND ended IS NULL", (current["id"],)).fetchone()
    if current and current["location"] != location:
        actions = ["transfer"] if allow_transfer and not on_break else []
    elif on_break:
        actions = ["break_end", "out"]
    elif current:
        actions = [f"break_{kind}" for kind, enabled in tc.break_policy(db).items() if enabled] + ["out"]
    else:
        actions = ["in"]
    return {"status": "on_break" if on_break else "working" if current else "off",
            "started": current["started"] if current else None, "actions": actions,
            "open_location": current["location"] if current else None,
            "open_display_zone": staff.location_time_zone(db, current["location"]) if current else None}


def punch_receipt(db, worker):
    result = tc.row(db, """SELECT h.action,h.happened AS at,l.name AS location,c.zone,c.location AS location_id
        FROM time_history h JOIN time_cards c ON c.id=h.card JOIN locations l ON l.id=c.location
        WHERE c.worker=? AND h.action IN ('in','out','break_paid','break_unpaid','break_end','transfer_in')
        ORDER BY h.id DESC LIMIT 1""", (worker,))
    if result:
        result["display_zone"] = staff.location_time_zone(db, result.pop("location_id"))
    return result


def allowed_job(db, p, name):
    if name:
        job = db.execute("SELECT name FROM time_jobs WHERE worker=? AND name=? AND active", (p["worker"], name)).fetchone()
        if not job:
            raise tc.TimeError("Choose an active job or project.")
        return job[0]
    return ""


def work_context(db, schedule, location):
    settings = staff.location_settings(db, location)
    return settings.get("timeclock_zone", schedule["zone"]), settings.get("timeclock_jurisdiction", schedule["jurisdiction"])


def create_card(db, p, location, started, ended, job, invoice):
    p = profile(db, p["worker"], started)
    schedule = tc.get_schedule(db, p["schedule"])
    zone_name, jurisdiction = work_context(db, schedule, location)
    tc.require_open(db, schedule, started, ended if ended is not None else started + 1)
    if tc.overlaps(db, p["worker"], started, ended):
        raise tc.TimeError("This entry overlaps recorded time.", 409)
    card = db.execute("""INSERT INTO time_cards(worker,location,schedule,relationship,basis,zone,jurisdiction,job,invoice,started,ended)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                      (p["worker"], location, p["schedule"], p["relationship"], p["basis"],
                       zone_name, jurisdiction, job, invoice, started, ended)).lastrowid
    return tc.row(db, "SELECT * FROM time_cards WHERE id=?", (card,))


def punch(db, worker, location, data, now, *, allow_transfer=False, host=None, mobile=False):
    p = worker_at(db, worker, location, mobile=mobile)
    action = data.get("action")
    if action not in status(db, worker, location, allow_transfer=allow_transfer)["actions"]:
        raise tc.TimeError("This action is no longer available. Check your current shift.", 409)
    current = open_card(db, worker)
    if action == "in":
        job = tc.plain(data.get("job", ""), "job", optional=True)
        invoice = tc.plain(data.get("invoice", ""), "invoice reference", optional=True)
        job = allowed_job(db, p, job)
        card = create_card(db, p, location, now, None, job, invoice)
        tc.history(db, worker, action, now, card=card["id"], after={**card, "terminal": host})
        return {"action": action, "at": now, "card": card["id"]}
    old_schedule = tc.get_schedule(db, current["schedule"])
    tc.require_open(db, old_schedule, current["started"], now + 1)
    before = tc.card_snapshot(db, current)
    cid = current["id"]
    if action in ("out", "transfer"):
        if now <= current["started"]:
            raise tc.TimeError("Wait a moment before closing the new shift.", 409)
        db.execute("UPDATE time_breaks SET ended=? WHERE card=? AND ended IS NULL", (now, cid))
        db.execute("UPDATE time_cards SET ended=?,revision=revision+1 WHERE id=?", (now, cid))
    elif action == "break_end":
        db.execute("UPDATE time_breaks SET ended=? WHERE card=? AND ended IS NULL", (now, cid))
    else:
        db.execute("INSERT INTO time_breaks(card,kind,started) VALUES(?,?,?)", (cid, action.removeprefix("break_"), now))
    after = tc.card_snapshot(db, tc.row(db, "SELECT * FROM time_cards WHERE id=?", (cid,)))
    tc.history(db, worker, action, now, card=cid, before=before, after={**after, "terminal": host})
    if action == "transfer":
        card = create_card(db, p, location, now, None, current["job"], current["invoice"])
        tc.history(db, worker, "transfer_in", now, card=card["id"], after=card)
    return {"action": action, "at": now, "card": cid}


def get_card(db, cid):
    card = tc.row(db, "SELECT * FROM time_cards WHERE id=?", (tc.integer(cid, "timecard"),))
    if not card:
        raise tc.TimeError("Timecard not found.", 404)
    return card


def managing_locations(db, user):
    all_locations = tc.rows(db, "SELECT id,name,active FROM locations ORDER BY name,id")
    return [{**loc, "display_zone": staff.location_time_zone(db, loc["id"])}
            for loc in all_locations if user.allows("time_approve", loc["id"])]


def review_location(db, user, location):
    if location not in {loc["id"] for loc in managing_locations(db, user)}:
        raise tc.TimeError("You cannot review time for this location.", 403)


def card_view(db, card, now, start=None, stop=None, *, clip=False):
    breaks = tc.card_breaks(db, card["id"])
    end = card["ended"] if card["ended"] is not None else now
    a, b = (max(card["started"], start), min(end, stop)) if clip else (card["started"], end)
    duration = max(0, b - a)
    paid_break = tc.seconds_in_breaks(breaks, a, b, "paid")
    unpaid = tc.seconds_in_breaks(breaks, a, b, "unpaid")
    schedule = tc.get_schedule(db, card["schedule"])
    daily = [{"day": day, "week": week, "worked": b - a - pb - ub, "paid_break": pb, "unpaid_break": ub}
             for _, day, week, a, b, pb, ub in tc.segments({**card, "ended": end}, breaks, schedule,
                                                         card["started"] if start is None else start, end if stop is None else min(end, stop))]
    return {**card, "breaks": breaks, "paid_break": paid_break, "unpaid_break": unpaid,
            "display_zone": staff.location_time_zone(db, card["location"]),
            "visible_start": a, "visible_end": None if card["ended"] is None and b == now else b,
            "worked": duration - paid_break - unpaid, "paid": duration - unpaid, "daily": daily,
            "issues": tc.card_issues(db, card, now), "is_approved": card["approved"] == card["revision"]}


def review_card(db, user, data, now):
    card = get_card(db, data.get("id"))
    review_location(db, user, card["location"])
    if type(data.get("revision")) is not int or data["revision"] != card["revision"]:
        raise tc.TimeError("This timecard changed. Review its latest revision.", 409)
    if card["ended"] is None:
        raise tc.TimeError("Close the shift before approving it.", 409)
    tc.require_open(db, tc.get_schedule(db, card["schedule"]), card["started"], card["ended"])
    issues = tc.card_issues(db, card, now)
    reason = tc.plain(data.get("reason", ""), "review reason", 500, optional=True)
    if issues and (issues != ["Long shift"] or not reason):
        raise tc.TimeError("Resolve the timecard's outstanding issues before approval.", 409)
    if card["approved"] != card["revision"]:
        db.execute("UPDATE time_cards SET approved=revision,approved_at=?,long_reviewed=revision WHERE id=?", (now, card["id"]))
        tc.history(db, user.id, "approved", now, card=card["id"], after={"revision": card["revision"]}, reason=reason)
    return card["id"]


def correction_times(data, display_zone):
    return (tc.correction_timestamp(data.get("started"), display_zone, data.get("started_occurrence")),
            tc.correction_timestamp(data.get("ended"), display_zone, data.get("ended_occurrence")))


def correction_data(db, data, worker, location, now, card=None):
    if card and (card["worker"] != worker or location != card["location"]):
        raise tc.TimeError("A correction must target the original worker and location.", 403)
    display_zone = staff.location_time_zone(db, location)
    if data.get("display_zone", display_zone) != display_zone:
        raise tc.TimeError("The work location time zone changed. Refresh and reopen the correction.", 409)
    start, end = correction_times(data, display_zone)
    if not start < end <= now or end - start > 7 * 86400:
        raise tc.TimeError("Enter a completed shift with an end after its start, within seven days.")
    job = tc.plain(data.get("job", card["job"] if card else ""), "job", optional=True)
    invoice = tc.plain(data.get("invoice", card["invoice"] if card else ""), "invoice reference", optional=True)
    if not card or job != card["job"]:
        job = allowed_job(db, profile(db, worker, start), job)
    reason = tc.plain(data.get("reason"), "reason for correction", 500)
    breaks = data.get("breaks")
    if breaks is not None:
        if not isinstance(breaks, list) or len(breaks) > 50:
            raise tc.TimeError("Enter up to 50 break intervals.")
        validated = []
        for item in breaks:
            if not isinstance(item, dict) or item.get("kind") not in ("paid", "unpaid"):
                raise tc.TimeError("Choose a paid or unpaid break.")
            a, b = correction_times(item, display_zone)
            if not start <= a <= b <= end or validated and a < validated[-1]["ended"]:
                raise tc.TimeError("List breaks in start order, within the shift, with no overlapping breaks.")
            validated.append({"kind": item["kind"], "started": a, "ended": b})
        breaks = validated
    return start, end, job, invoice, reason, breaks


def apply_correction(db, actor, worker, location, changes, now, card=None):
    start, end, job, invoice, reason, breaks = changes
    if card:
        schedule = tc.get_schedule(db, card["schedule"])
        tc.require_open(db, schedule, card["started"], (card["ended"] or now) + int(card["ended"] is None))
        tc.require_open(db, schedule, start, end)
        if tc.overlaps(db, worker, start, end, card["id"]):
            raise tc.TimeError("The corrected shift overlaps recorded time.", 409)
        before = tc.card_snapshot(db, card)
        if breaks is None and any(b["started"] < start or b["started"] > end or (b["ended"] is not None and b["ended"] > end) for b in before["breaks"]):
            raise tc.TimeError("The corrected shift must include its recorded breaks.", 409)
        db.execute("UPDATE time_breaks SET ended=? WHERE card=? AND ended IS NULL", (end, card["id"]))
        db.execute("""UPDATE time_cards SET started=?,ended=?,job=?,invoice=?,revision=revision+1,approved=NULL,
                      approved_at=NULL,long_reviewed=NULL WHERE id=?""", (start, end, job, invoice, card["id"]))
        result = get_card(db, card["id"])
    else:
        before = None
        result = create_card(db, profile(db, worker), location, start, end, job, invoice)
    if breaks is not None:
        db.execute("DELETE FROM time_breaks WHERE card=?", (result["id"],))
        db.executemany("INSERT INTO time_breaks(card,kind,started,ended) VALUES(?,?,?,?)",
                       ((result["id"], item["kind"], item["started"], item["ended"]) for item in breaks))
    result = tc.card_snapshot(db, result)
    tc.history(db, actor, "corrected", now, card=result["id"], before=before, after=result, reason=reason)
    return result["id"]


def dashboard(pos, db, user, filters, now, *, weekly=False):
    if weekly:
        # Comparison totals always include all punches, not an approval-status subset.
        filters = {key: value for key, value in filters.items() if key not in ('period', 'review')}
    locations = managing_locations(db, user)
    if not locations:
        raise tc.TimeError("You do not have permission to view the Timeclock Dashboard.", 403)
    selection = filters.get("location", "all" if weekly and user.admin else user.location)
    allowed = {loc["id"] for loc in locations}
    if selection not in (None, "all"):
        selection = tc.integer(selection, "location")
        if selection not in allowed:
            raise tc.TimeError("You cannot review time for this location.", 403)
        allowed = {selection}
    marks = ",".join("?" for _ in allowed)
    workers = tc.rows(db, f"""SELECT DISTINCT p.worker,p.relationship,p.enabled,p.schedule,a.name,a.active
        FROM time_profiles p JOIN staff_accounts a ON a.id=p.worker
        WHERE EXISTS (SELECT 1 FROM staff_locations s WHERE s.staff_id=p.worker AND s.location_id IN ({marks})
                      AND s.grant_name IN ('time_self','timeclock_only'))
        OR EXISTS (SELECT 1 FROM time_cards c WHERE c.worker=p.worker AND c.location IN ({marks}))
        OR (? AND a.company_role IN ('owner','admin')) ORDER BY a.name,p.worker""", (*allowed, *allowed, user.admin))
    active_terms = {item["worker"]: item for item in tc.rows(db, """SELECT worker,relationship,schedule FROM time_profile_terms t
        WHERE effective=(SELECT MAX(effective) FROM time_profile_terms WHERE worker=t.worker AND effective<=?)""", (now,))}
    workers = [{**item, **active_terms.get(item["worker"], {})} for item in workers]
    schedules = tc.rows(db, "SELECT * FROM time_schedules ORDER BY name,id")
    if not user.admin:
        schedule_ids = {item["schedule"] for item in workers}
        schedule_ids.update(item[0] for item in db.execute(f"SELECT DISTINCT schedule FROM time_cards WHERE location IN ({marks})", tuple(allowed)))
        schedules = [item for item in schedules if item["id"] in schedule_ids]
    sid = filters.get("schedule") or (schedules[0]["id"] if len(schedules) == 1 else None)
    schedule = next((item for item in schedules if item["id"] == sid), None)
    if sid is not None and not schedule:
        raise tc.TimeError("Choose an available pay schedule.", 403)
    periods = tc.rows(db, f"""SELECT p.*,{tc.PERIOD_LOCKED} AS locked,
        EXISTS(SELECT 1 FROM payroll_runs r WHERE r.period=p.id) AS has_payroll,
        EXISTS(SELECT 1 FROM time_exports e WHERE e.period=p.id) AS has_export
        FROM time_periods p WHERE p.schedule=? ORDER BY p.start_day DESC""", (sid,)) if sid else []
    tz = schedule["zone"] if schedule else staff.location_settings(db, selection).get("timeclock_zone", "UTC")
    display_zone = staff.location_time_zone(db, selection if type(selection) is int else user.location)
    if weekly and schedule is None:
        tz = display_zone
    today = tc.local_time(now, tz).date()
    today_text = today.isoformat()
    suggestions = tc.previews(schedule, None, now) if schedule else []
    selected = filters.get("period")
    period = next((p for p in periods if p["id"] == selected), None) if selected else next(
        (p for p in periods if p["start_day"] <= today_text <= p["end_day"]), None)
    if selected and period is None:
        raise tc.TimeError("Choose a pay period in this schedule.")
    defaults = period or (suggestions[0] if suggestions else {"start_day": (today - timedelta(days=6)).isoformat(),
                                                             "end_day": today_text})
    first = tc.day(filters.get("from") or defaults["start_day"])
    last = tc.day(filters.get("through") or defaults["end_day"])
    if weekly:
        first = timeclock_review.monday(tc.day(filters.get("week") or filters.get("from") or today_text))
        last = first + timedelta(days=6)
        if first > timeclock_review.monday(today):
            raise tc.TimeError("Choose the current week or an earlier week.")
    if not 0 <= (last - first).days <= 366:
        raise tc.TimeError("Choose a date range up to one year.")
    start, end = tc.midnight(first, tz), tc.midnight(last + timedelta(days=1), tz)
    if weekly:
        workers = [{**item, **{key: value for key, value in profile(db, item['worker'], min(end - 1, now)).items()
                               if key in ('relationship', 'schedule')}} for item in workers]
    cards = tc.rows(db, f"""SELECT c.*,a.name,l.name AS location_name,
        c.id IN (SELECT card FROM time_history WHERE action='corrected' AND card IS NOT NULL) AS corrected
        FROM time_cards c JOIN staff_accounts a ON a.id=c.worker JOIN locations l ON l.id=c.location
        WHERE c.location IN ({marks}) AND c.started<? AND (c.ended IS NULL OR c.ended>?)
        AND (? IS NULL OR c.schedule=?) ORDER BY c.started DESC,c.id DESC""", (*allowed, end, start, sid, sid))
    corrections = tc.rows(db, f"""SELECT r.*,a.name,l.name AS location_name FROM time_corrections r
        JOIN staff_accounts a ON a.id=r.worker JOIN locations l ON l.id=r.location
        WHERE r.location IN ({marks}) AND r.status IN ('pending','payroll_review') ORDER BY r.submitted,r.id""", tuple(allowed))
    live = tc.rows(db, f"""SELECT c.worker,c.location,l.name AS location_name,c.started,
        EXISTS (SELECT 1 FROM time_breaks b WHERE b.card=c.id AND b.ended IS NULL) AS on_break,
        (SELECT max(h.happened) FROM time_history h WHERE h.card=c.id) AS last_punch,c.id AS card
        FROM time_cards c JOIN locations l ON l.id=c.location WHERE c.ended IS NULL AND c.location IN ({marks})""", tuple(allowed))
    live_map = {item["worker"]: item for item in live}
    last_punches = {item["worker"]: item for item in tc.rows(db, f"""SELECT worker,location,location_name,last_punch FROM (
        SELECT c.worker,c.location,l.name AS location_name,h.happened AS last_punch,
               row_number() OVER (PARTITION BY c.worker ORDER BY h.happened DESC,h.id DESC) AS recency
        FROM time_history h JOIN time_cards c ON c.id=h.card JOIN locations l ON l.id=c.location
        WHERE c.location IN ({marks})
          AND h.action IN ('in','out','break_paid','break_unpaid','break_end','transfer','transfer_in')
        ) WHERE recency=1""", tuple(allowed))}
    roster = [{**worker, **live_map.get(worker["worker"], last_punches.get(worker["worker"], {"last_punch": None})),
               "status": ("on_break" if live_map[worker["worker"]]["on_break"] else "working")
               if worker["worker"] in live_map else "off"}
              for worker in workers]
    worker = filters.get("worker")
    relationship = filters.get("relationship")
    if worker is not None:
        tc.integer(worker, "worker")
    if relationship not in (None, "", "employee", "contractor"):
        raise tc.TimeError("Choose a worker type.")
    worker_types = {item['worker']: item['relationship'] for item in workers}
    def matches(item):
        kind = worker_types.get(item['worker']) if weekly else item.get('relationship')
        return (not worker or item["worker"] == worker) and (not relationship or kind == relationship)
    related = {item["worker"] for item in workers if matches(item) and item["active"] and item["enabled"]
               and (sid is None or item["schedule"] == sid)}
    cards = [card_view(db, item, now, start, end, clip=weekly) for item in cards if matches(item)]
    pins = {}
    for card in cards:
        card["locked"] = tc.closed_overlap(db, tc.get_schedule(db, card["schedule"]),
                                           card["started"], card["ended"] or now + 1)
        if user.admin:
            card["punch_locations"] = timeclock_location.review_stamps(pos, db, card, pins)
    if weekly:
        related.update(item['worker'] for item in cards)
    reviews = filters.get("review")
    if reviews == "pending":
        cards = [item for item in cards if not item["is_approved"]]
    elif reviews == "approved":
        cards = [item for item in cards if item["is_approved"]]
    elif reviews == "issues":
        cards = [item for item in cards if item["issues"]]
    period_status = None
    if period and user.admin:
        period_start, period_end = tc.period_times(period, schedule)
        period_cards = cards_for_period(db, sid, period_start, period_end)
        pending = pending_corrections(db, sid, period_start, period_end)
        period_workers = {item["worker"]: item["name"] for item in period_cards}
        overdue = {item["worker"] for item in period_cards if item["ended"] is None or item["revision"] != item["approved"]}
        period_status = {"approved": sorted(name for worker, name in period_workers.items() if worker not in overdue),
                         "unresolved": sorted(period_workers[worker] for worker in overdue), "pending_corrections": pending,
                         "missing_rates": sorted(missing_rates(db, period_cards, schedule, period_start, period_end)),
                         "workweek_crosses_period": tc.workweek(schedule, period_end - 1) == tc.workweek(schedule, period_end)}
    for item in roster + corrections:
        item["display_zone"] = staff.location_time_zone(db, item["location"]) if item.get("location") else display_zone
    grid = timeclock_grid.grids(cards, first.isoformat(), last.isoformat(), tz, now, start, end,
                               [item for item in workers if item["worker"] in related])
    comparison = timeclock_review.summaries(db, [item for item in workers if item['worker'] in related],
        first.isoformat(), last.isoformat(), tz, now, locations=allowed, schedule=sid) if weekly else []
    links = timeclock_review.week_links(first, today)
    return {"now": now, "zone": tz, "display_zone": display_zone, "locale": schedule["locale"] if schedule else None,
            "weekly_grid": timeclock_grid.render(grid, comparison if weekly else None, edit=weekly and user.admin),
            "week_grid": grid[0] if weekly else None,
            "week_totals": comparison,
            "comparison_html": timeclock_review.render(comparison, first.isoformat(), last.isoformat(), scoped=True) if weekly else '',
            "current_week": links["current"],
            "today": today_text,
            "previous_week": links["previous"], "next_week": links["next"],
            "location": selection, "locations": locations, "workers": workers,
            "schedules": schedules, "schedule": sid, "periods": periods, "period": period,
            "from": first.isoformat(), "through": last.isoformat(), "previews": suggestions,
            "live": [item for item in roster if item["worker"] in related], "cards": cards,
            "corrections": [item for item in corrections if matches(item) and (sid is None or item["schedule"] == sid)
                            and item["started"] < end and item["ended"] > start],
            "can_manage": user.admin, "period_status": period_status}


def save_profile(db, data, actor, now):
    worker = tc.integer(data.get("worker"), "worker")
    account = tc.row(db, "SELECT id FROM staff_accounts WHERE id=?", (worker,))
    if not account:
        raise tc.TimeError("Staff account not found.", 404)
    relationship, basis = data.get("relationship"), data.get("basis")
    if relationship not in ("employee", "contractor") or basis not in (
            ("hourly", "salary") if relationship == "employee" else ("hourly", "flat")):
        raise tc.TimeError("Choose a pay basis for this worker type.")
    enabled = data.get("enabled")
    if type(enabled) is not bool:
        raise tc.TimeError("Choose whether the worker can use the clock.")
    schedule = tc.get_schedule(db, tc.integer(data.get("schedule"), "pay schedule"))
    old = tc.row(db, "SELECT * FROM time_profiles WHERE worker=?", (worker,))
    new = {"worker": worker, "relationship": relationship, "basis": basis, "enabled": enabled, "schedule": schedule["id"]}
    changes = {key: new[key] for key in ("relationship", "basis", "schedule")}
    effective_day = data.get("effective_day")
    effective = tc.midnight(tc.day(effective_day), schedule["zone"]) if effective_day else now
    if effective_day and (old is None or effective <= now):
        raise tc.TimeError("Choose a future effective date for an existing worker profile.")
    if not effective_day and open_card(db, worker) and (any(profile(db, worker, now)[k] != v for k, v in changes.items())):
        raise tc.TimeError("Close the worker's active shift before changing this profile.", 409)
    if old:
        db.execute("UPDATE time_profiles SET enabled=? WHERE worker=?", (enabled, worker))
        if effective_day or any(profile(db, worker, now)[k] != v for k, v in changes.items()):
            db.execute("""INSERT INTO time_profile_terms(worker,effective,relationship,basis,schedule) VALUES(?,?,?,?,?)
                ON CONFLICT(worker,effective) DO UPDATE SET relationship=excluded.relationship,basis=excluded.basis,schedule=excluded.schedule""",
                       (worker, effective, relationship, basis, schedule["id"]))
        tc.history(db, actor, "worker_profile", now, before=old, after={**new, "effective": effective})
        return {**new, "effective": effective}
    db.execute("""INSERT INTO time_profiles(worker,relationship,basis,enabled,schedule) VALUES(:worker,:relationship,:basis,:enabled,:schedule)
                  ON CONFLICT(worker) DO UPDATE SET relationship=excluded.relationship,basis=excluded.basis,
                  enabled=excluded.enabled,schedule=excluded.schedule""", new)
    tc.history(db, actor, "worker_profile", now, before=old, after=new)
    return new


def save_rate(db, data, actor, now):
    worker = tc.integer(data.get("worker"), "worker")
    start = tc.day(data.get("starts"))
    current_schedule = tc.get_schedule(db, profile(db, worker)["schedule"])
    p = profile(db, worker, tc.midnight(start, current_schedule["zone"]))
    currency = tc.get_schedule(db, p["schedule"])["currency"]
    unit = data.get("unit")
    if not isinstance(unit, str) or not tc.allow_rate_unit(p["basis"], unit):
        raise tc.TimeError("Choose a rate unit for this pay basis.")
    amount = tc.exact_amount(data.get("amount"))
    job = tc.plain(data.get("job", ""), "job", optional=True)
    if job:
        job = allowed_job(db, p, job)
    if unit == "job" and not job:
        raise tc.TimeError("Choose the job this flat rate covers.")
    location = data.get("location")
    if location is not None:
        tc.integer(location, "location")
        if location not in {branch["id"] for branch in worker_locations(db, worker)}:
            raise tc.TimeError("Choose a location assigned to this worker.")
    end = tc.day(data["ends"]) if data.get("ends") else None
    if end and end < start:
        raise tc.TimeError("The last effective date must follow the start date.")
    existing = tc.rows(db, """SELECT * FROM time_rates WHERE worker=? AND location IS ? AND job=? AND currency=?
        AND starts<=? AND (ends IS NULL OR ends>=?)""", (worker, location, job, currency, end.isoformat() if end else "2199-12-31", start.isoformat()))
    if existing:
        current = existing[0]
        if (len(existing) != 1 or data.get("supersede") is not True or current["ends"] is not None
                or current["starts"] > start.isoformat()):
            raise tc.TimeError("These dates overlap a rate at the same scope.", 409)
        if current["starts"] == start.isoformat():
            if unit != "hour" or current["unit"] != unit or end is not None:
                raise tc.TimeError("These dates overlap a rate at the same scope.", 409)
            if db.execute(f"""SELECT 1 FROM time_periods p WHERE p.schedule=? AND p.end_day>=?
                    AND {tc.PERIOD_LOCKED} LIMIT 1""", (p["schedule"], start.isoformat())).fetchone():
                raise tc.TimeError("Choose a new rate date after the locked pay period.", 409)
            db.execute("UPDATE time_rates SET amount=? WHERE id=?", (amount, current["id"]))
            tc.history(db, actor, "rate_corrected", now, before=current, after={**current, "amount": amount})
            return {"id": current["id"]}
        db.execute("UPDATE time_rates SET ends=? WHERE id=?", ((start - timedelta(days=1)).isoformat(), current["id"]))
        tc.history(db, actor, "rate_ended", now, before=current, after={"id": current["id"], "ends": (start - timedelta(days=1)).isoformat()})
    rid = db.execute("""INSERT INTO time_rates(worker,location,job,unit,amount,currency,starts,ends) VALUES(?,?,?,?,?,?,?,?)""",
                     (worker, location, job, unit, amount, currency, start.isoformat(), end.isoformat() if end else None)).lastrowid
    tc.history(db, actor, "rate_added", now, after=tc.row(db, "SELECT * FROM time_rates WHERE id=?", (rid,)))
    return {"id": rid}


def period_for(db, pid):
    result = tc.row(db, "SELECT * FROM time_periods WHERE id=?", (tc.integer(pid, "pay period"),))
    if not result:
        raise tc.TimeError("Pay period not found.", 404)
    return result, tc.get_schedule(db, result["schedule"])


def save_period(db, data, actor, now):
    schedule = tc.get_schedule(db, tc.integer(data.get("schedule"), "pay schedule"))
    start, end = tc.day(data.get("start_day")), tc.day(data.get("end_day"))
    if not 0 <= (end - start).days <= 366:
        raise tc.TimeError("Enter a pay period of up to one year.")
    bounds = tc.period_bounds(schedule, start)
    if bounds and bounds != (start, end + timedelta(days=1)):
        raise tc.TimeError("Choose boundaries that match this schedule.")
    payday = tc.day(data["pay_day"]).isoformat() if data.get("pay_day") else None
    pid = data.get("id")
    old = None
    if pid is not None:
        old, old_schedule = period_for(db, pid)
        if (tc.closed_overlap(db, old_schedule, *tc.period_times(old, old_schedule))
                or old_schedule["id"] != schedule["id"] or (old["start_day"], old["end_day"]) != (start.isoformat(), end.isoformat())):
            raise tc.TimeError("Only the payday of an open period can be changed.", 409)
        db.execute("UPDATE time_periods SET pay_day=? WHERE id=?", (payday, pid))
    else:
        if db.execute("""SELECT 1 FROM time_periods WHERE schedule=? AND start_day<=? AND end_day>=?""",
                      (schedule["id"], end.isoformat(), start.isoformat())).fetchone():
            raise tc.TimeError("This schedule already has a period covering those dates.", 409)
        pid = db.execute("INSERT INTO time_periods(schedule,start_day,end_day,pay_day) VALUES(?,?,?,?)",
                         (schedule["id"], start.isoformat(), end.isoformat(), payday)).lastrowid
    tc.history(db, actor, "pay_period_saved", now, before=old, after=period_for(db, pid)[0])
    return {"id": pid}


def cards_for_period(db, schedule_id, start, end):
    return tc.rows(db, """SELECT c.*,a.name,l.name AS location_name FROM time_cards c
        JOIN staff_accounts a ON a.id=c.worker JOIN locations l ON l.id=c.location
        WHERE c.schedule=? AND c.started<? AND (c.ended IS NULL OR c.ended>?)
        ORDER BY c.started,c.id""", (schedule_id, end, start))


def pending_corrections(db, schedule_id, start, end):
    return db.execute("""SELECT count(*) FROM time_corrections WHERE schedule=?
        AND status='pending' AND started<? AND ended>?""", (schedule_id, end, start)).fetchone()[0]


def missing_rates(db, cards, schedule, start, end):
    missing = set()
    for card in cards:
        rates = tc.rows(db, "SELECT * FROM time_rates WHERE worker=?", (card["worker"],))
        completed = {**card, "ended": card["ended"] if card["ended"] is not None else end}
        for local_day, *_ in tc.segments(completed, tc.card_breaks(db, card["id"]), schedule, start, end):
            if tc.rate_at(rates, card, local_day, schedule["currency"]) is None:
                missing.add(card["name"])
    return missing


def close_period(db, user, data, now):
    p, schedule = period_for(db, data.get("id"))
    if p["closed"] is not None:
        return {"id": p["id"]}
    # Keep legacy hours-only exports for shops that have never set up payroll.
    if db.execute("""SELECT 1 FROM payroll_runs r JOIN time_periods p ON p.id=r.period WHERE p.schedule=?
            UNION ALL SELECT 1 FROM payroll_settings WHERE schedule=?
            UNION ALL SELECT 1 FROM payroll_workers w JOIN time_profiles t ON t.worker=w.worker
            WHERE t.schedule=? LIMIT 1""", (schedule["id"],) * 3).fetchone():
        raise tc.TimeError("Use Process payroll to finish this pay period.", 409)
    start, end = tc.period_times(p, schedule)
    if end > now:
        raise tc.TimeError("Wait until the pay period has ended before closing it.", 409)
    cards = cards_for_period(db, schedule["id"], start, end)
    if any(card["ended"] is None or card["approved"] != card["revision"] or tc.card_issues(db, card, now) for card in cards):
        raise tc.TimeError("Resolve open shifts, corrections, and unapproved timecards before closing.", 409)
    if pending_corrections(db, schedule["id"], start, end):
        raise tc.TimeError("Review pending time entries before closing.", 409)
    missing = missing_rates(db, cards, schedule, start, end)
    if missing and data.get("confirm_missing_rates") is not True:
        raise tc.TimeError("Missing rates for " + ", ".join(sorted(missing)) + ". Confirm an hours-only export for those workers.", 409)
    for kind in ("employees", "contractors"):
        payload = tc.export_csv(db, cards, schedule, start, end, contractor=kind == "contractors")
        db.execute("INSERT INTO time_exports(period,actor,generated,kind,payload) VALUES(?,?,?,?,?)",
                   (p["id"], user.id, now, kind, payload))
    db.execute("UPDATE time_periods SET closed=? WHERE id=?", (now, p["id"]))
    tc.history(db, user.id, "pay_period_closed", now, before=p, after=period_for(db, p["id"])[0],
               reason="Missing rates: " + ", ".join(sorted(missing)) if missing else "")
    return {"id": p["id"], "missing_rates": sorted(missing)}


def schedule_for_day(db, worker, schedule, requested, now):
    tomorrow = requested + timedelta(days=1)
    focus = min(now, tc.midnight(tomorrow, schedule["zone"]) - 1)
    historical = profile(db, worker, focus)
    schedule = tc.get_schedule(db, historical["schedule"])
    return schedule, min(now, tc.midnight(tomorrow, schedule["zone"]) - 1)


def terminal_week(db, worker, schedule, now, *, selected=None, compact=False):
    """Only the verified worker's hours belong on a shared terminal."""
    if selected is not None:
        schedule, _ = schedule_for_day(db, worker["worker"], schedule, selected, now)
    zone = schedule["zone"]
    today = tc.local_time(now, zone).date()
    first = timeclock_review.monday(selected or today)
    if first > timeclock_review.monday(today):
        raise tc.TimeError("Choose the current week or an earlier week.")
    last = first + timedelta(days=6)
    dates = {"start_day": first.isoformat(), "end_day": last.isoformat(),
             **timeclock_review.week_links(first, today)}
    start = tc.midnight(first, zone)
    end = tc.midnight(last + timedelta(days=1), zone)
    cards = sheet.timecards(db, worker["worker"], start, end)
    for card in cards:
        card["breaks"] = tc.card_breaks(db, card["id"])
    args = first.isoformat(), last.isoformat(), zone, now
    grid = timeclock_grid.grids(cards, *args, start, end, [worker])
    if compact:
        week = grid[0]
        row = week["rows"][0]
        return {"week": {**dates, "worked": row["worked"], "paid": row["paid"], "zone": zone, "days": [
            {"label": day["label"], "worked": cell["worked"], "paid": cell["paid"]}
            for day, cell in zip(week["days"], row["cells"])]}}
    totals = timeclock_review.summaries(db, [worker], *args)
    return {"week": dates, "weekly_grid": timeclock_grid.render(grid, totals, employee=True)}


def my_time(db, user, now, query):
    p = profile(db, user.id)
    locations = worker_locations(db, user.id)
    if not locations or not p["enabled"]:
        raise tc.TimeError("Timeclock access is unavailable for this worker.", 403)
    active = user.location if user.location in {loc["id"] for loc in locations} else locations[0]["id"]
    schedule = tc.get_schedule(db, p["schedule"])
    focus = now
    mode = query.get("view", "week")
    if mode not in ("week", "period"):
        raise tc.TimeError("Choose a week or pay-period view.")
    if selected := query.get("date") or query.get("week"):
        schedule, focus = schedule_for_day(db, user.id, schedule, tc.day(selected), now)
    first = timeclock_review.monday(tc.local_time(focus, schedule['zone']).date())
    next_week = first + timedelta(days=7)
    start, end = tc.midnight(first, schedule['zone']), tc.midnight(next_week, schedule['zone'])
    last = tc.local_time(end - 1, schedule["zone"]).date()
    cards = [card_view(db, c, now, start, end, clip=True)
             for c in sheet.timecards(db, user.id, start, min(end, now))]
    periods = sheet.periods_for_week(db, schedule, first, last)
    if query.get("period"):
        period = next((item for item in periods if item["start_day"] == query["period"]), None)
        if period is None:
            raise tc.TimeError("Choose a pay period shown for this week.")
    else:
        date = tc.local_time(focus, schedule["zone"]).date().isoformat()
        period = next((item for item in periods if item["start_day"] <= date <= item["end_day"]),
                      periods[0] if periods and mode == "week" else None)
    pay_period = None
    if period:
        at = min(now, tc.period_times(period, schedule)[1] - 1)
        pay_period = sheet.period_summary(db, profile(db, user.id, at), schedule, period, now, active)
    today = tc.local_time(now, schedule["zone"]).date()
    week = {"start_day": first.isoformat(), "end_day": last.isoformat(),
            "cutoff": None, **timeclock_review.week_links(first, today),
            **{key: sum(card[key] for card in cards) for key in ("worked", "paid", "paid_break", "unpaid_break")}}
    selected_range = week
    comparison = timeclock_review.summaries(db,
        [{'worker': user.id, 'name': p['name'], 'schedule': schedule['id']}],
        first.isoformat(), last.isoformat(), schedule['zone'], now)
    if mode == "period":
        earliest = db.execute("""SELECT min(started) FROM
            (SELECT started FROM time_cards WHERE worker=? UNION ALL SELECT started FROM time_corrections WHERE worker=?)""",
                              (user.id, user.id)).fetchone()[0]
        day = tc.local_time(focus, schedule["zone"]).date()
        if period:
            start, end = tc.period_times(period, schedule)
            cards = [card_view(db, card, now, start, end, clip=True)
                     for card in sheet.timecards(db, user.id, start, min(end, now), schedule["id"])]
            selected_range = pay_period.copy()
        else:
            start, end = tc.midnight(day, schedule["zone"]), tc.midnight(day + timedelta(days=1), schedule["zone"])
            cards = []
            selected_range = {"start_day": day.isoformat(), "end_day": day.isoformat(), "paid": 0, "worked": 0}
        previous = tc.day(selected_range["start_day"]) - timedelta(days=1)
        following = tc.day(selected_range["end_day"]) + timedelta(days=1)
        if schedule["frequency"] == "custom":
            older = tc.row(db, "SELECT end_day FROM time_periods WHERE schedule=? AND end_day<=? ORDER BY end_day DESC LIMIT 1",
                           (schedule["id"], previous.isoformat()))
            newer = tc.row(db, """SELECT start_day FROM time_periods WHERE schedule=? AND start_day>=? AND start_day<=?
                                  ORDER BY start_day LIMIT 1""", (schedule["id"], following.isoformat(), today.isoformat()))
            previous = tc.day(older["end_day"]) if older else previous
            following = tc.day(newer["start_day"]) if newer else following
        selected_range.update(previous=previous.isoformat() if earliest is not None and earliest < start else None,
                              next=following.isoformat() if following <= today else None)
    for card in cards:
        own_schedule = tc.get_schedule(db, card["schedule"])
        card["locked"] = tc.closed_overlap(db, own_schedule, card["started"], card["ended"] or now + 1)
    page_text = query.get("corrections_page", "1")
    if not page_text.isascii() or not page_text.isdecimal() or len(page_text) > 7:
        raise tc.TimeError("Choose a valid correction page.")
    page = tc.integer(int(page_text), "correction page", 1, 1_000_000)
    corrections = tc.rows(db, """SELECT r.id,r.card,r.location,r.started,r.ended,r.reason,r.status,r.review_note,r.reviewed_at
        FROM time_corrections r LEFT JOIN time_cards c ON c.id=r.card
        WHERE r.worker=? AND (r.started<?2 AND r.ended>?3 OR c.started<?2 AND coalesce(c.ended,?2)>?3)
          AND (?4 IS NULL OR r.schedule=?4)
        ORDER BY r.started DESC,r.id DESC LIMIT 26 OFFSET ?5""",
                          (user.id, end, start, schedule["id"] if mode == "period" else None, (page - 1) * 25))
    for item in corrections:
        item["display_zone"] = staff.location_time_zone(db, item.pop("location"))
    grid_first = timeclock_review.monday(tc.local_time(start, schedule['zone']).date()).isoformat()
    grid_last = (timeclock_review.monday(tc.local_time(end - 1, schedule['zone']).date()) + timedelta(days=6)).isoformat()
    grid = timeclock_grid.grids(cards, grid_first, grid_last, schedule["zone"], now, start, end,
                               [{"worker": user.id, "name": p["name"]}])
    return {"worker": p["name"], "relationship": p["relationship"], "locations": locations, "active": active,
            "weekly_grid": timeclock_grid.render(grid, comparison if mode == "week" else None, employee=mode == "week"),
            "week_totals": comparison,
            "comparison_html": timeclock_review.render(comparison, first.isoformat(), last.isoformat()),
            "display_zone": staff.location_time_zone(db, active),
            "now": now, "zone": schedule["zone"], "locale": schedule["locale"], "schedule": schedule["id"],
            "week": week, "range": selected_range, "view": mode,
            "periods": periods, "pay_period": pay_period,
            **status(db, user.id, active, allow_transfer=True),
            "jobs": tc.rows(db, "SELECT name FROM time_jobs WHERE worker=? AND active ORDER BY name", (user.id,)),
            "cards": cards,
            "corrections": corrections[:25], "corrections_page": page, "more_corrections": len(corrections) > 25}



def review_correction(db, user, data, now):
    rid = tc.integer(data.get("id"), "correction")
    request = tc.row(db, "SELECT * FROM time_corrections WHERE id=?", (rid,))
    if request is None:
        raise tc.TimeError("Correction not found.", 404)
    review_location(db, user, request["location"])
    if request["status"] not in ("pending", "payroll_review"):
        raise tc.TimeError("This correction has already been reviewed.", 409)
    approve = data.get("approve")
    if type(approve) is not bool:
        raise tc.TimeError("Choose whether to apply or return the correction.")
    note = tc.plain(data.get("note", ""), "review note", 500, optional=approve)
    closed_request = request["status"] == "payroll_review"
    if closed_request and not note:
        raise tc.TimeError("Record how this payroll discrepancy will be resolved.")
    if approve and not closed_request:
        card = get_card(db, request["card"]) if request["card"] else None
        if card and card["revision"] != request["revision"]:
            raise tc.TimeError("This request refers to an earlier timecard revision. Return it for review.", 409)
        apply_correction(db, user.id, request["worker"], request["location"],
                         (request["started"], request["ended"], request["job"], request["invoice"], request["reason"],
                          json.loads(request["breaks"])), now, card)
    outcome = ("payroll_acknowledged" if closed_request else "applied") if approve else "returned"
    db.execute("UPDATE time_corrections SET status=?,review_note=?,reviewed_by=?,reviewed_at=? WHERE id=?",
               (outcome, note, user.id, now, rid))
    tc.history(db, user.id, "correction_" + outcome, now, card=request["card"], after={"request": rid}, reason=note)
    return {"id": rid, "status": outcome}


def mobile_account(db, worker):
    """An explicit app password takes precedence over a permanent staff password."""
    return tc.row(db, """SELECT a.id, c.worker IS NOT NULL AS app_configured,
        coalesce(c.password_hash, CASE WHEN NOT a.must_change_password THEN a.password_hash END) AS password_hash
        FROM staff_accounts a JOIN time_profiles p ON p.worker=a.id
        LEFT JOIN time_app_credentials c ON c.worker=a.id
        WHERE a.id=? AND a.active AND p.enabled""", (worker,))


def check_authorization(db, auth, now, *, mobile):
    if auth["result"] or auth["expires"] <= now:
        raise tc.TimeError("Timeclock authorization expired. Verify your credentials again.", 403)
    account = (mobile_account(db, auth["worker"]) if mobile else
               tc.row(db, "SELECT password_hash FROM staff_accounts WHERE id=?", (auth["worker"],)))
    if not account or not account["password_hash"] or staff.digest(account["password_hash"]) != auth["credential"]:
        raise tc.TimeError("Worker credentials changed. Verify again.", 403)


def authorized_week(db, auth, data, now, *, mobile=False):
    """Read the verified worker's week without redeeming or renewing the punch."""
    check_authorization(db, auth, now, mobile=mobile)
    worker = worker_at(db, auth["worker"], auth["location"], mobile=mobile)
    schedule = tc.get_schedule(db, worker["schedule"])
    result = terminal_week(db, worker, schedule, now, selected=tc.day(data.get("week")), compact=mobile)
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


def redeem_punch(db, auth, data, now, host, *, mobile=False):
    location = tc.integer(data.get("location"), "location") if mobile else auth["location"]
    request_key = tc.plain(data.get("request_key"), "punch request", 100)
    fields = [data.get("action"), data.get("job", ""), data.get("invoice", "")]
    if mobile:
        fields.append(location)
        if data.get("action") in ("in", "out"):
            fields.append(data.get("gps"))
    fingerprint = staff.digest(json.dumps(fields, sort_keys=True))
    if (auth["result"] and auth["expires"] + 300 > now and auth["request_key"] == request_key
            and auth["fingerprint"] == fingerprint):
        return json.loads(auth["result"])
    check_authorization(db, auth, now, mobile=mobile)
    result = punch(db, auth["worker"], location, data, now, host=host, mobile=mobile)
    # The shift, location and replay receipt commit or roll back together.
    if mobile and result["action"] in ("in", "out"):
        timeclock_location.record(db, result["card"], result["action"], data.get("gps"), now, bool(host.get("sample")))
    db.execute("UPDATE time_challenges SET request_key=?,fingerprint=?,result=? WHERE digest=?",
               (request_key, fingerprint, json.dumps(result), auth["digest"]))
    return result


def install(pos):
    if __package__:
        from . import payroll, mobile_timeclock
    else:
        import payroll, mobile_timeclock
    payroll.install(pos)
    mobile_timeclock.install(pos)

    @pos.app.api_route("/api/timeclock/{operation}", methods=["GET", "POST"])
    async def timeclock_request(operation: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        data = await json_object(request, 32768) if request.method == "POST" else dict(request.query_params)
        user = staff.CURRENT.get()
        token = request.cookies[pos.COOKIE]
        try:
            return await run_in_threadpool(dispatch, pos, operation, request.method, data, user, token,
                                           request.client.host if request.client else "unknown")
        except tc.TimeError as exc:
            return JSONResponse({"error": str(exc)}, exc.status)


def dispatch(pos, operation, method, data, user, token, client):
    if method == "POST" and operation in ("manual", "review", "employee", "remove_employee") and not user.admin:
        raise tc.TimeError("Only an administrator can manage employees or correct time.", 403)
    if (getattr(pos, "LIVE_DEMO", False) and operation in ("profile", "employee", "remove_employee", "reset_app_password")
            and str(data.get("worker")) in {str(uid) for uid in pos.demo.RESERVED_IDS}):
        raise tc.TimeError("The public demo login profiles are reserved.", 403)
    now = int(time())
    host = staff.digest(token)
    if method == "GET":
        with transaction(pos, read_only=True) as db:
            if operation in ("mine", "print"):
                result = my_time(db, user, now, data)
                if operation == "mine":
                    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
                cards = None
                if data.get("scope") == "period" or result["view"] == "period":
                    period = result["pay_period"]
                    if not period:
                        raise tc.TimeError("This week has no pay period to print.")
                    schedule = tc.get_schedule(db, result["schedule"])
                    start, end = tc.period_times(period, schedule)
                    cards = [card_view(db, card, now, start, end, clip=True)
                             for card in sheet.timecards(db, user.id, start, min(end, now), schedule["id"])]
                return HTMLResponse(sheet.print_sheet(result, cards), headers={"Cache-Control": "private, no-store"})
            if operation in ("dashboard", "weekly", "weekly-print"):
                for key in ("schedule", "period", "worker", "location"):
                    if data.get(key) and data[key] != "all":
                        try:
                            data[key] = int(data[key])
                        except ValueError:
                            raise tc.TimeError(f"Choose a valid {key}.") from None
                    elif data.get(key) != "all":
                        data.pop(key, None)
                result = dashboard(pos, db, user, data, now, weekly=operation != 'dashboard')
                if operation == 'weekly-print':
                    return HTMLResponse(timeclock_review.printable(result), headers={"Cache-Control": "private, no-store"})
                return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
            if operation == "history":
                try:
                    card = get_card(db, int(data.get("card", "")))
                except ValueError as exc:
                    raise tc.TimeError("Choose a timecard.") from exc
                if card["worker"] != user.id:
                    review_location(db, user, card["location"])
                history = tc.rows(db, """SELECT h.*,a.name FROM time_history h JOIN staff_accounts a ON a.id=h.actor
                    WHERE h.card=? ORDER BY h.id DESC""", (card["id"],))
                if user.admin or card["worker"] == user.id:
                    stamps = (timeclock_location.review_stamps(pos, db, card, {}) if user.admin
                              else timeclock_location.stamps(db, card["id"]))
                    for event in history:
                        if event["action"] in stamps:
                            event["stamp"] = stamps[event["action"]]
                return JSONResponse(history, headers={"Cache-Control": "private, no-store"})
            if not user.admin:
                raise tc.TimeError("Timeclock administration is required.", 403)
            if operation == "settings":
                accounts = tc.rows(db, """SELECT a.id,a.name,a.username,a.active,a.company_role,a.must_change_password,
                        EXISTS(SELECT 1 FROM staff_locations sl WHERE sl.staff_id=a.id AND grant_name='timeclock_only') AS clock_only,
                        pw.overtime_eligible,
                        c.password_hash IS NOT NULL AS app_configured
                        FROM staff_accounts a LEFT JOIN time_app_credentials c ON c.worker=a.id
                        LEFT JOIN payroll_workers pw ON pw.worker=a.id ORDER BY a.name,a.id""")
                return {"staff": [{**account, "clock_locations": worker_locations(db, account["id"])} for account in accounts],
                        "reserved": sorted(pos.demo.RESERVED_IDS) if getattr(pos, "LIVE_DEMO", False) else [],
                        "locations": tc.rows(db, "SELECT id,name,active FROM locations ORDER BY name,id"),
                        "profiles": [{key: value for key, value in profile(db, worker, now).items()
                                      if key in ("worker", "enabled", "relationship", "basis", "schedule")}
                                     for worker, in db.execute("SELECT worker FROM time_profiles ORDER BY worker")],
                        "upcoming": tc.rows(db, "SELECT * FROM time_profile_terms WHERE effective>? ORDER BY effective,worker", (now,)),
                        "rates": tc.rows(db, "SELECT * FROM time_rates ORDER BY worker,starts DESC,id DESC"),
                        "break_policy": tc.break_policy(db), "can_set_break_policy": user.company_role == "owner",
                        "jobs": tc.rows(db, "SELECT * FROM time_jobs ORDER BY name,id"),
                        "schedules": tc.rows(db, "SELECT * FROM time_schedules ORDER BY name,id"),
                        "address_lookup": bool(timeclock_location.provider_key()) and not getattr(pos, "DEMO_MODE", False),
                        "branches": [{**loc, "address": timeclock_location.registered_address(pos, db, loc["id"]),
                                      **{key: value for key, value in staff.location_settings(db, loc["id"]).items()
                                         if key in ("timeclock_zone", "timeclock_jurisdiction", "timeclock_pin")}}
                                     for loc in tc.rows(db, "SELECT id,name FROM locations WHERE active ORDER BY name,id")]}
            if operation == "exports":
                try:
                    pid = int(data.get("period", ""))
                except ValueError:
                    raise tc.TimeError("Choose a pay period.") from None
                period_for(db, pid)
                return tc.rows(db, """SELECT e.id,e.kind,e.generated,a.name AS generated_by
                    FROM time_exports e JOIN staff_accounts a ON a.id=e.actor WHERE e.period=? ORDER BY e.id DESC""", (pid,))
            if operation == "download":
                try:
                    eid = int(data.get("export", ""))
                except ValueError:
                    raise tc.TimeError("Choose an export.") from None
                result = tc.row(db, "SELECT * FROM time_exports WHERE id=?", (eid,))
                if not result:
                    raise tc.TimeError("Export not found.", 404)
                filename = f"timeclock-{result['kind']}-{result['period']}-{eid}.csv"
                return Response(result["payload"], media_type="text/csv",
                                headers={"Content-Disposition": f'attachment; filename="{filename}"'})
    elif operation == "verify":
        own = data.get("self") is True
        if not own:
            with transaction(pos) as db:
                terminal(db, token, user)
                attempts = credentials_attempt(db, "host:" + host, now)
                ip_attempts = credentials_attempt(db, "ip:" + client, now)
            if attempts > MAX_ATTEMPTS or ip_attempts > 80:
                raise tc.TimeError("Too many attempts. Try again in five minutes.", 429)
            verified = pos.verify_staff_credentials(data.get("username"), data.get("password"))
            if not verified or verified["must_change_password"]:
                raise tc.TimeError("Could not verify worker credentials. Check the username or email and password.", 401)
        nonce = secrets.token_urlsafe(32)
        with transaction(pos) as db:
            current = terminal(db, token, user)
            if own:
                account = tc.row(db, "SELECT id,password_hash FROM staff_accounts WHERE id=?", (current.id,))
            else:
                account = staff.login_account(db, data.get("username"))
                if (not account or account["id"] != verified["id"] or account["must_change_password"]
                        or account["password_hash"] != verified["password_hash"]):
                    raise tc.TimeError("Worker credentials changed. Try again.", 401)
                db.execute("DELETE FROM time_attempts WHERE scope=?", ("host:" + host,))
                db.execute("UPDATE time_attempts SET attempts=attempts-1 WHERE scope=? AND attempts>0", ("ip:" + client,))
            p = worker_at(db, account["id"], current.location)
            db.execute("DELETE FROM time_challenges WHERE (expires+300)<=? OR (host=? AND result IS NULL)", (now, host))
            db.execute("""INSERT INTO time_challenges(digest,host,worker,location,register,credential,expires)
                VALUES(?,?,?,?,?,?,?)""", (staff.digest(nonce), host, p["worker"], current.location, current.register,
                                          staff.digest(account["password_hash"]), now + AUTH_SECONDS))
            settings = tc.get_schedule(db, p["schedule"])
            timezone_name, _ = work_context(db, settings, current.location)
            result = {"nonce": nonce, "expires_in": AUTH_SECONDS, "worker": p["name"], "relationship": p["relationship"],
                    "location": db.execute("SELECT name FROM locations WHERE id=?", (current.location,)).fetchone()[0],
                    "zone": timezone_name, "display_zone": staff.location_time_zone(db, current.location),
                    "locale": settings["locale"], **status(db, p["worker"], current.location),
                    **terminal_week(db, p, settings, now),
                    "last_punch": punch_receipt(db, p["worker"]),
                    "jobs": tc.rows(db, "SELECT name FROM time_jobs WHERE worker=? AND active ORDER BY name", (p["worker"],))}
            return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
    elif operation in ("punch", "cancel", "week"):
        nonce = tc.plain(data.get("nonce"), "timeclock authorization", 64)
        with transaction(pos, read_only=operation == "week") as db:
            current = terminal(db, token, user)
            hashed = staff.digest(nonce)
            auth = tc.row(db, "SELECT * FROM time_challenges WHERE digest=? AND host=?", (hashed, host))
            if operation == "cancel":
                db.execute("DELETE FROM time_challenges WHERE digest=? AND host=? AND result IS NULL", (hashed, host))
                return {"ok": True}
            if not auth or auth["location"] != current.location or auth["register"] != current.register:
                raise tc.TimeError("Verify your credentials at this terminal again.", 403)
            if operation == "week":
                return authorized_week(db, auth, data, now)
            return redeem_punch(db, auth, data, now, {"staff": user.id, "register": current.register})
    elif operation == "transfer":
        with transaction(pos) as db:
            location = tc.integer(data.get("location"), "location")
            running = open_card(db, user.id)
            if not running or running["location"] == location:
                raise tc.TimeError("Choose a different location for your open shift.", 409)
            worker_at(db, user.id, running["location"])
            return punch(db, user.id, location, {"action": "transfer"}, now, allow_transfer=True)
    elif operation in ("request", "manual"):
        with transaction(pos) as db:
            card = get_card(db, data["card"]) if data.get("card") is not None else None
            worker = user.id if operation == "request" else tc.integer(data.get("worker"), "worker")
            if card and card["worker"] != worker:
                raise tc.TimeError("This timecard belongs to a different worker.", 403)
            location = card["location"] if card else tc.integer(data.get("location"), "location")
            if operation == "request" and card and data.get("payroll_review") is True:
                terms = profile(db, worker)
                if not terms["enabled"] or not worker_locations(db, worker):
                    raise tc.TimeError("Timeclock access is unavailable for this worker.", 403)
            elif operation == "request":
                worker_at(db, worker, location)
            else:
                review_location(db, user, location)
                if not card and location not in {loc["id"] for loc in worker_locations(db, worker)}:
                    raise tc.TimeError("Choose a worker assigned to this location.")
            changes = correction_data(db, data, worker, location, now, card)
            if card and (type(data.get("revision")) is not int or card["revision"] != data["revision"]):
                raise tc.TimeError("This timecard changed. Open its latest revision.", 409)
            if operation == "manual":
                return {"card": apply_correction(db, user.id, worker, location, changes, now, card)}
            if card and db.execute("SELECT 1 FROM time_corrections WHERE card=? AND status IN ('pending','payroll_review')",
                                   (card["id"],)).fetchone():
                raise tc.TimeError("A correction is already awaiting review for this timecard.", 409)
            terms = card or profile(db, worker, changes[0])
            correction_schedule = tc.get_schedule(db, terms["schedule"])
            locked = tc.closed_overlap(db, correction_schedule, changes[0], changes[1]) or bool(
                card and tc.closed_overlap(db, correction_schedule, card["started"], card["ended"] or now + 1))
            if locked and data.get("payroll_review") is not True:
                raise tc.TimeError("This pay period is closed. Flag the discrepancy for payroll review.", 409)
            request_status = "payroll_review" if locked else "pending"
            rid = db.execute("""INSERT INTO time_corrections(card,worker,location,schedule,relationship,revision,
                started,ended,job,invoice,reason,breaks,submitted,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (card["id"] if card else None, worker, location, terms["schedule"], terms["relationship"],
                 card["revision"] if card else None, *changes[:-1], json.dumps(changes[-1]), now, request_status)).lastrowid
            return {"id": rid, "status": request_status}
    elif operation == "review":
        with transaction(pos) as db:
            return review_correction(db, user, data, now)
    elif operation == "approve":
        items = data.get("cards")
        if not isinstance(items, list) or not 1 <= len(items) <= 200 or not all(isinstance(item, dict) for item in items):
            raise tc.TimeError("Choose one or more timecards to approve.")
        with transaction(pos) as db:
            if not managing_locations(db, user):
                raise tc.TimeError("You do not have permission to approve time.", 403)
            approved, skipped = [], []
            for item in items:
                try:
                    approved.append(review_card(db, user, item, now))
                except tc.TimeError as exc:
                    skipped.append({"id": item.get("id"), "reason": str(exc)})
            return {"approved": approved, "skipped": skipped}
    elif operation == "pin":
        if not user.admin or getattr(pos, "DEMO_MODE", False) or getattr(pos, "LIVE_DEMO", False):
            raise tc.TimeError("Only an administrator in a live shop can set a clock location.", 403)
        with transaction(pos) as db:
            return timeclock_location.pin_shop(pos, db, user.id, data, now)
    elif operation in ("employee", "remove_employee"):
        if __package__:
            from . import timeclock_employees
        else:
            import timeclock_employees
        return timeclock_employees.manage(pos, user, operation, data, now)
    elif operation in ("reset_app_password", "schedule_preview", "schedule", "profile", "rate", "job", "branch", "break_policy", "period", "close", "reopen"):
        if not user.admin:
            raise tc.TimeError("Timeclock administration is required.", 403)
        if operation == "schedule_preview":
            return tc.previews(tc.schedule_values(data), data.get("anchor"), now)
        with transaction(pos) as db:
            return administration(db, user, operation, data, now)
    raise tc.TimeError("Timeclock operation not found.", 404)


def administration(db, user, operation, data, now):
    if operation == "reset_app_password":
        worker = tc.integer(data.get("worker"), "worker")
        db.execute("DELETE FROM time_app_credentials WHERE worker=?", (worker,))
        db.execute("DELETE FROM time_challenges WHERE worker=? AND (host LIKE 'mobile:%' OR host LIKE 'setup:%')", (worker,))
        tc.history(db, user.id, "clock_app_password_reset", now, after={"worker": worker})
        return {"ok": True}
    if operation == "break_policy":
        if user.company_role != "owner":
            raise tc.TimeError("Only the owner can change break options.", 403)
        if data.keys() != {"paid", "unpaid"} or any(type(value) is not bool for value in data.values()):
            raise tc.TimeError("Choose whether paid and unpaid breaks are enabled.")
        old = tc.break_policy(db)
        db.execute("""INSERT INTO time_break_policy(id,paid,unpaid) VALUES(1,?,?)
            ON CONFLICT(id) DO UPDATE SET paid=excluded.paid,unpaid=excluded.unpaid""", (data["paid"], data["unpaid"]))
        tc.history(db, user.id, "break_policy_saved", now, before=old, after=data)
        return data
    if operation == "schedule":
        values = tc.schedule_values(data)
        cols = ",".join(values)
        slots = ",".join("?" for _ in values)
        sid = db.execute(f"INSERT INTO time_schedules({cols}) VALUES({slots})", tuple(values.values())).lastrowid
        tc.history(db, user.id, "pay_schedule_added", now, after={**values, "id": sid})
        return {"id": sid}
    if operation == "profile":
        return save_profile(db, data, user.id, now)
    if operation == "rate":
        return save_rate(db, data, user.id, now)
    if operation == "job":
        worker = tc.integer(data.get("worker"), "worker")
        profile(db, worker)
        job = tc.plain(data.get("name"), "job or project")
        active = data.get("active", True)
        if type(active) is not bool:
            raise tc.TimeError("Choose whether the job is active.")
        db.execute("""INSERT INTO time_jobs(worker,name,active) VALUES(?,?,?)
                      ON CONFLICT(worker,name) DO UPDATE SET active=excluded.active""", (worker, job, active))
        tc.history(db, user.id, "job_saved", now, after={"worker": worker, "job": job, "active": active})
        return {"ok": True}
    if operation == "branch":
        location = tc.integer(data.get("location"), "location")
        if not db.execute("SELECT 1 FROM locations WHERE id=? AND active", (location,)).fetchone():
            raise tc.TimeError("Choose an active location.")
        old = staff.location_settings(db, location)
        settings = {**old, "timeclock_zone": tc.zone(data.get("zone")).key,
                    "timeclock_jurisdiction": tc.plain(data.get("jurisdiction"), "jurisdiction")}
        db.execute("UPDATE locations SET settings=? WHERE id=?", (json.dumps(settings), location))
        tc.history(db, user.id, "work_location_saved", now, after={"location": location, "zone": settings["timeclock_zone"],
                                                                  "jurisdiction": settings["timeclock_jurisdiction"]})
        return {"ok": True}
    if operation == "period":
        return save_period(db, data, user.id, now)
    if operation == "close":
        return close_period(db, user, data, now)
    period, _ = period_for(db, data.get("id"))
    reason = tc.plain(data.get("reason"), "reopening reason", 500)
    if db.execute("SELECT 1 FROM payroll_runs WHERE period=? AND status IN ('approved','submitted','paid','rejected','voided')",
                  (period["id"],)).fetchone():
        raise tc.TimeError("Use Payroll to return an approved run or record an adjustment.", 409)
    if period["closed"] is not None:
        db.execute("UPDATE time_periods SET closed=NULL WHERE id=?", (period["id"],))
        tc.history(db, user.id, "pay_period_reopened", now, before=period, after=period_for(db, period["id"])[0], reason=reason)
    return {"id": period["id"]}
