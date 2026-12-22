"""Staff identity, branch membership, and additive location migration."""
from contextvars import ContextVar
from dataclasses import dataclass
from email.errors import HeaderParseError
from email.headerregistry import Address
import json
import os
import stat
import tempfile
import re
import secrets
import time
from hashlib import sha256

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError

if __package__:
    from . import local_time
else:
    import local_time


ROLE_PERMISSIONS = {
    "manager": {"orders", "sell", "approvals", "dispatch", "production", "reports", "events", "standing", "branch_settings", "collect"},
    "sales": {"orders", "sell"},
    "designer": {"production"},
    "dispatcher": {"dispatch"},
    "driver": {"drive"},
    "bookkeeper": {"reports"},
    "timeclock_only": {"time_self"},
}
PAYROLL_PERMISSIONS = {"payroll_view", "payroll_prepare", "payroll_approve", "payroll_export", "payroll_reconcile"}
EXTRA_PERMISSIONS = {"events", "account_history", "collect", "balance_review", "approve_refunds", "refund_collection", "write_off",
                     "time_self", "time_approve"} | PAYROLL_PERMISSIONS
CURRENT = ContextVar("pos_staff", default=None)
PASSWORDS = PasswordHasher()
BOOTSTRAP_USERNAME = "admin"
LOGIN_MAX_LENGTH = 254
DEFAULT_DISPLAY = {"text_size": 100, "bold": True}
DISPLAY_SIZES = {100, 115, 130, 150}
TEMPORARY_SESSION_TTL = 15 * 60

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS locations (
       id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE COLLATE NOCASE,
       name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
       settings TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS registers (
       id INTEGER PRIMARY KEY, location_id INTEGER NOT NULL REFERENCES locations(id),
       name TEXT NOT NULL, settings TEXT NOT NULL DEFAULT '{}', active INTEGER NOT NULL DEFAULT 1,
       UNIQUE(location_id,name))""",
    """CREATE TABLE IF NOT EXISTS staff_accounts (
       id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
       name TEXT NOT NULL, email TEXT COLLATE NOCASE, password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
       must_change_password INTEGER NOT NULL DEFAULT 0 CHECK(must_change_password IN (0,1)),
       company_role TEXT CHECK(company_role IN ('owner','admin','bookkeeper')))""",
    """CREATE TABLE IF NOT EXISTS staff_display_preferences (
       staff_id INTEGER PRIMARY KEY REFERENCES staff_accounts(id) ON DELETE CASCADE,
       text_size INTEGER NOT NULL CHECK(text_size IN (100,115,130,150)),
       bold INTEGER NOT NULL CHECK(bold IN (0,1)), order_columns TEXT)""",
    """CREATE TABLE IF NOT EXISTS staff_locations (
       staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
       location_id INTEGER NOT NULL REFERENCES locations(id),
       grant_name TEXT NOT NULL, PRIMARY KEY(staff_id,location_id,grant_name))""",
    """CREATE TABLE IF NOT EXISTS staff_sessions (
       digest TEXT PRIMARY KEY, staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
       expires INTEGER NOT NULL, location_id INTEGER REFERENCES locations(id),
       register_id INTEGER REFERENCES registers(id))""",
    """CREATE TABLE IF NOT EXISTS delivery_assignments (
       entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
       driver_id INTEGER NOT NULL REFERENCES staff_accounts(id),
       outcome TEXT NOT NULL DEFAULT 'assigned', note TEXT, updated_at TEXT NOT NULL,
       actual_miles REAL CHECK(actual_miles >= 0))""",
    """CREATE TABLE IF NOT EXISTS order_edit_balances (
       entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
       balance_cents INTEGER, updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS invoice_collections (
       id INTEGER PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
       entity_id INTEGER NOT NULL REFERENCES orders(entity_id),
       payment_id INTEGER NOT NULL UNIQUE REFERENCES payments(id),
       location_id INTEGER NOT NULL REFERENCES locations(id),
       staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
       cents INTEGER NOT NULL CHECK(cents>0), method TEXT NOT NULL, collected_at TEXT NOT NULL,
       register_id INTEGER REFERENCES registers(id))""",
    """CREATE TABLE IF NOT EXISTS invoice_adjustments (
       id INTEGER PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
       entity_id INTEGER NOT NULL REFERENCES orders(entity_id),
       collection_id INTEGER REFERENCES invoice_collections(id),
       location_id INTEGER NOT NULL REFERENCES locations(id),
       register_id INTEGER REFERENCES registers(id),
       staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
       kind TEXT NOT NULL CHECK(kind IN ('refund','write_off')),
       cents INTEGER NOT NULL CHECK(cents>0), reason TEXT NOT NULL, posted_at TEXT NOT NULL,
       CHECK((kind='refund') = (collection_id IS NOT NULL)))""",
    """CREATE TABLE IF NOT EXISTS checkout_requests (
       request_key TEXT PRIMARY KEY, staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
       location_id INTEGER NOT NULL REFERENCES locations(id), register_id INTEGER REFERENCES registers(id),
       payload_hash TEXT NOT NULL, response TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS collection_receipts (
       collection_id INTEGER PRIMARY KEY REFERENCES invoice_collections(id),
       status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','uncertain')))""",
    """CREATE TABLE IF NOT EXISTS account_collection_requests (
       request_key TEXT PRIMARY KEY, customer_id INTEGER NOT NULL, location_id INTEGER NOT NULL REFERENCES locations(id),
       staff_id INTEGER NOT NULL REFERENCES staff_accounts(id), register_id INTEGER NOT NULL REFERENCES registers(id),
       method TEXT NOT NULL, cents INTEGER NOT NULL, quote_hash TEXT NOT NULL, response TEXT NOT NULL)""",
)


def migrate(con):
    for ddl in SCHEMA:
        con.execute(ddl)
    if "order_columns" not in {row[1] for row in con.execute("PRAGMA table_info(staff_display_preferences)")}:
        con.execute("ALTER TABLE staff_display_preferences ADD COLUMN order_columns TEXT")
    account_columns = {row[1] for row in con.execute("PRAGMA table_info(staff_accounts)")}
    if "must_change_password" not in account_columns:
        con.execute("ALTER TABLE staff_accounts ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0 CHECK(must_change_password IN (0,1))")
    if "email" not in account_columns:
        con.execute("ALTER TABLE staff_accounts ADD COLUMN email TEXT COLLATE NOCASE")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_staff_login_email ON staff_accounts(email)")
    if "actual_miles" not in {row[1] for row in con.execute("PRAGMA table_info(delivery_assignments)")}:
        con.execute("ALTER TABLE delivery_assignments ADD COLUMN actual_miles REAL CHECK(actual_miles >= 0)")
    collection_columns = {row[1] for row in con.execute("PRAGMA table_info(invoice_collections)")}
    for column, definition in {
        "account_request_key": "TEXT REFERENCES account_collection_requests(request_key)",
        "check_number": "TEXT",
        "fee_cents": "INTEGER NOT NULL DEFAULT 0 CHECK(fee_cents>=0)",
        "fee_tax_cents": "INTEGER NOT NULL DEFAULT 0 CHECK(fee_tax_cents>=0)",
    }.items():
        if column not in collection_columns:
            con.execute(f"ALTER TABLE invoice_collections ADD COLUMN {column} {definition}")
    adjustment_columns = {row[1] for row in con.execute("PRAGMA table_info(invoice_adjustments)")}
    for column in ("fee_cents", "fee_tax_cents"):
        if column not in adjustment_columns:
            con.execute(f"ALTER TABLE invoice_adjustments ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0 CHECK({column}>=0)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_invoice_collections_account_request ON invoice_collections(account_request_key)")
    name = con.execute("SELECT value FROM settings WHERE key='shop_name'").fetchone()
    con.execute("INSERT OR IGNORE INTO locations(id,code,name) VALUES(1,'MAIN',?)",
                ((name[0] or "Main shop") if name else "Main shop",))
    con.execute("INSERT OR IGNORE INTO registers(id,location_id,name) VALUES(1,1,'Main counter')")
    if "paid_at" not in {row[1] for row in con.execute("PRAGMA table_info(payments)")}:
        con.execute("ALTER TABLE payments ADD COLUMN paid_at TEXT")
    for table, columns in {
        "orders": ("selling_location_id", "fulfillment_location_id"),
        "payments": ("collection_location_id",),
        "proposals": ("location_id",),
        "standing_orders": ("location_id",),
    }.items():
        existing = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
        if not existing:
            continue
        for column in columns:
            if column not in existing:
                # Older import tools may append records without a branch. They target the original shop.
                con.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER REFERENCES locations(id)")
                con.execute(f"UPDATE {table} SET {column}=1 WHERE {column} IS NULL")
            con.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_{column} ON {table}({column})")
    for table, column in (("orders", "register_id"), ("payments", "register_id"),
                          ("staff_sessions", "register_id"), ("invoice_collections", "register_id")):
        if column not in {row[1] for row in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER REFERENCES registers(id)")


@dataclass(frozen=True)
class Staff:
    id: int
    username: str
    name: str
    company_role: str | None
    location: int | None
    register: int | None
    must_change_password: bool
    grants: dict

    @property
    def admin(self):
        return self.company_role in {"owner", "admin"}

    def allows(self, permission, location=None):
        if self.admin:
            return True
        if self.company_role == "bookkeeper" and permission in {"reports", "account_history"}:
            return True
        grants = self.grants.get(self.location if location is None else location, set())
        # A legacy account-only grant must never authorize a card or ticket refund.
        return permission in grants or (permission == "refund_collection" and "approve_refunds" in grants)


def initial_password_hash(path, existing_hash):
    if existing_hash:
        return existing_hash

    def read_password():
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise RuntimeError("The POS initial password file must be a private regular file.")
            password = file.read(257).strip()
        if not 12 <= len(password) <= 256:
            raise RuntimeError("The POS initial password file is invalid.")
        return password

    try:
        password = read_password()
    except FileNotFoundError:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent) as file:
            file.write(secrets.token_urlsafe(24) + "\n")
            file.flush()
            os.fsync(file.fileno())
            try:
                os.link(file.name, path)
            except FileExistsError:
                pass
        password = read_password()
    return PASSWORDS.hash(password)


def seed_owner(con, password_path, existing_hash):
    sample = con.execute("SELECT 1 FROM meta WHERE k='sample' AND v='1'").fetchone()
    existing = ("SELECT 1 FROM staff_accounts WHERE company_role IN ('owner','admin') LIMIT 1"
                if sample else "SELECT 1 FROM staff_accounts LIMIT 1")
    if con.execute(existing).fetchone():
        return None
    password_hash = initial_password_hash(password_path, existing_hash)
    return con.execute("""INSERT INTO staff_accounts(username,name,password_hash,company_role,must_change_password)
                          VALUES(?, 'POS Owner', ?, 'owner', 1)""",
                       (BOOTSTRAP_USERNAME, password_hash)).lastrowid


def validate_identity(username, name, password=None):
    if not isinstance(username, str) or not re.fullmatch(r"[a-zA-Z0-9_.@+-]{2,100}", username):
        raise ValueError("Use a username of 2–100 letters, numbers or ._@+- characters.")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        raise ValueError("Enter a staff name of up to 100 characters.")
    if password is not None and (not isinstance(password, str) or not 6 <= len(password) <= 256):
        raise ValueError("Use a password of 6–256 characters.")
    return username.lower(), name.strip()


def validate_login_email(value):
    if value is None:
        return None
    if not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError("Enter a valid login email address.")
    email = value.strip()
    if not email:
        return None
    if not email.isascii() or len(email) > LOGIN_MAX_LENGTH or any(char.isspace() for char in email):
        raise ValueError("Enter a valid login email address.")
    try:
        address = Address(addr_spec=email)
        if not address.username or not address.domain or address.addr_spec != email:
            raise ValueError
    except (ValueError, HeaderParseError):
        raise ValueError("Enter a valid login email address.") from None
    return email.lower()


def login_identifier_taken(con, identifier, staff_id):
    return con.execute("""SELECT 1 FROM staff_accounts WHERE id IS NOT ?
        AND (username=? OR email=?) LIMIT 1""", (staff_id, identifier, identifier)).fetchone() is not None


def login_account(con, identifier):
    if not isinstance(identifier, str) or not 1 <= len(identifier) <= LOGIN_MAX_LENGTH:
        return None
    identifier = identifier.strip()
    rows = con.execute("""SELECT id,password_hash,must_change_password,company_role,active FROM staff_accounts
                          WHERE username=? OR email=? LIMIT 2""", (identifier, identifier)).fetchall()
    return rows[0] if len(rows) == 1 and rows[0]["active"] else None


def authenticate(con, identifier, password):
    if not isinstance(password, str) or len(password) > 256:
        return None
    row = login_account(con, identifier)
    if row:
        try:
            if PASSWORDS.verify(row["password_hash"], password):
                return row
        except (VerificationError, InvalidHashError):
            pass
    return None


def new_session(con, staff_id, ttl, *, location=None, register=None):
    token = secrets.token_urlsafe(32)
    default = con.execute("""SELECT l.id FROM locations l WHERE l.active=1 AND
        (EXISTS (SELECT 1 FROM staff_locations s WHERE s.staff_id=? AND s.location_id=l.id)
         OR EXISTS (SELECT 1 FROM staff_accounts a WHERE a.id=? AND a.company_role IS NOT NULL))
        ORDER BY l.id LIMIT 1""", (staff_id, staff_id)).fetchone()
    con.execute("DELETE FROM staff_sessions WHERE expires<=?", (int(time.time()),))
    if location is None:
        location = default[0] if default else None
    if register is None:
        register = default_register(con, location)
    con.execute("INSERT INTO staff_sessions(digest,staff_id,expires,location_id,register_id) VALUES(?,?,?,?,?)",
                (digest(token), staff_id, int(time.time()) + ttl, location, register))
    return token


def digest(token):
    return sha256(token.encode()).hexdigest()


def session(con, token):
    if not isinstance(token, str) or len(token) != 43:
        return None
    return session_from_digest(con, digest(token))


def session_from_digest(con, session_digest):
    row = con.execute("""SELECT a.id,a.username,a.name,a.company_role,a.must_change_password,s.location_id,s.register_id
        FROM staff_sessions s JOIN staff_accounts a ON a.id=s.staff_id
        WHERE s.digest=? AND s.expires>? AND a.active=1""", (session_digest, int(time.time()))).fetchone()
    if row is None:
        return None
    locations = available_locations(con, row["id"], row["company_role"])
    grants = {loc["id"]: set() for loc in locations}
    for grant in con.execute("SELECT location_id,grant_name FROM staff_locations WHERE staff_id=?", (row["id"],)):
        if grant["location_id"] in grants:
            name = grant["grant_name"]
            grants[grant["location_id"]].update(ROLE_PERMISSIONS.get(name, {name}))
    selected = row["location_id"]
    if selected is not None and selected not in grants:
        selected = next(iter(grants), None)
    register = row["register_id"]
    if not con.execute("SELECT 1 FROM registers WHERE id=? AND location_id=? AND active=1", (register, selected)).fetchone():
        register = default_register(con, selected)
    return Staff(row["id"], row["username"], row["name"], row["company_role"], selected, register, bool(row["must_change_password"]), grants)


def default_register(con, location):
    row = con.execute("SELECT id FROM registers WHERE location_id=? AND active=1 ORDER BY id LIMIT 1", (location,)).fetchone()
    return row[0] if row else None


def register_settings(con, register, location):
    row = con.execute("SELECT settings FROM registers WHERE id=? AND location_id=?", (register, location)).fetchone()
    return json.loads(row[0]) if row else {}


def available_locations(con, staff_id, company_role):
    return [dict(row) for row in con.execute("""SELECT id,code,name FROM locations l WHERE active=1
        AND (? IS NOT NULL OR EXISTS (SELECT 1 FROM staff_locations s WHERE s.staff_id=? AND s.location_id=l.id))
        ORDER BY id""", (company_role, staff_id))]


def actor():
    user = CURRENT.get()
    return f"staff:{user.id}:{user.username}" if user else "shop"


def display_preferences(con, staff_id):
    row = con.execute("SELECT text_size,bold FROM staff_display_preferences WHERE staff_id=?", (staff_id,)).fetchone()
    return {"text_size": row["text_size"], "bold": bool(row["bold"])} if row else DEFAULT_DISPLAY


# Order number stays visible so each result remains keyboard accessible.
ORDER_LIST_COLUMNS = (
    ("order", "Order"), ("customer", "Customer"), ("recipient", "Recipient"), ("status", "Status"),
    ("delivery", "Fulfillment date"), ("created", "Order date"), ("type", "Order type"), ("total", "Total"),
    ("employee", "Taken by"), ("designer", "Designer"), ("ticket", "Ticket printed"), ("prints", "Archived prints"),
)
DEFAULT_ORDER_COLUMNS = tuple(key for key, _ in ORDER_LIST_COLUMNS if key not in ("employee", "designer"))


def normalize_order_columns(columns):
    valid = {key for key, _ in ORDER_LIST_COLUMNS}
    if (not isinstance(columns, list) or not 1 <= len(columns) <= len(valid)
            or any(not isinstance(key, str) or key not in valid for key in columns)
            or len(set(columns)) != len(columns) or "order" not in columns):
        raise ValueError("Choose supported columns and keep Order selected.")
    return [key for key, _ in ORDER_LIST_COLUMNS if key in columns]


def order_columns_view(con, staff_id):
    row = con.execute("SELECT order_columns FROM staff_display_preferences WHERE staff_id=?", (staff_id,)).fetchone()
    selected, customized = list(DEFAULT_ORDER_COLUMNS), False
    if row and row[0] is not None:
        try:
            selected = normalize_order_columns(json.loads(row[0]))
            customized = True
        except (ValueError, TypeError):
            pass
    return {"columns": selected, "defaults": list(DEFAULT_ORDER_COLUMNS), "customized": customized,
            "available": [{"key": key, "label": label, "required": key == "order"} for key, label in ORDER_LIST_COLUMNS]}


def location_settings(con, location):
    row = con.execute("SELECT settings FROM locations WHERE id=?", (location,)).fetchone()
    return json.loads(row[0]) if row else {}

def location_time_zone(con, location):
    settings = location_settings(con, location if location is not None else 1)
    for value in (settings.get("display_time_zone"), settings.get("timeclock_zone")):
        if value:
            try:
                return local_time.zone_name(value)
            except ValueError:
                continue
    return local_time.DEFAULT_ZONE


# Unlisted handlers require company administration. The individual order routes
# also check the record's branch inside the request's database context.
ROUTES = {
    "web_order_queue":"sell", "web_order_review":"sell", "web_order_photo":"sell",
    "preview_order_removal": "orders", "manage_order_removal": "orders", "get_order_removal": "orders",
    "customer_duplicate_candidates": "admin", "customer_duplicate_action": "admin", "customer_duplicate_history": "admin",
    "retail_register_page": "sell", "retail_register_context": "sell", "retail_register_sku": "sell",
    "retail_register_open_accounts": "collect",
    "retail_clover_sale": "sell", "retail_register_quote": "sell", "retail_register_checkout": "sell",
    "retail_cardpointe_preflight": "sell", "retail_cardpointe_submit": "sell",
    "collection_cardpointe_preflight": "collect", "collection_cardpointe_submit": "collect",
    "cardpointe_sandbox_context": "authenticated", "cardpointe_order_uat_submit": "sell",
    "split_quote": "sell", "quick_ticket_quote": "sell", "quick_ticket_checkout": "sell",
    "order_edit_preview": "approvals", "order_edit_save": "approvals", "order_edit_quote": "approvals",
    "order_payment_type_preview": "sell", "order_payment_type_correct": "sell", "order_payment_type_card": "sell",
    "phone_push_status": "sell", "phone_push_subscribe": "sell", "phone_push_test": "sell",
    "phone_push_unsubscribe": "authenticated",
    "fsn_inbox": "sell", "fsn_acknowledge": "sell", "fsn_decision": "sell",
    "fsn_reference_refresh": "orders", "fsn_reference_image": "orders", "fsn_inbox_reference_image": "sell",
    "fsn_florist_search": "sell", "fsn_order_history": "sell",
    "wire_ledger": "company_receivables",
    "late_fee_list": "company_receivables", "late_fee_assess": "company_receivables",
    "late_fee_remove": "company_receivables", "late_fee_policy_save": "admin",
    "wire_out_updates": "orders", "wire_out_acknowledge": "orders",
    "wire_out_providers": "sell", "wire_out_options": "sell", "wire_out_review": "sell",
    "send_wire_out": "sell", "refresh_wire_out": "sell", "verify_wire_out": "approvals",
    "index": "authenticated", "api_settings_get": "authenticated", "get_shop_logo": "authenticated",
    "global_search": "global_lookup", "api_orders": "orders", "api_filters": "orders", "api_order": "orders",
    "order_audit": "approvals", "order_delivery_proof": "orders",
    "delivery_history_list": "authenticated", "delivery_history_proof": "authenticated",
    "delivery_history_report": "authenticated", "delivery_history_ticket": "authenticated",
    "delivery_history_delete": "admin", "delivery_report_email": "orders",
    "api_catalog": "catalog", "categories_list": "catalog", "catalog_by_category": "catalog",
    "customer_search": "customer_lookup", "customer_matches": "sell", "api_commonly_ordered": "sell", "api_previous_recipients": "sell", "api_previous_card_messages": "sell",
    "customer_profile": "customer_edit", "save_customer_profile": "customer_edit",
    "api_customers": "account_history", "api_customer": "account_history", "api_customer_account": "account_history",
    "print_view": "order_print", "print_receipt": "sell", "print_index": "orders",
    "confirm_ticket_printed": "order_print",
    "production_payment_recovery_status":"authenticated", "production_payment_recovery":"authenticated",
    "production_payment_recovery_draft":"authenticated",
    "production_payment_context":"authenticated", "production_order_preflight":"sell", "production_order_payment":"sell",
    "production_retail_preflight":"sell", "production_retail_payment":"sell",
    "production_collection_preflight":"collect", "production_collection_payment":"collect",
    "order_draft_list": "sell", "order_draft_read": "sell", "order_draft_save": "sell", "order_draft_delete": "sell",
    "outstanding_cod_orders": "sell", "quote_order": "sell", "quote_delivery": "sell", "create_order": "sell", "cardpointe_order_preflight": "sell", "cardpointe_attempt_status": "sell", "order_address_lookup": "sell",
    "order_status_selection": "orders", "bulk_order_status": "orders",
    "set_status": "orders", "add_note": "orders", "correct_order": "approvals",
    "void_item": "approvals", "queue_email_receipt": "sell", "record_credit_memo": "approvals",
    "set_design_notes": "production", "set_photo_refs": "production",
    "validate_address": "approvals", "set_draft": "approvals",
    "dispatch_board": "dispatch", "dispatch_manage": "dispatch",
    "deliveries_day": "dispatch", "deliveries_month": "dispatch",
    "report_mileage": "reports",
    "timeclock_request": "authenticated", "payroll": "authenticated", "payment_type_choices": "authenticated",
    "delivery_charge_lookup": "sell", "shortcuts_all": "sell", "order_designer_choices": "sell", "order_taker": "sell",
    "standing_orders_list": "standing", "standing_orders_create": "standing",
    "standing_orders_update": "standing", "standing_orders_delete": "standing",
    "standing_orders_due": "standing", "standing_orders_generate": "standing",
    "api_financial_report": "reports", "get_receivable": "reports", "set_receivable": "balance_review",
    "save_reconciliation_decision": "reconcile",
    "resolve_imported_payment_reviews": "company_receivables",
    "print_receivable_statement": "account_history", "print_account_document": "account_history",
    "preview_statement_email": "company_receivables", "send_statement_email": "company_receivables",
    "payment_request_list": "authenticated", "payment_request_manage": "authenticated",
    "email_batch_status": "authenticated",
    "proposal_component_list": "events", "proposal_component_manage": "events",
    "api_proposals": "events", "api_proposal_templates": "events", "api_create_proposal": "events",
    "api_proposal_detail": "events", "print_proposal_contract": "events", "review_proposal_pricing": "admin",
    "preview_proposal_email": "events", "send_proposal_email": "events",
    "preview_order_invoice_email": "orders", "send_order_invoice_email": "orders",
    "order_receipt_email": "sell",
    "proposal_image_add": "events", "proposal_image_file": "events",
    "proposal_image_update": "events", "proposal_image_remove": "events",
    "proposal_payments_list": "events", "proposal_payments_add": "event_payments",
    "proposal_update": "events", "proposal_sections_list": "events", "proposal_sections_add": "events",
    "proposal_items_add": "events", "proposal_items_update": "events", "proposal_items_delete": "events",
    "branch_settings": "branch_settings", "switch_location": "authenticated", "switch_register": "authenticated", "staff_session_info": "authenticated",
    "change_staff_password": "authenticated", "change_staff_login_email": "authenticated",
    "save_display_preferences": "authenticated",
    "order_columns_get": "orders", "order_columns_save": "orders",
    "production_queue": "production", "production_ready": "production",
    "delivery_drivers": "dispatch", "assign_delivery": "dispatch", "update_stop_instructions": "dispatch",
    "driver_stops": "drive", "driver_outcome": "drive",
    "transfer_fulfillment": "approvals", "preview_transfer": "approvals",
    "collection_paid_invoice_options": "collect", "collection_paid_invoice_email": "collect",
    "collection_receipt": "collect", "collect_invoice": "collect", "invoice_for_collection": "collect", "lookup_collection": "invoice_lookup", "branch_collections": "reports",
    "collection_due_accounts": "invoice_lookup", "search_collection_accounts": "invoice_lookup", "collection_account_invoices": "invoice_lookup",
    "collection_account_invoice_details": "invoice_lookup",
    "quote_account_collection": "collect", "collect_account": "collect",
    "collection_adjustments": "invoice_adjustment", "adjust_invoice": "invoice_adjustment",
}


def authorized(user, permission):
    if permission == "terminal_documents":
        return user.admin or any(user.allows(grant) for grant in ("orders", "production", "reports", "events", "dispatch", "collect", "account_history"))
    if permission == "authenticated":
        return True
    if permission == "company_receivables":
        return user.admin or user.company_role == "bookkeeper"
    if permission == "reconcile":
        return user.admin or user.company_role == "bookkeeper" or user.allows("approvals") and user.allows("reports")
    if permission == "invoice_lookup":
        return user.location is not None and any(user.allows(name) for name in ("collect", "refund_collection", "write_off"))
    if permission == "invoice_adjustment":
        return user.location is not None and (user.allows("refund_collection") or user.allows("write_off"))
    if permission == "global_lookup":
        return user.allows("orders") or user.allows("account_history") or authorized(user, "customer_lookup")
    if permission == "customer_edit":
        return user.admin or user.company_role == "bookkeeper" or user.allows("sell")
    if permission == "customer_lookup":
        return user.allows("sell") or user.allows("events")
    if permission == "catalog":
        return any(user.allows(name) for name in ("sell", "production", "events"))
    if permission == "order_print":
        return user.allows("orders") or user.allows("production")
    return user.allows(permission)
