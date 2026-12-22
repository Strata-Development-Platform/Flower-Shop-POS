"""Production CardPointe register. No credentials, card fields or checkout payloads."""
import json
import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

if __package__:
    from . import gateway_attempts, local_time
else:
    import gateway_attempts, local_time

PAGE_SIZE = 25


def quote(db, user, kind, result):
    """Remember the authoritative amount before the browser attempts submission."""
    key = result["checkout_key"]
    with gateway_attempts.transaction(db):
        gateway_attempts.require_open(db, key)
        if db.execute("SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=?", (key,)).fetchone():
            return
        changed = db.execute("""
            INSERT INTO gateway_checkout_history
                (checkout_key,actor,location_id,register_id,kind,amount_cents,created_at)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(checkout_key) DO UPDATE SET amount_cents=excluded.amount_cents,
                created_at=excluded.created_at
            WHERE actor=excluded.actor AND location_id=excluded.location_id
                AND register_id=excluded.register_id AND kind=excluded.kind AND rejected_at IS NULL
            """, (key, str(user.id), user.location, user.register, kind,
                  result["amount_cents"], gateway_attempts.now())).rowcount
        if not changed:
            raise ValueError("Review the original checkout reference.")


def reject_before_reservation(db, user, key, kind):
    """Fence a failed submission against late delivery under the reservation write lock.

    Only an actual server rejection may close a quote. Absence of a processor
    attempt alone (e.g. while a network request is in flight) proves nothing.
    """
    if not isinstance(key, str):
        return
    with gateway_attempts.transaction(db):
        db.execute("""
            UPDATE gateway_checkout_history SET rejected_at=?
            WHERE checkout_key=? AND actor=? AND location_id=? AND register_id=? AND kind=?
              AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x
                              WHERE x.checkout_key=gateway_checkout_history.checkout_key)
              AND rejected_at IS NULL AND NOT EXISTS (
                  SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=?)
            """, (gateway_attempts.now(), key, str(user.id), user.location, user.register, kind, key))


def rejected(db, user, key):
    resolved = db.execute("""
        SELECT h.checkout_key,h.amount_cents,x.resolved_at AS updated_at,'not_processed' AS status
        FROM gateway_checkout_history h JOIN gateway_checkout_resolutions x USING(checkout_key)
        WHERE h.checkout_key=? AND h.actor=? AND h.location_id=?
          AND (h.register_id=? OR (h.register_id IS NULL AND x.original_status='draft'))
          AND x.attempt_id IS NULL""", (key, str(user.id), user.location, user.register)).fetchone()
    if resolved:
        return dict(resolved)
    row = db.execute("""
        SELECT checkout_key,amount_cents,rejected_at AS updated_at,'not_sent' AS status
        FROM gateway_checkout_history WHERE checkout_key=? AND actor=?
          AND location_id=? AND register_id=? AND rejected_at IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=?)
        """, (key, str(user.id), user.location, user.register, key)).fetchone()
    return dict(row) if row else None


VERIFICATION = {"CardPointe support", "Merchant support", "Processor transaction report"}
REASONS = {"Interrupted checkout", "Authorization never received", "Terminal communication failure"}


