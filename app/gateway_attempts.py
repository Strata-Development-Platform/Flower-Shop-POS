"""Durable payment-attempt state machine; no network or ledger I/O by default.

Call only from trusted server-side services with authoritative amounts and context.
A sending attempt is never automatically submitted again, even after a crash.
"""
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

if __package__:
    from . import card_display
else:
    import card_display

SCHEMA = """CREATE TABLE IF NOT EXISTS gateway_payment_attempts (
    id TEXT PRIMARY KEY, checkout_key TEXT NOT NULL,
    provider TEXT NOT NULL, merchant TEXT NOT NULL, environment TEXT NOT NULL
        CHECK(environment IN ('uat','production')),
    amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
    actor TEXT NOT NULL, context_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN
        ('pending','sending','uncertain','declined','review','approved','posted')),
    retrieval_ref TEXT, ledger_key TEXT UNIQUE,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    CHECK(status NOT IN ('approved','posted') OR retrieval_ref IS NOT NULL),
    CHECK((status='posted') = (ledger_key IS NOT NULL)),
    UNIQUE(provider,merchant,environment,retrieval_ref)
)"""
HISTORY_SCHEMA = """CREATE TABLE IF NOT EXISTS gateway_checkout_history (
    checkout_key TEXT PRIMARY KEY, actor TEXT NOT NULL, location_id INTEGER, register_id INTEGER,
    kind TEXT, amount_cents INTEGER NOT NULL CHECK(amount_cents>0),
    created_at TEXT NOT NULL, rejected_at TEXT, interrupted_at TEXT
)"""
RESOLUTION_SCHEMA = """CREATE TABLE IF NOT EXISTS gateway_checkout_resolutions (
    checkout_key TEXT PRIMARY KEY, attempt_id TEXT UNIQUE, original_status TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents>0), admin_id INTEGER NOT NULL,
    admin_name TEXT NOT NULL, verified_by TEXT NOT NULL, reason TEXT NOT NULL,
    resolved_at TEXT NOT NULL
)"""
ACTIVE_INDEX = """CREATE UNIQUE INDEX IF NOT EXISTS gateway_checkout_active
ON gateway_payment_attempts(checkout_key) WHERE status <> 'declined'"""
STAFF_PENDING_INDEX = """CREATE INDEX IF NOT EXISTS gateway_staff_pending
ON gateway_payment_attempts(actor,created_at,id) WHERE provider='cardpointe'
AND status IN ('pending','sending','uncertain','review','approved')"""

class StaffPaymentUnresolved(ValueError):
    def __init__(self, reference):
        super().__init__("Resolve the earlier card payment before starting another.")
        self.reference=reference

def initialize(db):
    db.execute(SCHEMA)
    db.execute(HISTORY_SCHEMA)
    db.execute(RESOLUTION_SCHEMA)
    db.execute("CREATE INDEX IF NOT EXISTS gateway_checkout_lookup ON gateway_payment_attempts(checkout_key)")
    card_display.initialize(db)
    db.execute(ACTIVE_INDEX)
    db.execute(STAFF_PENDING_INDEX)

def now():
    return datetime.now(timezone.utc).isoformat()

@contextmanager
def transaction(db):
    if db.in_transaction:
        raise ValueError("Payment operations require an idle connection.")
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise

def closed(db, key):
    return db.execute("SELECT 1 FROM gateway_checkout_resolutions WHERE checkout_key=?", (key,)).fetchone() is not None


def require_open(db, key):
    if closed(db, key):
        raise ValueError("This payment reference has been closed. Review the balance and use a new reference.")


def get(db, attempt_id):
    cursor = db.execute("SELECT * FROM gateway_payment_attempts WHERE id=?", (attempt_id,))
    row = cursor.fetchone()
    if row is None:
        raise LookupError("Payment attempt not found.")
    result = dict(zip((col[0] for col in cursor.description), row))
    # Keep the processor's original evidence intact. A manual resolution
    # is terminal for all callers, including reconciliation after a timeout.
    if result["provider"] == "cardpointe" and result["environment"] == "production" and closed(db, result["checkout_key"]):
        result["status"] = "not_processed"
    return result

