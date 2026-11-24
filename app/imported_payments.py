"""Dated payment activity retained from an imported payment-basis report."""

from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import re

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import financials, historical_review, payment_details
    from .request_payloads import json_object
else:
    import financials
    import historical_review
    import payment_details
    from request_payloads import json_object


TYPES = {"House Account Payment", "Refund", "House Account Credit"}
ORDER_STATUS = "o.status AS order_status, o.detail_status AS order_detail_status"
REVIEW_AUDIT = "imported_payment_review"
REVIEW_KEY = re.compile(r"[a-f0-9]{64}")
MAX_SELECTED_REVIEWS = 100


def cancelled_order(row):
    return financials.is_cancelled(row["order_status"], row["order_detail_status"])


def report_exists(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='imported_payment_snapshot'"
    ).fetchone() is not None


def index_activity(db):
    """Index customer history and receipt evidence without changing imported rows."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='imported_payment_activity'").fetchone():
        db.execute("CREATE INDEX IF NOT EXISTS idx_imported_payment_order_date ON imported_payment_activity(entity_id,payment_date DESC,id DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_imported_payment_source ON imported_payment_activity(source_key)")


def save_snapshot(db, ledger, rows, start, end, digest):
    events = []
    stats = Counter()
    fingerprints = Counter()
    for raw in rows:
        kind = raw["Transaction Type"]
        if kind not in TYPES:
            continue
        day = financials.date_text(raw["Order Date"])
        amount = financials.cents(raw["Grand Total"])
        if not day or not start <= day <= end or amount is None or (kind == "Refund" and amount > 0):
            raise ValueError("A payment, refund, or credit has an invalid date or amount.")
        reference = financials.order_reference(raw["Order #"])
        reference_row = raw
        if kind == "House Account Payment" and amount < 0:
            refund_reference = re.fullmatch(r"([0-9]+) \(house account\) - refund", reference)
            if refund_reference:
                reference_row = {"Order #": refund_reference[1]}
        candidates = ledger.by_reference.get(ledger.export_reference(reference_row), ())
        entry = ledger.entries[candidates[0]] if len(candidates) == 1 else None
        linked = entry and entry["included"] and entry["source"] != "clone"
        if kind == "House Account Payment" and linked and not entry["house"]:
            linked = False
        entity_id = entry["entity_id"] if linked else None
        raw_json = json.dumps(raw, sort_keys=True, ensure_ascii=False)
        fingerprint = sha256(raw_json.encode()).hexdigest()
        fingerprints[fingerprint] += 1
        stats[kind] += 1
        stats["unlinked_rows"] += entity_id is None
        events.append((fingerprint, day, kind, amount, reference, entity_id, raw["Payment Method"], raw_json))
    stats["duplicate_rows"] = sum(n for n in fingerprints.values() if n > 1)
    db.execute("""CREATE TABLE IF NOT EXISTS imported_payment_snapshot (
        id INTEGER PRIMARY KEY CHECK (id=1), from_day TEXT NOT NULL, through_day TEXT NOT NULL,
        source_sha256 TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS imported_payment_activity (
        id INTEGER PRIMARY KEY, source_key TEXT NOT NULL, payment_date TEXT NOT NULL, kind TEXT NOT NULL,
        amount_cents INTEGER NOT NULL, order_reference TEXT NOT NULL, entity_id INTEGER REFERENCES orders(entity_id),
        method TEXT NOT NULL, raw TEXT NOT NULL, requires_review INTEGER NOT NULL
    )""")
    index_activity(db)
    previous = db.execute("SELECT * FROM imported_payment_snapshot WHERE id=1").fetchone()
    if previous and (start > previous["from_day"] or end < previous["through_day"]):
        raise ValueError("Use the same or a wider payment report date range than the last import.")
    previous_events = db.execute(
        "SELECT source_key,entity_id FROM imported_payment_activity ORDER BY id"
    ).fetchall() if previous else []
    stats["previous_rows_missing"] = sum((Counter(row[0] for row in previous_events) - fingerprints).values())
    if (previous and (start, end, digest) == (previous["from_day"], previous["through_day"], previous["source_sha256"])
            and [(row[0], row[1]) for row in previous_events] == [(event[0], event[5]) for event in events]):
        return {**stats, "snapshot_changed": False}
    db.execute("DELETE FROM imported_payment_activity")
    db.executemany("""INSERT INTO imported_payment_activity
        (source_key,payment_date,kind,amount_cents,order_reference,entity_id,method,raw,requires_review)
        VALUES (?,?,?,?,?,?,?,?,?)""", ((*row, int(fingerprints[row[0]] > 1)) for row in events))
    db.execute("""INSERT INTO imported_payment_snapshot VALUES (1,?,?,?)
        ON CONFLICT(id) DO UPDATE SET from_day=excluded.from_day,through_day=excluded.through_day,
        source_sha256=excluded.source_sha256""", (start, end, digest))
    return {**stats, "snapshot_changed": True}


def public_event(row):
    reviewed = bool(row["requires_review"])
    cancelled = cancelled_order(row)
    event = {"business_date": row["payment_date"], "kind": row["kind"], "entity_id": row["entity_id"],
            "increment_id": row["increment_id"] or row["order_reference"], "method": row["method"],
            "amount": row["amount_cents"] / 100,
            "review": "Canceled ticket · excluded from totals" if cancelled else
                      "Identical export rows" if reviewed else "Unlinked order" if not row["entity_id"] else ""}
    if row["kind"] == "Refund":
        event["activity_label"] = "Canceled / rejected adjustment" if cancelled else "Imported reversal - confirmation pending"
        event["cash_refund_verified"] = False
    if receipt_eligible(row):
        event["payment_record_url"] = f"/print/imported-payments/{row['source_key']}"
    return event


def receipt_eligible(row):
    return (row["entity_id"] is not None and not row["requires_review"] and row["kind"] == "House Account Payment"
            and row["amount_cents"] > 0 and not cancelled_order(row)
            and not str(financials.json_object(row["raw"]).get("Order #") or "").strip().casefold().endswith("(late fee)"))


def payment_record(db, source_key):
    if not re.fullmatch(r"[0-9a-f]{64}", source_key) or not report_exists(db):
        return None
    rows = db.execute(f"""SELECT p.*,o.increment_id,o.customer_name,{ORDER_STATUS} FROM imported_payment_activity p
        JOIN orders o USING (entity_id) WHERE p.source_key=? LIMIT 2""", (source_key,)).fetchall()
    if len(rows) != 1 or not receipt_eligible(rows[0]):
        return None
    result = dict(rows[0])
    payment_details.decorate_event(db, result, source_key)
    return result


def account_events(db, entity_ids):
    if not entity_ids or not report_exists(db):
        return []
    placeholders = ",".join("?" for _ in entity_ids)
    return [payment_details.decorate_event(db, public_event(row), row["source_key"]) for row in db.execute(f"""SELECT p.*,o.increment_id,{ORDER_STATUS}
        FROM imported_payment_activity p JOIN orders o USING (entity_id)
        WHERE p.entity_id IN ({placeholders}) ORDER BY p.payment_date DESC,p.id DESC""", entity_ids)]


def review_flags(row):
    flags = []
    if row["requires_review"]:
        flags.append("Identical export rows")
    if row["entity_id"] is None:
        flags.append("Account link needed" if row["kind"] == "House Account Credit" else "Unlinked payment")
    if flags and cancelled_order(row):
        flags.append("Canceled ticket · excluded from totals")
    return flags


def payment_rows(db, start, end, *, flagged_only):
    # Decisions use source evidence instead of row IDs, which are reassigned on reimport.
    saved = {row["field"]: dict(row) for row in db.execute(
        """SELECT field, new AS explanation, actor AS reviewed_by, at AS reviewed_at FROM audit_log
           WHERE tbl=? ORDER BY id""", (REVIEW_AUDIT,))}
    flagged_filter = "AND (p.requires_review=1 OR p.entity_id IS NULL)" if flagged_only else ""
    for row in db.execute(f"""SELECT p.*,o.increment_id,{ORDER_STATUS},count(*) OVER (PARTITION BY p.source_key) AS copies
        FROM imported_payment_activity p
        LEFT JOIN orders o USING (entity_id) WHERE p.payment_date BETWEEN ? AND ?
        {flagged_filter}
        ORDER BY p.payment_date DESC,p.id DESC""", (start, end)):
        flags = review_flags(row)
        key = decision = None
        if flags:
            evidence = historical_review.payment_evidence(row)
            key = historical_review.fingerprint(row["increment_id"], flags, evidence)
            decision = saved.get(key) or historical_review.lookup(
                "Imported payment export", row["increment_id"], " · ".join(flags), evidence)
        yield row, flags, key, decision


def scope_digest(counts):
    return historical_review.fingerprint(sorted(counts.items()))


def snapshot_coverage(db):
    if report_exists(db):
        return db.execute("SELECT from_day,through_day FROM imported_payment_snapshot WHERE id=1").fetchone()
    return None


def report(db, start, end, params, *, flagged_only=False):
    snapshot = snapshot_coverage(db)
    if not snapshot:
        return None
    events = []
    total = resolved_count = 0
    pending = Counter()
    show_resolved = params.get("review_status") == "resolved"
    for row, flags, key, decision in payment_rows(
            db, start or snapshot["from_day"], end or snapshot["through_day"], flagged_only=flagged_only):
        event = payment_details.decorate_event(db, public_event(row), row["source_key"])
        if decision:
            event.update(review="Resolved administratively", resolution_note=decision["explanation"])
        if flagged_only:
            raw = financials.json_object(row["raw"])
            if decision:
                resolved_count += 1
            else:
                pending[key] += 1
            if show_resolved != bool(decision):
                continue
            event.update(source_reference=raw.get("Order #") or row["order_reference"],
                         sender=raw.get("Sender") or None, review_flags=flags)
            if decision:
                event.update(reviewed_at=decision.get("reviewed_at") or decision.get("resolved_on"),
                             reviewed_by=decision.get("reviewed_by") or "Administrative archive review")
            else:
                event["review_key"] = key
        elif not row["requires_review"] and not cancelled_order(row) and row["kind"] in {"House Account Payment", "Refund"}:
            total += row["amount_cents"]
        events.append(event)
    if flagged_only and not show_resolved:
        for event in events:
            event["review_row_count"] = pending[event["review_key"]]
    result = {**financials.page_rows(events, params), "coverage": dict(snapshot)}
    if flagged_only:
        result["resolved_count"] = resolved_count
        if not show_resolved and pending:
            result["review_digest"] = scope_digest(pending)
    else:
        result["net_activity"] = total / 100
    return result


def resolve_reviews(pos, body):
    reason = body.get("reason")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        return JSONResponse({"error": "Enter a resolution reason of up to 500 characters."}, 400)
    if any(not isinstance(body.get(name, ""), str) for name in ("from", "to")):
        return JSONResponse({"error": "Choose a valid date range."}, 400)
    try:
        start, end = financials.date_bounds(body)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)

    keys, digest = body.get("review_keys"), body.get("review_digest")
    if "review_keys" in body and "review_digest" not in body:
        if (not isinstance(keys, list) or not 1 <= len(keys) <= MAX_SELECTED_REVIEWS
                or not all(isinstance(key, str) and REVIEW_KEY.fullmatch(key) for key in keys)):
            return JSONResponse({"error": "Select the pending flags you want to resolve."}, 400)
        keys = set(keys)
    elif "review_keys" in body or not isinstance(digest, str) or not REVIEW_KEY.fullmatch(digest):
        return JSONResponse({"error": "Choose selected flags or all pending flags in the current date range."}, 400)

    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        snapshot = snapshot_coverage(db)
        pending = Counter()
        sources = {}
        if snapshot:
            for row, _, key, decision in payment_rows(
                    db, start or snapshot["from_day"], end or snapshot["through_day"], flagged_only=True):
                if not decision:
                    pending[key] += 1
                    sources[key] = row["source_key"]
        if (keys is not None and not keys.issubset(pending)) or (keys is None and digest != scope_digest(pending)):
            return JSONResponse({"error": "The pending flags changed. Refresh the report before resolving them."}, 409)
        selected = keys if keys is not None else pending.keys()
        if not selected:
            return JSONResponse({"error": "There are no pending flags in this date range."}, 409)
        timestamp = pos.now_iso()
        for key in sorted(selected):
            pos.audit(db, REVIEW_AUDIT, sources[key], key, None, reason.strip(), at=timestamp)
        return {"resolved": sum(pending[key] for key in selected)}


def install(pos):
    @pos.app.post("/api/reports/flagged-for-review/resolve")
    async def resolve_imported_payment_reviews(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, limit=16384)
        return await run_in_threadpool(resolve_reviews, pos, body)
