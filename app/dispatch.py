"""Location-scoped delivery lists. Orders remain authoritative for readiness and proof."""

from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
import json
import math
import re

from fastapi import Request
from starlette.concurrency import run_in_threadpool

SCHEMA = {
    "dispatch_notices": """CREATE TABLE IF NOT EXISTS dispatch_notices(
        id INTEGER PRIMARY KEY AUTOINCREMENT, route INTEGER NOT NULL REFERENCES dispatch_routes(id),
        driver INTEGER NOT NULL REFERENCES staff_accounts(id), message TEXT NOT NULL, created TEXT NOT NULL,
        acknowledged TEXT)""",
    "dispatch_windows": """CREATE TABLE IF NOT EXISTS dispatch_windows(
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id) ON DELETE CASCADE,
        day TEXT NOT NULL, earliest TEXT, deadline TEXT, service INTEGER NOT NULL)""",
    "dispatch_settings": """CREATE TABLE IF NOT EXISTS dispatch_settings(
        location INTEGER PRIMARY KEY REFERENCES locations(id), routes_only INTEGER NOT NULL DEFAULT 0)""",
    "dispatch_routes": """CREATE TABLE IF NOT EXISTS dispatch_routes(
        id INTEGER PRIMARY KEY AUTOINCREMENT, location INTEGER NOT NULL REFERENCES locations(id),
        day TEXT NOT NULL, name TEXT NOT NULL, state TEXT NOT NULL, driver INTEGER REFERENCES staff_accounts(id),
        revision INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL, started TEXT, finished TEXT)""",
    "dispatch_items": """CREATE TABLE IF NOT EXISTS dispatch_items(
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id) ON DELETE CASCADE,
        route INTEGER NOT NULL REFERENCES dispatch_routes(id), position INTEGER NOT NULL,
        fingerprint TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0)""",
    "dispatch_attempts": """CREATE TABLE IF NOT EXISTS dispatch_attempts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, route INTEGER NOT NULL REFERENCES dispatch_routes(id),
        entity_id INTEGER NOT NULL, driver INTEGER NOT NULL REFERENCES staff_accounts(id), at TEXT NOT NULL, reason TEXT NOT NULL)""",
}
READY = ("ready for delivery", "ready to go", "ready-to-go", "ready to deliver")
OUT = "out for delivery"


class Conflict(ValueError):
    pass


def check(ok, message="The list changed. Refresh and try again."):
    if not ok:
        raise Conflict(message)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def enabled(db, loc):
    return bool(
        db.execute("SELECT 1 FROM dispatch_settings WHERE location=? AND routes_only=1", (loc,)).fetchone()
    )


def membership(db, eid):
    return db.execute(
        """SELECT r.*,i.fingerprint,i.position FROM dispatch_items i
        JOIN dispatch_routes r ON r.id=i.route WHERE i.entity_id=? AND i.done=0""",
        (eid,),
    ).fetchone()


def tickets(db, pos, loc, day=None, eid=None):
    log = pos.delivery_log
    zone = pos.staff.location_time_zone(db, loc)
    db.create_function("route_day", 1, lambda raw: log.scheduled_delivery(raw, zone)[0])
    # Most archived dates are plain local ISO dates. Avoid parsing the entire
    # order archive in Python on every board refresh. Offset timestamps still
    # go through the fulfillment shop's time zone.
    schedule = """CASE WHEN delivery_date GLOB '????-??-??'
        OR delivery_date GLOB '????-??-?? 00:00:00' THEN substr(delivery_date,1,10)
        ELSE coalesce(route_day(delivery_date),route_day(delivery_date_disp)) END"""
    status = "lower(trim(" + pos.DELIVERY_STATUS_SQL + "))"
    if eid is not None:
        where, args = "entity_id=?", (eid,)
    else:
        # Today's tickets plus earlier ready and routed stops. Narrow the set
        # before resolving legacy dates and checking proof and removal state.
        where = f"""entity_id IN (
            SELECT entity_id FROM orders WHERE {log.DAY_KEY_SQL} IN (?, '') AND {schedule}=?
            UNION ALL
            SELECT entity_id FROM orders WHERE entity_id IN (
                SELECT entity_id FROM orders WHERE {status} IN (?,?,?,?,?)
                UNION ALL SELECT i.entity_id FROM dispatch_items i JOIN dispatch_routes r ON r.id=i.route
                    WHERE NOT i.done OR r.day=?
            ) AND ({schedule}<=? OR {schedule} IS NULL)
        )"""
        args = (day, day, *READY, OUT, day, day)
    rows = db.execute(
        f"""SELECT entity_id id,increment_id ticket,coalesce(selling_location_id,1) selling_store,shipping_name,recipient_text,
        recipient_lines,recipient_email,shipping_addr_raw address,delivery_instructions notes,
        delivery_date,delivery_date_disp,{schedule} day,{status} status,
        EXISTS(SELECT 1 FROM delivery_log_proof p WHERE p.entity_id=orders.entity_id)
          OR {log.PAPER_LINK} OR EXISTS(SELECT 1 FROM delivery_assignments a
            WHERE a.entity_id=orders.entity_id AND outcome='delivered') AS proof,
        (SELECT driver_id FROM delivery_assignments a WHERE a.entity_id=orders.entity_id) legacy_driver
        FROM orders WHERE coalesce(fulfillment_location_id,selling_location_id,1)=? AND NOT is_draft
        AND {pos.DELIVERY_TYPES_SQL} AND NOT {pos.fsn_orders.rejected_order()}
        AND NOT EXISTS(SELECT 1 FROM refunded_order_removals x WHERE x.entity_id=orders.entity_id)
        AND NOT EXISTS(SELECT 1 FROM order_removal_requests x WHERE x.entity_id=orders.entity_id AND x.state='pending')
        AND {where} ORDER BY entity_id""",
        (loc, *args),
    )
    windows = (
        {w["entity_id"]: w for w in db.execute("SELECT * FROM dispatch_windows WHERE entity_id=?", (eid,))}
        if eid is not None
        else {w["entity_id"]: w for w in db.execute("SELECT * FROM dispatch_windows WHERE day<=?", (day,))}
    )
    result = {}
    for raw in rows:
        row = dict(raw)
        if row["status"] in ("cancelled", "canceled", "void", "voided"):
            continue
        done = bool(row.pop("proof")) or row["status"] in ("taken/delivered", "delivered", "complete", "completed")
        if day and done and row["day"] != day:
            continue
        row["recipient"] = (
            " ".join(pos.print_contacts.identity_lines(row, "recipient")) or row["shipping_name"] or ""
        )
        for key in ("recipient_text", "recipient_lines", "recipient_email", "shipping_name"):
            row.pop(key)
        row["address"] = (row["address"] or "").strip()
        row["time"] = (
            log.scheduled_delivery(row.pop("delivery_date"), zone)[1]
            or log.scheduled_delivery(row.pop("delivery_date_disp"), zone)[1]
        )
        window = windows.get(row["id"])
        row.update(earliest=None, service=5)
        if window and window["day"] == row["day"]:
            row.update(
                earliest=window["earliest"],
                time=window["deadline"] or row["time"],
                service=window["service"],
            )
        row["done"] = done
        row["ready"] = not done and row["status"] in READY
        row["fingerprint"] = digest(
            [
                loc,
                row["day"],
                row["time"],
                row["address"],
                row["recipient"],
                row["notes"],
                row["earliest"],
                row["service"],
            ]
        )
        result[row["id"]] = row
    return result