def candidate(db, key):
    """Read the original POS evidence. Never match a different sale by amount."""
    gateway_attempts.require_open(db, key)
    if db.execute("""
        SELECT 1 FROM checkout_requests WHERE request_key=:key
        UNION ALL SELECT 1 FROM account_collection_requests WHERE request_key=:key
        UNION ALL SELECT 1 FROM request_payments WHERE checkout_key=:key
        UNION ALL SELECT 1 FROM storefront_payment_sessions WHERE request_key=:key
        UNION ALL SELECT 1 FROM gateway_payment_attempts WHERE id=:key
        UNION ALL SELECT 1 FROM gateway_refund_intents WHERE request_key=:key OR id=:key
        UNION ALL SELECT 1 FROM gateway_collection_refund_intents WHERE request_key=:key OR id=:key
        UNION ALL SELECT 1 FROM gateway_collection_void_batches WHERE request_key=:key OR id=:key
        """, {"key": key}).fetchone():
        raise ValueError("This reference cannot be closed as an unpaid staff checkout.")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='clover_sales'").fetchone() and db.execute(
            "SELECT 1 FROM clover_sales WHERE checkout_key=?", (key,)).fetchone():
        raise ValueError("Review the original Clover sale.")
    attempts = db.execute("SELECT * FROM gateway_payment_attempts WHERE checkout_key=?", (key,)).fetchall()
    if attempts:
        row = dict(attempts[0])
        if (len(attempts) != 1 or row["provider"] != "cardpointe" or row["environment"] != "production"
                or row["status"] not in ("pending", "uncertain", "review")
                or row["retrieval_ref"] is not None or row["ledger_key"] is not None):
            raise ValueError("Review the original payment. Only unresolved staff attempts without a processor reference are eligible.")
        return row
    history = db.execute("SELECT * FROM gateway_checkout_history WHERE checkout_key=?", (key,)).fetchone()
    if history:
        if history["rejected_at"] or history["interrupted_at"] or history["kind"] not in ("order","register","collection"):
            raise ValueError("Checkout already closed or requires more review.")
        return dict(status="quoted", id=None, amount_cents=history["amount_cents"],
                    updated_at=history["created_at"], actor=history["actor"])
    # Older clients could save an intake draft before generating the warning,
    # without ever reaching the payment reservation step.
    draft = db.execute("""SELECT staff_id,location_id,updated_at FROM order_intake_drafts
                          WHERE draft_id=? AND deleted=0""", (key,)).fetchone()
    if not draft or not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("No matching saved draft or checkout. Do not override an unknown reference.")
    return dict(status="draft", id=None, amount_cents=None, updated_at=draft["updated_at"],
                actor=str(draft["staff_id"]), location_id=draft["location_id"])


