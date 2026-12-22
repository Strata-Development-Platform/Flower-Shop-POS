"""Production CardPointe register. No credentials, card fields or checkout payloads."""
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
              AND rejected_at IS NULL AND NOT EXISTS (
                  SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=?)
            """, (gateway_attempts.now(), key, str(user.id), user.location, user.register, kind, key))


def rejected(db, user, key):
    row = db.execute("""
        SELECT checkout_key,amount_cents,rejected_at AS updated_at,'not_sent' AS status
        FROM gateway_checkout_history WHERE checkout_key=? AND actor=?
          AND location_id=? AND register_id=? AND rejected_at IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=?)
        """, (key, str(user.id), user.location, user.register, key)).fetchone()
    return dict(row) if row else None


# Refunds and void batches are separate operations linked to the original charge.
PAYMENTS = """
SELECT g.id, g.checkout_key AS reference, g.id AS attempt_id, g.checkout_key,
       g.created_at, g.updated_at, g.status, g.actor, g.amount_cents, g.retrieval_ref,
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
       CASE WHEN h.rejected_at IS NULL THEN 'quoted' ELSE 'not_sent' END,
       h.actor,h.amount_cents,NULL,NULL,'checkout',h.kind,h.location_id,h.register_id,NULL,NULL
FROM gateway_checkout_history h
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
                          "posted","verified","quoted","not_sent"):
            raise ValueError("Choose a supported payment status.")
        conditions.append("t.status=?")
        args.append(status)
    where = " AND ".join(f"({c})" for c in conditions) or "1"
    rows = [dict(row) for row in db.execute(f"""
        WITH activity AS ({OPERATIONS})
        SELECT t.*, s.name AS employee, l.name AS location, r.name AS register_name,
               o.increment_id AS order_number
        FROM activity t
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
    return dict(rows=rows[:PAGE_SIZE], more=len(rows)>PAGE_SIZE, page=page, zone=zone)