def matches_stop(ticket, route, fingerprint):
    return bool(
        ticket
        and not ticket["done"]
        and ticket["day"] == route["day"]
        and ticket.get("fingerprint") == fingerprint
        and ticket["address"]
    )


def valid(ticket, route, fingerprint):
    return matches_stop(ticket, route, fingerprint) and (
        ticket["status"] == OUT if route["state"] == "started" else ticket["ready"]
    )


def driver_may_log_route(route, driver, routes_only):
    if route["state"] == "shared":
        return True
    if route["state"] in ("claimed", "started"):
        return route["driver"] == driver
    return not routes_only and route["driver"] is None and route["state"] in ("draft", "available")


def can_complete(db, pos, eid, driver):
    route = membership(db, eid)
    if route:
        return (
            driver_may_log_route(route, driver, enabled(db, route["location"]))
            and matches_stop(tickets(db, pos, route["location"], eid=eid).get(eid), route, route["fingerprint"])
        )
    row = db.execute(
        """SELECT coalesce(fulfillment_location_id,selling_location_id,1),a.driver_id FROM orders
        LEFT JOIN delivery_assignments a USING(entity_id) WHERE entity_id=?""",
        (eid,),
    ).fetchone()
    return bool(row and (not enabled(db, row[0]) or row[1] == driver))


def finish_empty(db, pos, rid, actor):
    if db.execute("SELECT state FROM dispatch_routes WHERE id=?", (rid,)).fetchone()[0] == "shared":
        return
    if not db.execute("SELECT 1 FROM dispatch_items WHERE route=? AND NOT done", (rid,)).fetchone():
        db.execute(
            "UPDATE dispatch_routes SET state='closed',finished=?,revision=revision+1 WHERE id=?",
            (pos.now_iso(), rid),
        )
        pos.audit(db, "dispatch_routes", rid, "state", None, "closed", actor=actor)


def completed(db, pos, eid, actor):
    route = membership(db, eid)
    if route:
        db.execute("UPDATE dispatch_items SET done=1 WHERE entity_id=?", (eid,))
        db.execute("UPDATE dispatch_routes SET revision=revision+1 WHERE id=?", (route["id"],))
        pos.audit(db, "dispatch_routes", route["id"], "delivered", None, eid, actor=actor)
        finish_empty(db, pos, route["id"], actor)


