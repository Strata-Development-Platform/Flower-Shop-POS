"""Dated payment activity retained from an imported payment-basis report."""

from collections import Counter
from hashlib import sha256
import json
import re

if __package__:
    from . import financials, historical_review
else:
    import financials
    import historical_review


TYPES = {"House Account Payment", "Refund", "House Account Credit"}
ORDER_STATUS = "o.status AS order_status, o.detail_status AS order_detail_status"


def cancelled_order(row):
    return financials.is_cancelled(row["order_status"], row["order_detail_status"])


def report_exists(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='imported_payment_snapshot'"
    ).fetchone() is not None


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
    return rows[0] if len(rows) == 1 and receipt_eligible(rows[0]) else None


def account_events(db, entity_ids):
    if not entity_ids or not report_exists(db):
        return []
    placeholders = ",".join("?" for _ in entity_ids)
    return [public_event(row) for row in db.execute(f"""SELECT p.*,o.increment_id,{ORDER_STATUS}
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


def report(db, start, end, params, *, flagged_only=False):
    if not report_exists(db):
        return None
    snapshot = db.execute("SELECT from_day,through_day FROM imported_payment_snapshot WHERE id=1").fetchone()
    if not snapshot:
        return None
    events = []
    total = resolved_count = 0
    show_resolved = params.get("review_status") == "resolved"
    flagged_filter = "AND (p.requires_review=1 OR p.entity_id IS NULL)" if flagged_only else ""
    for row in db.execute(f"""SELECT p.*,o.increment_id,{ORDER_STATUS},count(*) OVER (PARTITION BY p.source_key) AS copies
        FROM imported_payment_activity p
        LEFT JOIN orders o USING (entity_id) WHERE p.payment_date BETWEEN ? AND ?
        {flagged_filter}
        ORDER BY p.payment_date DESC,p.id DESC""", (start or snapshot[0], end or snapshot[1])):
        event = public_event(row)
        flags = review_flags(row)
        decision = (historical_review.lookup("Imported payment export", row["increment_id"], " · ".join(flags),
                                             historical_review.payment_evidence(row)) if flags else None)
        if decision:
            event.update(review="Resolved administratively", resolution_note=decision["explanation"])
        if flagged_only:
            raw = financials.json_object(row["raw"])
            resolved_count += bool(decision)
            if show_resolved != bool(decision):
                continue
            event.update(source_reference=raw.get("Order #") or row["order_reference"],
                         sender=raw.get("Sender") or None, review_flags=flags)
        elif not row["requires_review"] and not cancelled_order(row) and row["kind"] in {"House Account Payment", "Refund"}:
            total += row["amount_cents"]
        events.append(event)
    result = {**financials.page_rows(events, params), "coverage": dict(snapshot)}
    if flagged_only:
        result["resolved_count"] = resolved_count
    else:
        result["net_activity"] = total / 100
    return result