def prepare(db, *, checkout_key, provider, merchant, environment, amount_cents, actor, context_hash):
    for value in (checkout_key, provider, merchant, actor):
        if not isinstance(value, str) or not 1 <= len(value) <= 128 or not value.isprintable():
            raise ValueError("Invalid payment context.")
    if not isinstance(context_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", context_hash):
        raise ValueError("Expected authoritative checkout digest.")
    if type(amount_cents) is not int or not 0 < amount_cents <= 999999999:
        raise ValueError("Invalid amount.")
    if environment not in ("uat", "production"):
        raise ValueError("Invalid environment.")
    with transaction(db):
        require_open(db, checkout_key)
        row = db.execute("SELECT id FROM gateway_payment_attempts WHERE checkout_key=? AND status <> 'declined'",
                         (checkout_key,)).fetchone()
        if row:
            existing = get(db, row[0])
            expected = (provider, merchant, environment, amount_cents, context_hash, actor)
            if tuple(existing[k] for k in ("provider","merchant","environment","amount_cents","context_hash","actor")) != expected:
                raise ValueError("Checkout changed; resolve existing payment first.")
            return existing
        key = uuid.uuid4().hex
        stamp = now()
        db.execute("""INSERT INTO gateway_payment_attempts
            (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,'pending',?,?)""",
            (key,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,stamp,stamp))
        return get(db,key)

def claim(db, attempt_id):
    """Only the caller receiving True may send an authorization."""
    with transaction(db):
        return db.execute("""UPDATE gateway_payment_attempts SET status='sending',updated_at=?
            WHERE id=? AND status='pending' AND NOT EXISTS (
                SELECT 1 FROM gateway_checkout_resolutions x WHERE x.checkout_key=gateway_payment_attempts.checkout_key)
            """, (now(),attempt_id)).rowcount == 1

def remember_interruption(db, row):
    if row["environment"] == "production" and row["provider"] == "cardpointe":
        db.execute("""INSERT INTO gateway_checkout_history
            (checkout_key,actor,amount_cents,created_at,interrupted_at) VALUES(?,?,?,?,?)
            ON CONFLICT(checkout_key) DO UPDATE SET interrupted_at=excluded.interrupted_at""",
            (row["checkout_key"], row["actor"], row["amount_cents"], row["created_at"], now()))


def record(db, attempt_id, *, status, retrieval_ref=None, card=None):
    """Trusted provider adapter supplies normalized, verified evidence only.
    No raw responses, tokens, card numbers or credentials are accepted.
    Reconciliation must not run concurrently with a live sender.
    """
    if status not in ("uncertain","declined","review","approved"):
        raise ValueError("Invalid gateway outcome.")
    if retrieval_ref is not None and (not isinstance(retrieval_ref,str) or
            not re.fullmatch(r"[A-Za-z0-9_-]{1,256}",retrieval_ref)):
        raise ValueError("Invalid retrieval reference.")
    if status == "approved" and not retrieval_ref:
        raise ValueError("Approved payments require a retrieval reference.")
    with transaction(db):
        row = get(db,attempt_id)
        if row["status"] not in ("sending","uncertain","review"):
            raise ValueError("Payment outcome cannot be overwritten.")
        if row["retrieval_ref"] and retrieval_ref and row["retrieval_ref"] != retrieval_ref:
            raise ValueError("Conflicting retrieval reference.")
        db.execute("""UPDATE gateway_payment_attempts SET status=?, retrieval_ref=COALESCE(?,retrieval_ref),
                   updated_at=? WHERE id=?""",(status,retrieval_ref,now(),attempt_id))
        if status in ("uncertain", "review"):
            remember_interruption(db, row)
        if status == "approved":
            card_display.save(db, attempt_id, card)
        return get(db,attempt_id)

def post_in_transaction(db, attempt_id, *, ledger_writer):
    """Join the existing POS write transaction; caller owns commit/rollback."""
    if not db.in_transaction:
        raise ValueError("An active POS transaction is required.")
    row = get(db, attempt_id)
    if row["status"] == "posted":
        return row
    if row["status"] != "approved":
        raise ValueError("Only verified approved payments may be posted.")
    key = ledger_writer(db, row)
    if not isinstance(key, str) or not key or len(key) > 128:
        raise ValueError("Missing ledger reference.")
    db.execute("UPDATE gateway_payment_attempts SET status='posted',ledger_key=?,updated_at=? WHERE id=?",
               (key, now(), attempt_id))
    return get(db, attempt_id)

def post(db, attempt_id, *, ledger_writer):
    """Writer must use the same connection and never commit or perform external I/O."""
    with transaction(db):
        return post_in_transaction(db, attempt_id, ledger_writer=ledger_writer)

def unresolved(db):
    return [row[0] for row in db.execute("""SELECT id FROM gateway_payment_attempts
        WHERE status IN ('sending','uncertain','review','approved')
        AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x WHERE x.attempt_id=gateway_payment_attempts.id)
        ORDER BY created_at""")]

def unresolved_staff(db, actor):
    """Return only this staff member's unfinished production references.

    Storefront orders use a service identity and have their own recovery flow.
    Only opaque references and statuses are exposed to the authenticated staff UI.
    """
    if not isinstance(actor,str) or not actor or len(actor)>128:
        raise ValueError("Invalid payment actor.")
    storefront = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='storefront_payment_sessions'").fetchone()
    exclusion = ("AND NOT EXISTS (SELECT 1 FROM storefront_payment_sessions s WHERE s.request_key=g.checkout_key)"
                 if storefront else "")
    rows=db.execute(f"""SELECT g.checkout_key,g.status FROM gateway_payment_attempts g
        WHERE g.provider='cardpointe' AND g.environment='production' AND g.actor=?
        AND g.status IN ('pending','sending','uncertain','review','approved') {exclusion}
        AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x WHERE x.attempt_id=g.id)
        ORDER BY g.created_at,g.id LIMIT 21""",(actor,)).fetchall()
    return [{"reference":row[0],"status":row[1]} for row in rows]

def reserve_uat(db, *, checkout_key, merchant, amount_cents, actor, context_hash, on_reserve=None):
    """Reserve one sandbox submission per checkout, including declined attempts.
    Check existing checkout completion in the same write transaction.
    """
    if (not isinstance(checkout_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", checkout_key)
            or not isinstance(context_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", context_hash)
            or type(amount_cents) is not int or not 0 < amount_cents <= 999999999
            or on_reserve is not None and not callable(on_reserve)):
        raise ValueError("Invalid sandbox checkout.")
    with transaction(db):
        require_open(db, checkout_key)
        for table in ("checkout_requests","account_collection_requests"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                if db.execute(f"SELECT 1 FROM {table} WHERE request_key=?",(checkout_key,)).fetchone():
                    raise ValueError("Checkout is already completed.")
        existing = db.execute("""SELECT id FROM gateway_payment_attempts WHERE checkout_key=?
            ORDER BY created_at DESC LIMIT 1""", (checkout_key,)).fetchone()
        if existing:
            row = get(db, existing[0])
            if (row["provider"], row["merchant"], row["environment"], row["actor"],
                    row["context_hash"], row["amount_cents"]) != (
                    "cardpointe", merchant, "uat", actor, context_hash, amount_cents):
                raise ValueError("Sandbox checkout changed.")
            return row
        key = uuid.uuid4().hex
        stamp = now()
        if on_reserve is not None:
            on_reserve(db, stamp)
        db.execute("""INSERT INTO gateway_payment_attempts
            (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
            VALUES(?,?,'cardpointe',?,'uat',?,?,?,'pending',?,?)""",
            (key,checkout_key,merchant,amount_cents,actor,context_hash,stamp,stamp))
        return get(db,key)

def reserve_production(db, *, checkout_key, merchant, amount_cents, actor, context_hash, staff_guard=False, on_reserve=None):
    """Reserve exactly one production intent per reference, even after a decline.

    The caller must perform authoritative checkout validation. This internal
    function neither authorizes a card nor enables a public production route.
    """
    if (not isinstance(checkout_key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}",checkout_key)
            or not isinstance(merchant,str) or not re.fullmatch(r"[0-9]{1,32}",merchant)
            or not isinstance(actor,str) or not actor or len(actor)>128
            or not isinstance(context_hash,str) or not re.fullmatch(r"[a-f0-9]{64}",context_hash)
            or type(amount_cents) is not int or not 0<amount_cents<=999999999 or type(staff_guard) is not bool
            or (on_reserve is not None and not callable(on_reserve))):
        raise ValueError("Invalid production payment context.")
    with transaction(db):
        require_open(db, checkout_key)
        rows=db.execute("SELECT id FROM gateway_payment_attempts WHERE checkout_key=? ORDER BY created_at DESC",
                        (checkout_key,)).fetchall()
        if rows:
            if len(rows)!=1:
                raise ValueError("Ambiguous checkout reference; reconcile before collecting payment.")
            row=get(db,rows[0][0])
            if (row["provider"],row["environment"],row["merchant"],row["actor"],row["context_hash"],row["amount_cents"])!=(
                    "cardpointe","production",merchant,actor,context_hash,amount_cents):
                raise ValueError("Existing payment does not match this checkout.")
            if staff_guard and row["status"]=="pending":
                other=next((item for item in unresolved_staff(db,actor) if item["reference"]!=checkout_key),None)
                if other:
                    raise StaffPaymentUnresolved(other["reference"])
            return row
        if db.execute("SELECT 1 FROM gateway_checkout_history WHERE checkout_key=? AND rejected_at IS NOT NULL",
                      (checkout_key,)).fetchone():
            raise ValueError("This payment reference was closed before submission.")
        if staff_guard and (prior:=unresolved_staff(db,actor)):
            raise StaffPaymentUnresolved(prior[0]["reference"])
        for table in ("checkout_requests","account_collection_requests"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                if db.execute(f"SELECT 1 FROM {table} WHERE request_key=?",(checkout_key,)).fetchone():
                    raise ValueError("This checkout has already been recorded.")
        key=uuid.uuid4().hex
        stamp=now()
        if on_reserve is not None:
            on_reserve(db,stamp)
        db.execute("""INSERT INTO gateway_payment_attempts
            (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
            VALUES(?,?,'cardpointe',?,'production',?,?,?,'pending',?,?)""",
            (key,checkout_key,merchant,amount_cents,actor,context_hash,stamp,stamp))
        return get(db,key)


def recover_interrupted_sender(db, attempt_id):
    """Caller must own the same exclusive processor lock as every sender."""
    with transaction(db):
        row=get(db,attempt_id)
        if row["status"]=="sending":
            remember_interruption(db, row)
            db.execute("UPDATE gateway_payment_attempts SET status='uncertain',updated_at=? WHERE id=?",
                (now(),attempt_id))
        return get(db,attempt_id)