def board(db, pos, loc, day):
    rows = tickets(db, pos, loc, day)
    routes = {
        r["id"]: {**dict(r), "items": []}
        for r in db.execute(
            """SELECT r.*,a.name driver_name
        FROM dispatch_routes r LEFT JOIN staff_accounts a ON a.id=r.driver
        WHERE r.location=? AND (r.day=? OR (r.day<? AND r.state!='closed' AND (r.state!='shared' OR EXISTS
            (SELECT 1 FROM dispatch_items i WHERE i.route=r.id AND NOT i.done)))) ORDER BY r.id""",
            (loc, day, day),
        )
    }
    for item in db.execute(
        """SELECT i.*,r.day,r.location FROM dispatch_items i
            JOIN dispatch_routes r ON r.id=i.route WHERE r.location=? AND (r.day=? OR NOT i.done) ORDER BY position,entity_id""",
        (loc, day),
    ):
        eid = item["entity_id"]
        route = routes.get(item["route"])
        row = rows.get(eid)
        if row:
            row["route"] = item["route"]
            row["route_day"] = item["day"]
        if not route:
            continue
        if not row and item["done"]:
            continue
        if not row:
            row = {
                "id": eid,
                "ticket": str(eid),
                "address": "",
                "recipient": "Order changed or moved",
                "day": item["day"],
                "route": route["id"],
                "done": False,
            }
            rows[eid] = row
        # Production can finish a draft stop without invalidating its planned position.
        row["blocked"] = not item["done"] and (
            not matches_stop(row, route, item["fingerprint"])
            or (route["state"] != "shared" and (route["state"] == "started") != (row.get("status") == OUT))
        )
        route["items"].append(eid)
    attempts = [
        dict(x)
        for x in db.execute(
            """SELECT a.*,r.name FROM dispatch_attempts a
        JOIN dispatch_routes r ON r.id=a.route WHERE r.location=? AND r.day=? ORDER BY a.id DESC""",
            (loc, day),
        )
    ]
    notices = [
        dict(x)
        for x in db.execute(
            """SELECT n.*,a.name driver_name FROM dispatch_notices n
        JOIN dispatch_routes r ON r.id=n.route JOIN staff_accounts a ON a.id=n.driver
        WHERE r.location=? AND (r.day=? OR n.acknowledged IS NULL) ORDER BY n.id DESC""",
            (loc, day),
        )
    ]
    ordered = sorted(
        rows.values(), key=lambda x: (x["done"], x.get("day") or "", area(x["address"]), x["id"])
    )
    data = dict(
        day=day,
        location=loc,
        origin=pos.directions_origin(db, loc),
        drivers=[dict(r) for r in db.execute(
            """SELECT a.id,a.name FROM staff_accounts a JOIN staff_locations g ON a.id=g.staff_id
               WHERE a.active AND g.location_id=? AND g.grant_name='driver' ORDER BY a.name""", (loc,)
        )],
        strict=enabled(db, loc),
        rows=ordered,
        routes=list(routes.values()),
        attempts=attempts,
        notices=notices,
    )
    data["revision"] = digest(data)
    return data


def change_status(db, pos, eid, status, actor):
    old = db.execute("SELECT detail_status FROM orders WHERE entity_id=?", (eid,)).fetchone()
    db.execute(
        "UPDATE orders SET detail_status=?,updated_at=? WHERE entity_id=?", (status, pos.now_iso(), eid)
    )
    pos.audit(db, "orders", eid, "detail_status", old[0], status, actor=actor)
    pos.save_version(db, eid, actor, "status")


def notify(db, pos, route, message):
    if route["driver"]:
        db.execute(
            "INSERT INTO dispatch_notices(route,driver,message,created) VALUES(?,?,?,?)",
            (route["id"], route["driver"], message, pos.now_iso()),
        )


def transition(db, pos, route, action, driver, actor):
    rid, loc, state = route["id"], route["location"], route["state"]
    allowed = {
        "publish": ("draft",),
        "withdraw": ("available",),
        "claim": ("available",),
        "assign": ("draft", "available", "claimed"),
        "release": ("claimed",),
        "start": ("claimed",),
    }
    check(state in allowed.get(action, ()))
    items = db.execute(
        "SELECT * FROM dispatch_items WHERE route=? AND NOT done ORDER BY position", (rid,)
    ).fetchall()
    check(items)
    if action not in ("release", "withdraw"):
        for item in items:
            eid = item["entity_id"]
            ticket = tickets(db, pos, loc, eid=eid).get(eid)
            if ticket and not ticket["done"] and not ticket["ready"]:
                raise ValueError(f"Ticket {ticket['ticket']} is not ready. Finish it or move it to another draft.")
            check(
                valid(ticket, route, item["fingerprint"]),
                "A ticket changed. Return it to the master list and check it before dispatch.",
            )
    new = dict(
        publish="available",
        withdraw="draft",
        claim="claimed",
        assign="claimed",
        release="available",
        start="started",
    )[action]
    if new in ("claimed", "started"):
        check(
            type(driver) is int
            and db.execute(
                """SELECT 1 FROM staff_locations g JOIN staff_accounts a ON a.id=g.staff_id
            WHERE g.location_id=? AND g.staff_id=? AND g.grant_name='driver' AND a.active""",
                (loc, driver),
            ).fetchone(),
            "Choose an active driver at this shop.",
        )
        check(
            not db.execute(
                "SELECT 1 FROM dispatch_routes WHERE driver=? AND state IN ('claimed','started') AND id<>?",
                (driver, rid),
            ).fetchone(),
            "This driver already has a route. Finish or release it first.",
        )
    else:
        driver = None
    if route["driver"] and driver != route["driver"] and actor != f"staff:{route['driver']}:delivery-log":
        notify(db, pos, route, "Dispatch released you from " + route["name"] + ". Do not take this route.")
    if action == "start":
        for item in items:
            change_status(db, pos, item["entity_id"], "Out for Delivery", actor)
    db.execute(
        """UPDATE dispatch_routes SET state=?,driver=?,revision=revision+1,
        started=CASE WHEN ?='started' THEN ? ELSE started END WHERE id=?""",
        (new, driver, new, pos.now_iso(), rid),
    )
    pos.audit(db, "dispatch_routes", rid, action, (state, route["driver"]), (new, driver), actor=actor)