def resolve(pos, db, token, operator, body):
    """Called under the exclusive processor lock. Never authorize, refund or post."""
    fields = {"checkout_key","attempt_id","status","updated_at","amount_cents","verified_by","reason","confirmed"}
    if (set(body) != fields or body["confirmed"] is not True
            or not isinstance(body["checkout_key"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", body["checkout_key"])
            or type(body["amount_cents"]) is not int or not 0 < body["amount_cents"] <= 999999999
            or not isinstance(body["verified_by"], str) or body["verified_by"] not in VERIFICATION
            or not isinstance(body["reason"], str) or body["reason"] not in REASONS):
        raise ValueError("Confirm the processor verification method, amount and reason.")
    key = body["checkout_key"]
    original = candidate(db, key)
    if ((original["id"], original["status"], original["updated_at"]) !=
            (body["attempt_id"], body["status"], body["updated_at"])
            or original["amount_cents"] not in (None, body["amount_cents"])):
        raise ValueError("Checkout changed. Refresh the register before resolving.")
    if original["id"]:
        if not (pos.cardpointe_production_enabled() or
                pos.cardpointe_pos_attempt_allowed(db, original["id"], allow_pending=True)):
            raise ValueError("Cannot verify the original merchant configuration.")
        gateway = pos.production_gateway()
        if gateway.merchant_id != original["merchant"]:
            raise ValueError("The original merchant configuration has changed.")
        # Do not hold a SQLite write lock during network I/O. Never treat an
        # ambiguous reply, a processor error or an existing transaction as empty.
        if original["status"] != "pending" and gateway.inquire_order(original["id"]) != []:
            raise ValueError("CardPointe did not return an empty transaction list. Verify the original payment instead.")

    with gateway_attempts.transaction(db):
        current = pos.staff.session(db, token)
        if (not current or not current.admin or current.must_change_password
                or (current.id,current.location,current.register) != (operator.id,operator.location,operator.register)):
            raise PermissionError
        if candidate(db, key) != original:
            raise ValueError("The checkout changed during review. Refresh the register.")
        now = gateway_attempts.now()
        if original["status"] == "draft":
            db.execute("""INSERT INTO gateway_checkout_history
                (checkout_key,actor,location_id,kind,amount_cents,created_at)
                VALUES (?,?,?,'order',?,?)""",
                (key, original["actor"], original["location_id"], body["amount_cents"], original["updated_at"]))
        db.execute("""INSERT INTO gateway_checkout_resolutions
            (checkout_key,attempt_id,original_status,amount_cents,admin_id,admin_name,verified_by,reason,resolved_at)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (key, original["id"], original["status"], body["amount_cents"], current.id, current.username,
             body["verified_by"], body["reason"], now))
        hold = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ("card:"+key,)).fetchone()
        if hold and hold[0] != "released":
            if hold[0] != "reserved" or not original["id"]:
                raise ValueError("Inventory evidence conflicts with this checkout.")
            pos.inventory_reservations.settle(db, "card:"+key, "release")
        pos.audit(db, "gateway_checkout_resolutions", key, "not_processed", original["status"],
                  json.dumps({**body, "admin_id":current.id}, sort_keys=True), actor=current.username, at=now)
        return {"status":"not_processed", "checkout_key":key, "resolved_at":now}


# Refunds and void batches are separate operations linked to the original charge.
PAYMENTS = """
SELECT g.id, g.checkout_key AS reference, g.id AS attempt_id, g.checkout_key,
       g.created_at, g.updated_at, CASE WHEN x.checkout_key IS NOT NULL THEN 'not_processed' ELSE g.status END AS status, g.actor, g.amount_cents, g.retrieval_ref,
       g.ledger_key, 'payment' AS operation,
       CASE WHEN q.checkout_key IS NOT NULL THEN 'Payment link'
            WHEN w.request_key IS NOT NULL THEN 'Storefront'
            WHEN c.checkout_key IS NOT NULL THEN 'Existing ticket'
            WHEN g.checkout_key GLOB 'sp[0-9]*_*' THEN 'Split payment'
            WHEN g.ledger_key LIKE 'account:%' THEN 'House account'
            ELSE coalesce(p.kind,d.kind,h.kind,'POS') END AS channel,
       coalesce(p.location_id,d.location_id,w.location_id,h.location_id) AS location_id,
       coalesce(p.register_id,d.register_id,w.register_id,h.register_id) AS register_id,
       coalesce(c.entity_id, pay.entity_id) AS entity_id, h.interrupted_at
FROM gateway_payment_attempts g
LEFT JOIN gateway_checkout_resolutions x ON x.attempt_id=g.id
LEFT JOIN gateway_checkout_history h ON h.checkout_key=g.checkout_key
LEFT JOIN cardpointe_pos_checkouts p ON p.checkout_key=g.checkout_key
LEFT JOIN gateway_recovery_drafts d ON d.checkout_key=g.checkout_key
LEFT JOIN order_card_corrections c ON c.checkout_key=g.checkout_key
LEFT JOIN storefront_payment_sessions w ON w.request_key=g.checkout_key
LEFT JOIN request_payments q ON q.checkout_key=g.checkout_key
LEFT JOIN payments pay ON pay.id=CAST(substr(g.ledger_key,10) AS INTEGER)
    AND g.ledger_key='payments:' || pay.id
WHERE g.provider='cardpointe' AND g.environment='production'
UNION ALL
SELECT h.checkout_key,h.checkout_key,NULL,h.checkout_key,h.created_at,
       coalesce(h.rejected_at,h.created_at),
       CASE WHEN x.checkout_key IS NOT NULL THEN 'not_processed'
            WHEN h.rejected_at IS NULL THEN 'quoted' ELSE 'not_sent' END,
       h.actor,h.amount_cents,NULL,NULL,'checkout',h.kind,h.location_id,h.register_id,NULL,NULL
FROM gateway_checkout_history h
LEFT JOIN gateway_checkout_resolutions x ON x.checkout_key=h.checkout_key
WHERE NOT EXISTS (SELECT 1 FROM gateway_payment_attempts g WHERE g.checkout_key=h.checkout_key)
"""

REVERSALS = """
UNION ALL
SELECT r.id,r.request_key,g.id,g.checkout_key,r.created_at,r.updated_at,r.status,
       CAST(r.actor AS TEXT),r.amount_cents,r.retrieval_ref,g.ledger_key,{kind},'{channel}',
       r.location_id,r.register_id,{entity},NULL
FROM {table} r JOIN gateway_payment_attempts g ON g.id=r.attempt_id
WHERE g.provider='cardpointe' AND g.environment='production'
"""
OPERATIONS = PAYMENTS + "".join(
    REVERSALS.format(table=table, channel=channel, kind=kind, entity=entity)
    for table, channel, kind, entity in (
        ("gateway_refund_intents", "Checkout", "r.kind", "r.entity_id"),
        ("gateway_collection_refund_intents", "House account", "r.kind", "r.entity_id"),
        ("gateway_collection_void_batches", "House account", "'void'", "NULL"),
    )
)


def report(db, zone, *, reference="", employee="", amount="", day="", status="", page=1):
    conditions, args = [], []
    if not 1 <= page <= 100000 or len(reference) > 128 or len(employee) > 128:
        raise ValueError("Invalid page or search text.")
    if reference.strip():
        conditions.append("""(instr(lower(t.reference),?) OR instr(lower(t.checkout_key),?)
            OR instr(lower(t.id),?) OR instr(lower(t.attempt_id),?)
            OR instr(lower(t.retrieval_ref),?) OR instr(lower(t.ledger_key),?)
            OR instr(lower(o.increment_id),?))""")
        args.extend([reference.strip().lower()] * 7)
    if employee.strip():
        conditions.append("(instr(lower(s.name),?) OR instr(lower(s.username),?) OR t.actor=?)")
        args.extend([employee.strip().lower()] * 3)
    if amount:
        if not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,2})?", amount):
            raise ValueError("Enter a dollar amount with up to two decimal places.")
        conditions.append("t.amount_cents=?")
        args.append(int(Decimal(amount) * 100))
    if day:
        try:
            start = datetime.combine(date.fromisoformat(day), time.min, ZoneInfo(zone))
            bounds = [d.astimezone(timezone.utc).isoformat() for d in (start, start + timedelta(days=1))]
        except (ValueError, OverflowError):
            raise ValueError("Choose a valid business date.") from None
        conditions.append("t.created_at>=? AND t.created_at<?")
        args.extend(bounds)
    if status == "attention":
        conditions.append("t.status IN ('pending','sending','review','uncertain','approved','verified')")
    elif status == "interrupted":
        conditions.append("t.interrupted_at IS NOT NULL OR t.status IN ('uncertain','review')")
    elif status:
        if status not in ("pending","sending","uncertain","declined","review","approved",
                          "posted","verified","quoted","not_sent","not_processed"):
            raise ValueError("Choose a supported payment status.")
        conditions.append("t.status=?")
        args.append(status)
    where = " AND ".join(f"({c})" for c in conditions) or "1"
    rows = [dict(row) for row in db.execute(f"""
        WITH activity AS ({OPERATIONS})
        SELECT t.*, s.name AS employee, l.name AS location, r.name AS register_name,
               o.increment_id AS order_number, x.admin_name, x.resolved_at, x.original_status, x.reason, x.verified_by
        FROM activity t
        LEFT JOIN gateway_checkout_resolutions x ON t.checkout_key=x.checkout_key AND t.status='not_processed'
        LEFT JOIN staff_accounts s ON s.id=CAST(t.actor AS INTEGER) AND CAST(s.id AS TEXT)=t.actor
        LEFT JOIN locations l ON l.id=t.location_id
        LEFT JOIN registers r ON r.id=t.register_id
        LEFT JOIN orders o ON o.entity_id=t.entity_id
        WHERE {where}
        ORDER BY t.created_at DESC,t.id DESC,t.operation LIMIT ? OFFSET ?
        """, (*args, PAGE_SIZE + 1, (page-1)*PAGE_SIZE))]
    for row in rows:
        row["time"] = local_time.timestamp_label(row["created_at"], zone)
        row["updated"] = local_time.timestamp_label(row["updated_at"], zone)
        if row["resolved_at"]:
            row["resolved"] = local_time.timestamp_label(row["resolved_at"], zone)
        row["can_resolve"] = (row["operation"] in ("payment","checkout")
            and row["channel"] not in ("Storefront","Payment link") and not row["retrieval_ref"]
            and row["status"] in ("quoted","pending","uncertain","review"))
    draft = None
    if not rows and page == 1 and re.fullmatch(r"[a-f0-9]{32}", reference) and amount and not (status or employee or day):
        try:
            saved = candidate(db, reference)
            if saved["status"] == "draft" and int(Decimal(amount)*100)>0:
                draft = dict(checkout_key=reference, attempt_id=None, status="draft", amount_cents=int(Decimal(amount)*100),
                             updated_at=saved["updated_at"], time=local_time.timestamp_label(saved["updated_at"],zone))
        except ValueError:
            pass
    return dict(rows=rows[:PAGE_SIZE], more=len(rows)>PAGE_SIZE, page=page, zone=zone, draft=draft)