def remove_item(db, pos, route, eid, actor, reason=None):
    rid = route["id"]
    check(
        db.execute(
            "SELECT 1 FROM dispatch_items WHERE route=? AND entity_id=? AND NOT done", (rid, eid)
        ).fetchone()
    )
    ticket = tickets(db, pos, route["location"], eid=eid).get(eid)
    if not reason and route["driver"]:
        number = db.execute("SELECT increment_id FROM orders WHERE entity_id=?", (eid,)).fetchone()
        notify(
            db,
            pos,
            route,
            f"Dispatch removed ticket {number[0] if number else eid} from {route['name']}. Do not deliver it.",
        )
    if reason:
        check(route["state"] == "started" and ticket and not ticket["done"])
        db.execute(
            "INSERT INTO dispatch_attempts(route,entity_id,driver,at,reason) VALUES(?,?,?,?,?)",
            (rid, eid, route["driver"], pos.now_iso(), reason),
        )
    if ticket and not ticket["done"] and route["state"] == "started" and ticket["status"] == OUT:
        change_status(db, pos, eid, "Ready for Delivery", actor)
    db.execute("DELETE FROM dispatch_items WHERE entity_id=?", (eid,))
    db.execute("UPDATE dispatch_routes SET revision=revision+1 WHERE id=?", (rid,))
    pos.audit(db, "dispatch_routes", rid, "return", eid, reason or "returned to dispatch", actor=actor)
    finish_empty(db, pos, rid, actor)


def road_matrix(key, addresses):
    """Only sent on explicit request. No API keys, addresses or provider responses in logs."""
    points = [{"waypoint": {"address": address}} for address in addresses]
    conn = HTTPSConnection("routes.googleapis.com", timeout=10)
    try:
        conn.request(
            "POST",
            "/distanceMatrix/v2:computeRouteMatrix",
            json.dumps(
                {
                    "origins": points,
                    "destinations": points,
                    "travelMode": "DRIVE",
                    "routingPreference": "TRAFFIC_UNAWARE",
                }
            ),
            {
                "Content-Type": "application/json",
                "X-Goog-Api-Key": key,
                "X-Goog-FieldMask": "originIndex,destinationIndex,duration,distanceMeters,status,condition",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            return {}
        matrix = {}
        for x in json.loads(response.read(2000000)):
            if x.get("condition") != "ROUTE_EXISTS" or x.get("status", {}).get("code"):
                continue
            matrix[x.get("originIndex", 0), x.get("destinationIndex", 0)] = (
                float(x["duration"].removesuffix("s")) / 60,
                x.get("distanceMeters", 0),
            )
        return matrix
    except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError):
        return {}
    finally:
        conn.close()


def area(address):
    postal = re.search(r"\b\d{5}(?:-\d{4})?\b", address)
    parts = re.split(r"[,\n]+", address.lower())
    return (
        postal.group()[:5] if postal else "",
        tuple(reversed(parts[1:])),
        re.sub(r"^\s*\d+\s*", "", parts[0]),
        re.sub(r"^\d+", lambda m: m[0].zfill(12), parts[0]),
    )


def minutes(clock):
    return int(clock[:2]) * 60 + int(clock[3:])


def improve_runs(runs, evaluate):
    """Refine the initial routes using the same road matrix, including asymmetric trips."""
    costs = {}

    def score(candidate):
        for run in candidate:
            if run not in costs:
                costs[run] = evaluate(run)[:3]
        values = [costs[run] for run in candidate]
        durations = [v[1] for v in values]
        return (sum(v[0] for v in values), sum(durations) + 0.55 * max(durations), sum(v[2] for v in values))

    def alternatives(current):
        for i, run in enumerate(current):
            for a, stop in enumerate(run):
                for b in range(a + 2, len(run) + 1):
                    trial = current.copy()
                    trial[i] = run[:a] + run[a:b][::-1] + run[b:]
                    yield trial
                shorter = run[:a] + run[a+1:]
                for j, other in enumerate(current):
                    if i == j:
                        other = shorter
                    elif not shorter:
                        continue
                    for b in range(len(other) + 1):
                        trial = current.copy()
                        trial[i] = shorter
                        trial[j] = other[:b] + (stop,) + other[b:]
                        yield trial

    current = list(map(tuple, runs))
    for _ in range(24):
        best = min(alternatives(current), key=score, default=current)
        if score(best) >= score(current):
            break
        current = best
    return current


def suggest(pos, rows, count, origin, depart, use_roads, *, return_to_shop=True):
    check(type(count) is int and 1 <= count <= 30, "Choose 1 to 30 routes.")
    check(
        isinstance(depart, str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", depart),
        "Choose a departure time.",
    )
    groups = {}
    for row in rows:
        groups.setdefault(" ".join(row["address"].lower().split()), []).append(row)
    stops = [[]] + list(groups.values())
    addresses = [origin] + [group[0]["address"] for group in stops[1:]]
    matrix = {}
    if use_roads and origin and len(groups) <= 24:
        key = pos.google_api_key("routes")
        if key:
            matrix = road_matrix(key, addresses)
    remaining = set(range(1, len(stops)))
    roads = all((a, b) in matrix for a in range(len(stops)) for b in range(len(stops)) if a != b)
    note = (
        "Estimates include the return to the shop and time at each stop. Check deadlines and traffic."
        if roads
        else "Grouped by area without driving times. Check deadlines manually."
        if not use_roads
        else "Area grouping only. Check travel times manually. Road estimates need a shop address, Routes key and at most 24 distinct stops."
    )

    def deadline(i):
        return min((minutes(r["time"]) for r in stops[i] if r["time"]), default=9999)

    def evaluate(order):
        clock = minutes(depart)
        meters = 0
        last = 0
        late = []
        arrivals = []
        for i in order:
            duration, distance = matrix[last, i]
            meters += distance
            clock = max(
                clock + duration,
                max((minutes(r["earliest"]) for r in stops[i] if r["earliest"]), default=0),
            )
            arrivals.append(math.ceil(clock))
            late.extend(r["ticket"] for r in stops[i] if r["time"] and clock > minutes(r["time"]))
            clock += max(r["service"] for r in stops[i])
            last = i
        duration, distance = matrix[last, 0] if last and return_to_shop else (0, 0)
        return (len(late), clock + duration - minutes(depart), meters + distance, late, arrivals)

    runs = [[] for _ in range(min(count, len(groups)))]
    if roads:
        # Seed separate areas before inserting the remaining timed stops.
        seeds = []
        for run in runs:

            def seed_rank(i):
                separation = min(
                    (matrix[j, i][0] + matrix[i, j][0] for j in seeds), default=matrix[0, i][0]
                )
                return (-separation, deadline(i), i)

            seed = min(remaining, key=seed_rank)
            seeds.append(seed)
            remaining.remove(seed)
            run.append(seed)
        for i in sorted(remaining, key=lambda i: (deadline(i), -matrix[0, i][0], i)):
            costs = [evaluate(run) for run in runs]
            options = []
            for j, run in enumerate(runs):
                for k in range(len(run) + 1):
                    candidate = run[:k] + [i] + run[k:]
                    missed, duration, distance, _, _ = evaluate(candidate)
                    added = duration - costs[j][1]
                    longest = max([duration] + [c[1] for n, c in enumerate(costs) if n != j])
                    options.append((missed - costs[j][0], added + longest * 0.55, distance, j, candidate))
            *_, j, order = min(options)
            runs[j] = order
        runs = improve_runs(runs, evaluate)
    else:
        ordered = sorted(remaining, key=lambda i: (area(addresses[i]), i))
        for j in range(len(runs)):
            size = math.ceil(len(ordered) / (len(runs) - j))
            runs[j] = sorted(ordered[:size], key=deadline)
            ordered = ordered[size:]
    plans = []
    for run in runs:
        ids = [row["id"] for i in run for row in stops[i]]
        plan = dict(ids=ids, stops=len(run), late=[], minutes=None, miles=None, eta={})
        if roads:
            _, duration, meters, late, arrivals = evaluate(run)
            eta = {
                row["id"]: f"{m//60%24:02d}:{m%60:02d}" + (" next day" if m >= 1440 else "")
                for i, m in zip(run, arrivals)
                for row in stops[i]
            }
            plan.update(minutes=math.ceil(duration), miles=round(meters / 1609.344, 1), late=late, eta=eta)
        plans.append(plan)
    return dict(plans=plans, note=note)


def selected(data, ids):
    check(
        isinstance(ids, list) and ids and all(type(i) is int for i in ids) and len(set(ids)) == len(ids),
        "Select at least one ticket, without duplicates.",
    )
    lookup = {r["id"]: r for r in data["rows"]}
    rows = [lookup.get(i) for i in ids]
    check(
        all(
            r
            and r.get("day") == data["day"]
            and r.get("status") != OUT
            and r.get("address")
            and not r.get("blocked")
            and not r.get("done")
            for r in rows
        ),
        "Select pending deliveries for this date with an address.",
    )
    return rows


def manage(db, pos, data, body):
    action = body.get("action")
    loc, day = data["location"], data["day"]
    actor = pos.staff.actor()
    routes = {r["id"]: r for r in data["routes"]}
    rid = body.get("route")
    if action == "create_list":
        name = body.get("name")
        check(isinstance(name, str) and 0 < len(name.strip()) <= 70, "Enter a driver list name up to 70 characters.")
        name = name.strip()
        check(name.casefold() != "master delivery list" and
              all(r["day"] != day or r["name"].casefold() != name.casefold() for r in routes.values()),
              "Choose a different list name for this day.")
        list_id = db.execute(
            "INSERT INTO dispatch_routes(location,day,name,state,created) VALUES(?,?,?,'shared',?)",
            (loc, day, name, pos.now_iso()),
        ).lastrowid
        pos.audit(db, "dispatch_routes", list_id, "name", None, name, actor=actor)
        return
    if action == "move_to_list":
        eid = body.get("id")
        row = next((r for r in data["rows"] if r["id"] == eid), None)
        check(type(eid) is int and row and not row["done"] and row.get("day") == day)
        old = membership(db, eid)
        check(not old or (old["state"] == "shared" and old["location"] == loc and old["day"] == day))
        if rid is not None:
            check(type(rid) is int and rid in routes and routes[rid]["day"] == day and routes[rid]["state"] == "shared")
            check(row.get("address"), "Add a delivery address before assigning this ticket.")
        if old and old["id"] == rid:
            return
        if old:
            remove_item(db, pos, old, eid, actor)
        if rid is not None:
            db.execute(
                """INSERT INTO dispatch_items(entity_id,route,position,fingerprint,done)
                SELECT ?,?,coalesce(max(position),0)+1,?,0 FROM dispatch_items WHERE route=?""",
                (eid, rid, row["fingerprint"], rid),
            )
            db.execute("UPDATE dispatch_routes SET revision=revision+1 WHERE id=?", (rid,))
            pos.audit(db, "dispatch_routes", rid, "ticket", old["id"] if old else None, eid, actor=actor)
        return
    if action == "ready":
        check(pos.staff.CURRENT.get().allows("production", loc), "Production access is required.")
        eid = body.get("id")
        row = next((r for r in data["rows"] if r["id"] == eid), None)
        check(type(eid) is int and row and row.get("day") == day and not row["done"]
              and not row.get("blocked") and not row["ready"] and row["status"] != OUT,
              "This order cannot be marked ready.")
        check(not db.execute("SELECT 1 FROM wire_out_orders WHERE entity_id=?", (eid,)).fetchone(),
              "Outgoing wires cannot be marked ready.")
        change_status(db, pos, eid, "Ready for Delivery", actor)
        return
    if action == "window":
        eid = body.get("id")
        row = next((x for x in data["rows"] if x["id"] == eid), None)
        check(
            type(eid) is int and row and row["day"] == day and not row.get("route") and not row["done"],
            "Return this ticket to the master list before editing its timing.",
        )
        early, late, service = body.get("earliest"), body.get("deadline"), body.get("service")
        for clock in (early, late):
            check(
                isinstance(clock, str) and (not clock or re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock)),
                "Use a valid local time.",
            )
        check(not early or not late or early <= late, "The earliest arrival must precede the deadline.")
        check(type(service) is int and 0 <= service <= 240, "Allow 0 to 240 minutes at the stop.")
        db.execute(
            "INSERT OR REPLACE INTO dispatch_windows VALUES(?,?,?,?,?)",
            (eid, day, early or None, late or None, service),
        )
        pos.audit(
            db,
            "dispatch_windows",
            eid,
            "timing",
            (row["earliest"], row["time"], row["service"]),
            (early, late, service),
        )
        return
    if action == "strict":
        check(
            pos.staff.CURRENT.get().admin and type(body.get("value")) is bool,
            "Owner or administrator required.",
        )
        db.execute("INSERT OR REPLACE INTO dispatch_settings VALUES (?,?)", (loc, body["value"]))
        pos.audit(db, "dispatch_settings", loc, "routes_only", data["strict"], body["value"])
        return
    if action == "save":
        plans = body.get("plans")
        check(isinstance(plans, list) and 1 <= len(plans) <= 30)
        seen = set()
        for plan in plans:
            check(isinstance(plan, dict))
            name = plan.get("name")
            check(
                isinstance(name, str) and 0 < len(name.strip()) <= 70,
                "Enter a route name up to 70 characters.",
            )
            rows = selected(data, plan.get("ids"))
            target = plan.get("route")
            if target is None:
                target = db.execute(
                    "INSERT INTO dispatch_routes(location,day,name,state,created) VALUES(?,?,?,'draft',?)",
                    (loc, day, name.strip(), pos.now_iso()),
                ).lastrowid
            else:
                check(
                    type(target) is int
                    and target in routes
                    and routes[target]["state"] == "draft"
                    and routes[target]["day"] == day
                )
                db.execute(
                    "UPDATE dispatch_routes SET name=?,revision=revision+1 WHERE id=?",
                    (name.strip(), target),
                )
            offset = db.execute(
                "SELECT coalesce(max(position),0) FROM dispatch_items WHERE route=?", (target,)
            ).fetchone()[0]
            for index, row in enumerate(rows, 1):
                eid = row["id"]
                check(eid not in seen)
                seen.add(eid)
                old = membership(db, eid)
                check(
                    not old or (old["location"] == loc and old["day"] == day and old["state"] == "draft"),
                    "Withdraw or release the existing route first.",
                )
                check(
                    not row["legacy_driver"] or body.get("replace_assignment") is True,
                    "This ticket already has a driver. Confirm reassignment before moving it.",
                )
                if row["legacy_driver"]:
                    db.execute(
                        "DELETE FROM delivery_assignments WHERE entity_id=? AND outcome!='delivered'",
                        (eid,),
                    )
                    pos.audit(db, "delivery_assignments", eid, "driver", row["legacy_driver"], None)
                db.execute(
                    "INSERT OR REPLACE INTO dispatch_items VALUES(?,?,?,?,0)",
                    (eid, target, offset + index, row["fingerprint"]),
                )
                pos.audit(
                    db,
                    "dispatch_routes",
                    target,
                    "ticket",
                    old["id"] if old else None,
                    (eid, offset + index),
                )
                if old and old["id"] != target:
                    finish_empty(db, pos, old["id"], actor)
        return
    check(type(rid) is int and rid in routes)
    route = routes[rid]
    if action == "return":
        check(type(body.get("id")) is int)
        remove_item(db, pos, route, body["id"], actor)
    else:
        check(action in ("publish", "withdraw", "assign", "release"))
        transition(db, pos, route, action, body.get("driver"), actor)


def driver_view(db, pos, driver, day, rows, locations):
    cards = []
    lists = []
    delivered_lists = {}
    assigned = {}
    strict = set()
    for loc in locations:
        lid = loc["id"]
        if enabled(db, lid):
            strict.add(lid)
        scheduled = None
        for r in db.execute(
            """SELECT * FROM dispatch_routes WHERE location=? AND day=?
                AND (state IN ('shared','available','closed') OR (state='draft' AND ?) OR (driver=? AND state IN ('claimed','started'))) ORDER BY id""",
            (lid, day, lid not in strict, driver),
        ).fetchall():
            items = db.execute(
                "SELECT * FROM dispatch_items WHERE route=? ORDER BY position", (r["id"],)
            ).fetchall()
            if driver_may_log_route(r, driver, lid in strict) or (r["state"] == "closed" and items and
                    (lid not in strict or r["driver"] == driver)):
                lists.append(dict(id=r["id"], name=r["name"], location=loc["name"]))
                delivered_lists.update({item["entity_id"]: r["id"] for item in items if item["done"]})
            items = [item for item in items if not item["done"]]

            if not items:
                continue
            if scheduled is None:
                scheduled = tickets(db, pos, lid, day=day)
            addresses = set()
            areas = set()
            blocked = False
            may_log = driver_may_log_route(r, driver, lid in strict)
            for item in items:
                eid = item["entity_id"]
                ticket = scheduled.get(eid)
                if not matches_stop(ticket, r, item["fingerprint"]):
                    blocked = True
                    continue
                if may_log:
                    assigned[eid] = (r, item["position"], ticket)
                if not valid(ticket, r, item["fingerprint"]):
                    blocked = True
                postal = area(ticket["address"])[0]
                if postal:
                    areas.add(postal)
                addresses.add(" ".join(ticket["address"].lower().split()))
            if r["state"] in ("draft", "shared", "closed"):
                continue
            cards.append(
                dict(
                    id=r["id"],
                    name=r["name"],
                    location=loc["name"],
                    state=r["state"],
                    revision=r["revision"],
                    tickets=len(items),
                    stops=len(addresses),
                    areas=sorted(areas),
                    blocked=blocked,
                )
            )
    visible = []
    for row in rows:
        eid = row["entity_id"]
        if row["outcome"] == "delivered":
            visible.append(dict(row, list_id=delivered_lists.get(eid)))
        elif eid in assigned:
            route, position, ticket = assigned[eid]
            visible.append(
                dict(
                    row,
                    route=route["id"],
                    position=position,
                    earliest=ticket["earliest"],
                    deadline=ticket["time"],
                    service=ticket["service"],
                    started=route["state"] == "started",
                    route_revision=route["revision"],
                )
            )
        elif not membership(db, eid) and (
            row["location_id"] not in strict or can_complete(db, pos, eid, driver)
        ):
            visible.append(row)
    notices = [
        dict(x)
        for x in db.execute(
            """SELECT n.id,n.message,n.created FROM dispatch_notices n
        JOIN dispatch_routes r ON r.id=n.route JOIN staff_locations g ON g.location_id=r.location
        WHERE n.driver=? AND g.staff_id=n.driver AND g.grant_name='driver' AND n.acknowledged IS NULL
        ORDER BY n.id DESC""",
            (driver,),
        )
    ]
    other = db.execute(
        """SELECT r.day FROM dispatch_routes r JOIN staff_locations g ON g.location_id=r.location
        WHERE r.driver=? AND g.staff_id=r.driver AND g.grant_name='driver' AND r.day<>?
        AND r.state IN ('claimed','started')""",
        (driver, day),
    ).fetchone()
    return cards, visible, notices, other[0] if other else None, lists


def map_inputs(db, pos, route):
    """Read only the authorized route. Never accept destination addresses from the client."""
    loc = route["location"]
    scheduled = tickets(db, pos, loc, day=route["day"])
    rows = []
    for item in db.execute("SELECT * FROM dispatch_items WHERE route=? AND NOT done ORDER BY position,entity_id",
                           (route["id"],)):
        ticket = scheduled.get(item["entity_id"])
        check(matches_stop(ticket, route, item["fingerprint"]),
              "A stop changed or has no address. Check the list before mapping.")
        address = ", ".join(pos.print_contacts.postal_lines(ticket["address"]))
        check(address, "A stop needs a delivery address.")
        rows.append(dict(ticket, address=" ".join(address.split())))
    check(rows, "No remaining stops to map.")
    origin = pos.directions_origin(db, loc)
    # Estimate the next leg from the last completed stop without collecting driver GPS.
    last = db.execute("""SELECT o.shipping_addr_raw FROM dispatch_items i
        JOIN delivery_log_proof p ON p.entity_id=i.entity_id JOIN orders o ON o.entity_id=i.entity_id
        WHERE i.route=? AND i.done ORDER BY p.delivered_at DESC LIMIT 1""", (route["id"],)).fetchone()
    start = ", ".join(pos.print_contacts.postal_lines(last[0])) if last else origin
    now = datetime.now(ZoneInfo(pos.staff.location_time_zone(db, loc)))
    depart = now.strftime("%H:%M") if route["day"] == now.date().isoformat() else "09:00"
    return rows, start, None if route["state"] == "started" else origin, depart


def map_plan(pos, rows, start, origin, depart):
    # Google Maps follows URL order. Optimize the open trip before building links.
    addresses = {row["id"]: row["address"] for row in rows}
    def unique(ids):
        seen, result = set(), []
        for eid in ids:
            address = addresses[eid]
            if address.casefold() not in seen:
                seen.add(address.casefold())
                result.append(address)
        return result

    saved = unique(addresses)
    if len(saved) == 1:
        return dict(origin=origin, stops=saved, saved=saved, note="One destination.")
    plan = suggest(pos, rows, 1, start, depart, True, return_to_shop=False)["plans"][0]
    note = ("Ordered by delivery windows and estimated driving time."
            if plan["minutes"] is not None else "Road estimates unavailable. Grouped by area and deadline.")
    if plan["late"]:
        note += " Check deadlines for tickets " + ", ".join(map(str, plan["late"])) + "."
    return dict(origin=origin, stops=unique(plan["ids"]), saved=saved, note=note)


def driver_action(pos, token, body):
    log = pos.delivery_log
    try:
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = log.driver_session(db, token)
            if not user:
                return log.error("Sign in again.", 401)
            driver = user["id"]
            actor = f"staff:{driver}:delivery-log"
            if body.get("action") == "ack":
                check(type(body.get("id")) is int)
                check(
                    db.execute(
                        "UPDATE dispatch_notices SET acknowledged=? WHERE id=? AND driver=? AND acknowledged IS NULL",
                        (pos.now_iso(), body["id"], driver),
                    ).rowcount
                )
                return {"ok": True}
            check(type(body.get("route")) is int)
            r = db.execute("SELECT * FROM dispatch_routes WHERE id=?", (body["route"],)).fetchone()
            check(
                r
                and r["location"] in {x["id"] for x in log.driver_locations(db, driver)}
                and r["revision"] == body.get("revision")
            )
            action = body.get("action")
            check(action in ("claim", "release", "start", "attempt", "map"))
            check(action == "claim" or r["driver"] == driver)
            if action == "map":
                check(r["state"] in ("claimed", "started"))
                inputs = map_inputs(db, pos, r)
            elif action == "attempt":
                note = body.get("reason")
                check(
                    type(body.get("id")) is int and isinstance(note, str) and 0 < len(note.strip()) <= 500,
                    "Enter the reason for returning the delivery.",
                )
                remove_item(db, pos, r, body["id"], actor, note.strip())
            else:
                transition(db, pos, r, action, driver, actor)
        if action == "map":
            return map_plan(pos, *inputs)
        return {"ok": True}
    except ValueError as exc:
        return log.error(str(exc), 409)


def office(pos, day, body=None, location=None):
    log = pos.delivery_log
    loc = pos.branch_id()
    requested = body.get("location") if body is not None else location
    if requested is not None:
        if type(requested) is not int or (requested != loc and not pos.staff.CURRENT.get().admin):
            return log.error("Select an authorized fulfillment location.", 403)
        loc = requested
    if loc is None:
        return log.error("Select a fulfillment location to manage routes.", 400)
    try:
        day = log.parse_day(day)
        mapping = body is not None and body.get("action") == "map"
        planning = mapping or (body is not None and body.get("action") == "suggest")
        with closing(pos.get_rw() if body is not None and not planning else pos.get_db()) as db, db:
            db.execute("BEGIN IMMEDIATE" if body is not None and not planning else "BEGIN")
            check(db.execute("SELECT 1 FROM locations WHERE id=? AND active=1", (loc,)).fetchone(),
                  "Choose an active fulfillment location.")
            data = board(db, pos, loc, day)
            if body is not None:
                check(body.get("revision") == data["revision"])
                if mapping:
                    route = next((r for r in data["routes"] if r["id"] == body.get("route")), None)
                    check(route)
                    inputs = map_inputs(db, pos, route)
                elif planning:
                    rows = selected(data, body.get("ids"))
                    origin = data["origin"]
                else:
                    manage(db, pos, data, body)
                    return {"ok": True}
            else:
                # Paper tickets are not POS orders. Display them on the master list
                # without changing route revisions or including them in route plans.
                data["paper"] = log.pending_paper_stops(db, day, [loc])
                data["paper"].extend(dict(row) for row in db.execute("""
                    SELECT p.ticket_reference, p.destination AS recipient, p.address,
                           a.name AS delivered_by, 'delivered' AS outcome
                    FROM delivery_log_paper p JOIN staff_accounts a ON a.id=p.driver_id
                    WHERE p.location_id=? AND p.delivery_day=? AND p.entity_id IS NULL
                    AND NOT EXISTS (SELECT 1 FROM delivery_log_report_removals x
                                    WHERE x.source='paper' AND x.record_id=p.id)
                    ORDER BY p.id""", (loc, day)))
                return data
        if mapping:
            return map_plan(pos, *inputs)
        return suggest(pos, rows, body.get("count"), origin, body.get("depart"), body.get("roads") is True)
    except ValueError as exc:
        return log.error(str(exc), 409)


def install(pos):
    log = pos.delivery_log

    @pos.app.get("/api/dispatch/routes")
    async def dispatch_board(request: Request, date: str, location: int | None = None):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(office, pos, date, None, location)

    @pos.app.post("/api/dispatch/routes")
    async def dispatch_manage(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await log.json_object(request, 131072)
        return await run_in_threadpool(office, pos, body.get("day"), body)

    @pos.app.post(log.ROOT + "/api/routes")
    async def dispatch_driver(request: Request):
        return await run_in_threadpool(
            driver_action, pos, log.session_digest(request), await log.json_object(request)
        )
