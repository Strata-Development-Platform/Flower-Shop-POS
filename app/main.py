#!/usr/bin/env python3
"""Flower Shop POS — point of sale and operations for flower shops.

Phase 2: read serving (orders grid, order detail, prints, reports, customers,
billing, catalog). Phase 3: write model — new order entry, status workflow,
notes, corrections, voided lines (struck through, never deleted), all
audit-logged with version snapshots; archived values never destroyed.
"""
import asyncio
import base64
import gzip
import csv
import hashlib
import hmac
import html as _html
import io
import json
import os
import re
import secrets
import sqlite3
import time
from collections import Counter
from calendar import monthrange
from contextlib import asynccontextmanager, closing, contextmanager, suppress
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import DecimalException
from pathlib import Path
from functools import lru_cache
from logging import getLogger
from threading import Lock
import sys
from urllib.parse import quote, urlsplit
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import clover_cloud, order_notifications, split_payments, payment_requests
    from . import cardpointe_register, cardpointe_settings, cardpointe, cardpointe_sandbox_cleanup, cardpointe_test_accounts, gateway_checkout, gateway_attempts, cardpointe_execution, cardpointe_terminal_config, cardpointe_terminal, gateway_reversals, gateway_settlement, cardpointe_activation, gateway_funding, gateway_production, gateway_sandbox_ledger, gateway_refunds, gateway_collection_refunds, gateway_recovery_drafts, cardpointe_pos_checkout
    from . import stripe_quotes, stripe_settings, stripe_gateway, stripe_connect, stripe_onboarding, stripe_test_attempts, stripe_terminal_config, stripe_pos_test
    from . import (proposal_components, order_drafts, customer_duplicates, cash_tender, customer_updates, auth_throttle, db_schema, demo, order_refunds, address_shortcuts, address_suggestions, customer_accounts, customer_email, delivery_log, delivery_routing, financials, imported_payments, fsn, google_keys, network_access, order_designers, order_intake, order_numbers, order_pricing, order_prints, order_ticket, payment_type_report, payment_types, print_contacts, proposal_contracts, proposal_images, reconciliation,
                   payment_receipts, receipt_printing, receivables, shop_branding, smtp_relay, staff, statement_email, terminal_print_api, terminal_print_profiles, terminal_print_queue, location_api, timeclock, timeclock_api)
    from .request_payloads import STANDARD_JSON_LIMIT, bounded_multipart, credential_form, json_object
    from . import login_themes, storefront, storefront_operator, theme_recovery, inventory_reservations
    from . import timeclock_location
    from . import late_fees, site_search, pos_reports, backup_api, backup_restore, build_revision, fsn_orders, fsn_reference, fsn_workspace, phone_notifications, wire_ledger, wire_out, order_editing, order_payment_type, print_documents, account_documents, store_credit, vendor_billing, payment_repair_api, order_removal
else:
    import order_drafts, split_payments, payment_requests
    import customer_duplicates
    import cash_tender
    import customer_updates
    import auth_throttle
    import login_themes
    import storefront
    import storefront_operator
    import theme_recovery
    import inventory_reservations
    import backup_api
    import payment_repair_api
    import order_removal
    import backup_restore
    import build_revision
    import db_schema
    import store_credit
    import vendor_billing
    import demo
    import order_refunds
    import address_shortcuts
    import address_suggestions
    import customer_accounts
    import customer_email
    import delivery_log
    import delivery_routing
    import financials
    import imported_payments
    import fsn
    import fsn_orders
    import fsn_reference
    import fsn_workspace
    import google_keys
    import network_access
    import order_designers
    import order_intake
    import order_numbers
    import order_notifications
    import order_pricing
    import order_prints
    import order_ticket
    import payment_type_report
    import payment_types
    import payment_receipts
    import clover_cloud
    import cardpointe_register, gateway_checkout, gateway_attempts, cardpointe_execution
    import cardpointe_settings, cardpointe_sandbox_cleanup, cardpointe_test_accounts
    import cardpointe_terminal_config, cardpointe_terminal, gateway_reversals, gateway_settlement
    import cardpointe_activation, gateway_funding, gateway_production, gateway_sandbox_ledger, gateway_refunds, gateway_collection_refunds, gateway_recovery_drafts, cardpointe_pos_checkout
    import cardpointe
    import stripe_quotes, stripe_settings, stripe_gateway, stripe_connect, stripe_onboarding, stripe_test_attempts, stripe_terminal_config, stripe_pos_test
    import print_contacts
    import proposal_contracts
    import proposal_components
    import proposal_images
    import reconciliation
    import receipt_printing
    import receivables
    import shop_branding
    import smtp_relay
    import staff
    import statement_email
    import terminal_print_api
    import terminal_print_profiles
    import terminal_print_queue
    import location_api
    import timeclock
    import timeclock_api
    import timeclock_location
    import wire_ledger
    import wire_out
    import phone_notifications
    import order_payment_type
    import order_editing
    import print_documents
    import account_documents
    import pos_reports
    import late_fees
    import site_search
    from request_payloads import STANDARD_JSON_LIMIT, bounded_multipart, credential_form, json_object

APP = Path(__file__).resolve().parent
BUILD_REVISION = build_revision.packaged(APP) or build_revision.normalize(os.environ.get("POS_BUILD_REVISION"))
CREDITS_FOOTER = (APP / "templates" / "credits-footer.html").read_text(encoding="utf-8")
DB = os.environ.get("POS_DB", str(APP.parent / "pos.sqlite"))
LIVE_DEMO = os.environ.get("POS_DEMO") == "live"
DEMO_MODE = LIVE_DEMO or os.environ.get("POS_DEMO") == "1"
PRINTS = Path(os.environ.get("POS_PRINTS", str(Path(DB).resolve().parent / "print-archive")))
HASH_FILE = Path(os.environ.get("POS_HASH", str(APP / "auth.key")))
SECRET_FILE = Path(os.environ.get("POS_SECRET", str(APP / "secret.key")))
INITIAL_PASSWORD_FILE = Path(os.environ.get("POS_INITIAL_PASSWORD_FILE", str(SECRET_FILE.with_name("initial-admin-password"))))
SMTP_PASSWORD_FILE = Path(os.environ.get("POS_SMTP_PASSWORD_FILE", str(SECRET_FILE.with_name("smtp-password"))))
CARDPOINTE_CONFIG = Path(os.environ.get("POS_CARDPOINTE_CONFIG", str(SECRET_FILE.with_name("cardpointe-config"))))
GOOGLE_KEYS_DIR = Path(os.environ.get("POS_GOOGLE_KEYS_DIR", str(SECRET_FILE.with_name("google-keys"))))
COOKIE = "pos_session"
LOGGER = getLogger(__name__)
SESSION_TTL = 7 * 24 * 3600

ARGON_HASH = HASH_FILE.read_text().strip() if HASH_FILE.exists() else None
if not SECRET_FILE.exists():
    SECRET_FILE.write_bytes(secrets.token_hex(32).encode())
    os.chmod(SECRET_FILE, 0o600)
SECRET = SECRET_FILE.read_bytes()

MONEY_RE = re.compile(r"-?[\d,]+\.?\d*")

ORDER_COLS = [
    "entity_id", "increment_id", "channel_suffix", "status", "detail_status",
    "created_at", "updated_at", "order_date_disp", "delivery_date", "delivery_date_disp",
    "delivery_status", "delivery_type", "order_type_code", "order_type",
    "customer_id", "customer_group", "customer_name", "customer_email", "guest_email_key",
    "billing_name", "shipping_name", "billing_addr_raw", "shipping_addr_raw",
    "shipping_information", "store_name", "currency", "payment_method", "payment_method_print",
    "print_status", "fsn_type", "fsn_id", "fsn_number", "fsn_status",
    "event", "event_reminder_status", "event_reminder_email_sent",
    "event_reminder_sms_status", "event_reminder_sms_send_date",
    "employee", "designer", "occasion", "ticket_printed", "printed_on",
    "has_ticket", "has_invoice", "has_workorder", "delivery_instructions", "card_message",
    "sender_lines", "sender_email", "sender_text", "recipient_lines", "recipient_email",
    "recipient_text", "cash_amount", "subtotal", "delivery_charge", "cc_fee", "tax",
    "wire_out_fee", "pos_discount", "grand_total", "base_grand_total", "total_paid",
    "total_refunded", "actions_view_href",
    "report_tax_rate", "tax_reported", "tips", "gift_card", "product_markup",
    "nontaxable_delivery", "product_total_reported", "grand_total_reported",
    "source", "selling_location_id", "fulfillment_location_id", "register_id", "house_account_due_date",
    "estimated_round_trip_miles", "pickup_time", "sender_phone_home", "sender_phone_cell", "tax_exempt_id",
]
INSERT_ORDER_SQL = (
    "INSERT INTO orders (%s) VALUES (%s)"
    % (", ".join(ORDER_COLS), ", ".join("?" for _ in ORDER_COLS))
)

CORRECTABLE = {"delivery_instructions", "card_message", "delivery_date", "pickup_time", "pickup_schedule",
               "billing_addr_raw", "shipping_addr_raw", "sender_text", "recipient_text",
               "sender_email", "recipient_email", "occasion", "sender_lines", "recipient_lines"}

STATUSES_DEFAULT = "Order Received|In Progress|Ready for Delivery|Out for Delivery|Taken/Delivered|Cancelled"

IMPORTED_WIRE_FEE = "live_wire_service_settings_groups_wire_out_fee_fields_wire_out_fee_amount"

CHECKOUT_SETTINGS = {
    "tax_rate": ("7.00", "Shop sales tax rate (%)", "percent"),
    "tax_delivery": ("0", "Apply shop sales tax to delivery charges", "bool"),
    "credit_card_fee_enabled": ("0", "Charge a credit-card fee", "bool"),
    "credit_card_fee_rate": ("0.00", "Credit-card fee (%)", "percent"),
    "tax_credit_card_fee": ("1", "Apply sales tax to credit-card fees", "bool"),
    "wire_service_fee": ("0.00", "Wire service fee ($)", "money"),
}
SETTING_DEFAULTS = {**login_themes.SETTINGS, **CHECKOUT_SETTINGS, **receipt_printing.SETTINGS, **order_ticket.SETTINGS,
                    **shop_branding.SETTINGS, **smtp_relay.SETTINGS, **delivery_routing.SETTINGS, **delivery_routing.STOREFRONT_WIRE_SETTINGS,
                    "auto_email_receipts": ("0", "Automatically email a receipt when a payment is received", "bool"),
                    "payment_settings_provider": ("cardpointe", "Payment processor", "text"),
                    "clover_register_mode": ("assigned", "Clover register routing", "text"),
                    network_access.KEY: (network_access.default_mode(), "Network access", "text"),
                    fsn.SETTING: ("0", "Enable Flower Shop Network", "bool"),
                    **order_notifications.SETTINGS,
                    wire_out.LIVE_SETTING: ("0", "Enable live FSN Wire-Out", "bool"),
                    fsn.ENVIRONMENT_SETTING: ("", "Flower Shop Network environment", "text")}

_PRINT_VIEWS = ("invoice", "workorder", "ticket")
_CSS_INLINE = None
CUSTOMER_DIRECTORY = receivables.CustomerDirectory()
GALLERY_MAX_FILES = 20
# Allow a full batch of maximum-sized images plus multipart headers and boundaries.
GALLERY_UPLOAD_LIMIT = GALLERY_MAX_FILES * proposal_images.MAX_IMAGE_BYTES + 1024 * 1024
CUSTOMER_CONTACTS = receivables.CustomerDirectory()
# Give filters and pagination independent read locks so a cold filter scan never
# queues a ticket or a list behind it.
ORDER_FILTERS = receivables.SnapshotReader()
ORDER_PAGES = receivables.SnapshotReader()


def close_order_readers():
    ORDER_FILTERS.close()
    ORDER_PAGES.close()
    CUSTOMER_DIRECTORY.close()


def get_db():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def get_rw():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def money(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return round(float(v), 2)
    s = str(v).strip()
    if not s:
        return None
    m = MONEY_RE.search(s.replace("%", ""))
    if not m:
        return None
    try:
        return round(float(m.group(0).replace(",", "")), 2)
    except ValueError:
        return None


def money2(v) -> float:
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return round(float(v), 2)
    m = MONEY_RE.search(str(v))
    if not m:
        return 0.0
    return round(float(m.group(0).replace(",", "")), 2)


def norm_email(e):
    e = (customer_email.without_placeholder(e) or "").strip().lower()
    return e or None


def jdump(o):
    return json.dumps(o, ensure_ascii=False) if o is not None else None


def esc(s):
    return _html.escape(str(s or ""))


def audit(con, tbl, row_id, field, old, new, actor=None, at=None):
    con.execute(
        "INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,?,?,?,?,?)",
        (at or now_iso(), actor or staff.actor(), tbl, str(row_id), field,
         None if old is None else str(old), None if new is None else str(new)))


def customer_address(profile):
    return customer_updates.mailing_address(profile)


def directions_origin(con, location=None):
    settings = read_settings(con, location=location)
    try:
        return delivery_routing.shop_address(settings)
    except ValueError:
        return None


def create_customer_record(con, profile):
    cid = int(con.execute("SELECT COALESCE(MAX(customer_id),0) FROM customers").fetchone()[0]) + 1
    con.execute("INSERT INTO customers(customer_id,name,email,phone,street,city,state,zip,company,country,source) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,'clone')",
                (cid, profile.get("name"), norm_email(profile.get("email")), profile.get("phone"),
                 profile.get("street"), profile.get("city"), profile.get("state"), profile.get("zip"),
                 profile.get("company"), profile.get("country")))
    contact = customer_updates.clean({key: profile.get(key) for key in ('phone_home', 'phone_cell', 'attention')})
    con.execute('UPDATE customers SET phone_home=?,phone_cell=?,attention=? WHERE customer_id=?',
                (contact['phone_home'], contact['phone_cell'], contact['attention'] or None, cid))
    profile = {**profile, 'attention': contact['attention']}
    if profile.get("street"):
        con.execute("INSERT INTO addresses(owner_kind,owner_id,kind,raw,street,city,state,zip) "
                    "VALUES ('customer',?,'billing',?,?,?,?,?)",
                    (str(cid), customer_address(profile), profile.get("street"), profile.get("city"),
                     profile.get("state"), profile.get("zip")))
    audit(con, "customers", cid, "customer", None, profile.get("name"))
    return cid


def snapshot_order(con, eid):
    o = dict(con.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone())
    o[order_ticket.ACK_FIELD] = order_ticket.saved_acknowledgment(con, eid)
    o["items"] = [dict(r) for r in con.execute(
        "SELECT * FROM order_items WHERE entity_id=? ORDER BY line_no", (eid,))]
    return o


def save_version(con, eid, actor, kind):
    con.execute(
        "INSERT INTO order_versions(entity_id,at,actor,kind,snapshot) VALUES (?,?,?,?,?)",
        (eid, now_iso(), actor, kind, jdump(snapshot_order(con, eid))))


def branch_id():
    user = staff.CURRENT.get()
    return user.location if user else 1


def record_location(con, table, field, pk, value):
    # Keep ticket access aligned with dispatch for older orders without a fulfillment store.
    location_sql = ("coalesce(fulfillment_location_id,selling_location_id,1)"
                    if table == "orders" and field == "fulfillment_location_id" else f"coalesce({field},1)")
    row = con.execute(f"SELECT {location_sql} FROM {table} WHERE {pk}=?", (value,)).fetchone()
    return row[0] if row else None


def authorize_request(request, user):
    action = request.scope["endpoint"].__name__
    permission = staff.ROUTES.get(action, "admin")
    values = request.path_params
    if action == "deliveries_day" and request.query_params.get("all") == "1" and user.allows("orders"):
        return True
    if not values.keys() & {"eid", "pid", "sid"}:
        if action == "api_financial_report" and values.get("name") in {
            "flagged-for-review", "imported-payments", "accounts-receivable"
        }:
            return user.admin or user.company_role == "bookkeeper"
        return staff.authorized(user, permission)
    with closing(get_db()) as con:
        if "eid" in values:
            eid = values["eid"]
            field = "selling_location_id"
            if permission == "production" or action in {"assign_delivery", "update_stop_instructions", "preview_transfer", "transfer_fulfillment"}:
                field = "fulfillment_location_id"
            if action == "confirm_ticket_printed" or action == "print_view" and values.get("view") in {"workorder", "ticket"}:
                field = "fulfillment_location_id"
            if request.method not in {"GET", "HEAD", "OPTIONS"} and order_removal.pending(con,eid) and action not in {"manage_order_removal", "preview_order_removal"}:
                return False
            if action in {"delete_order","manage_order_removal","correct_order","void_item","order_edit_save",
                          "order_payment_type_correct","order_payment_type_card","record_checkout_refund"} and split_payments.pending(con,eid):
                return False
            if action == "driver_outcome":
                return staff.authorized(user, permission)
            if action in {"collect_invoice", "invoice_for_collection"}:
                return user.location is not None and (user.allows("collect") or
                    action == "invoice_for_collection" and staff.authorized(user, "invoice_adjustment"))
            if request.method not in {"GET", "HEAD", "OPTIONS"} and action not in {"record_checkout_refund", "delete_order", "manage_order_removal", "preview_order_removal"}:
                if order_refunds.removed(con, eid):
                    return False
            if action == "record_checkout_refund":
                permission = "orders"
            if action in {"collection_adjustments", "adjust_invoice"}:
                return staff.authorized(user, permission)
            location = record_location(con, "orders", field, "entity_id", eid)
            if location is None:
                return user.admin
            if action in {"preview_transfer", "transfer_fulfillment"}:
                # The selling store retains ticket access after fulfillment moves.
                selling = record_location(con, "orders", "selling_location_id", "entity_id", eid)
                return (user.location == location or
                        (user.location == selling and user.allows("orders", selling)) or
                        (user.admin and user.location is None)) and user.allows("approvals", location)
            if permission == "reconcile":
                return user.location in (None, location) and staff.authorized(user, permission)
            if action in {"print_view", "confirm_ticket_printed"} and field == "fulfillment_location_id":
                return (user.allows("production", location) or user.allows("orders", location)) and (
                    user.location == location or user.admin and user.location is None)
            if action == "print_view":
                permission = "orders"
        elif "pid" in values:
            location = record_location(con, "proposals", "location_id", "entity_id", values["pid"])
            if location is None:
                return user.admin
        elif "sid" in values:
            location = record_location(con, "standing_orders", "location_id", "id", values["sid"])
            if location is None:
                return user.admin
    if user.location is not None and location != user.location:
        return False
    if user.location is None and not user.admin and permission not in {"reports", "account_history"}:
        return False
    if permission == "event_payments":
        return user.allows("events", location) and user.allows("sell", location)
    return user.allows(permission, location)


async def guard(request):
    user = staff.CURRENT.get()
    if user:
        expected = request.headers.get("x-pos-location")
        if expected is not None and expected != (str(user.location) if user.location is not None else "all"):
            return JSONResponse({"error": "The active location changed. Reload the POS."}, 409)
        expected_register = request.headers.get("x-pos-register")
        if expected_register is not None and expected_register != (str(user.register) if user.register is not None else "none"):
            return JSONResponse({"error": "The active register changed. Reload the POS."}, 409)
        if request.path_params.keys() & {"eid", "pid", "sid"}:
            allowed = await run_in_threadpool(authorize_request, request, user)
        else:
            allowed = authorize_request(request, user)
        if allowed:
            return None
        return JSONResponse({"error": "Access denied for this role or location."}, 403)
    target = str(request.url.path)
    if request.url.query:
        target += "?" + request.url.query
    url = quote(target, safe="/")
    return RedirectResponse(f"/login?next={url}" if url != "/" else "/login", 303)


def with_credits(page):
    return page.replace("<!-- site-credits -->", CREDITS_FOOTER)


LOGIN_PAGE = (APP / 'templates' / 'login.html').read_text(encoding='utf-8')

def sweep_terminal_print_jobs():
    try:
        with closing(get_rw()) as con, con:
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='terminal_print_jobs'").fetchone() is None:
                return
            con.execute("BEGIN IMMEDIATE")
            terminal_print_queue.sweep(con)
    except sqlite3.Error:
        LOGGER.warning("Could not clear expired terminal print jobs.")


@asynccontextmanager
async def app_lifespan(_app):
    def prepare_background_workers():
        with _migration_lock:
            initialize_locations(DB)
            if not DEMO_MODE:
                theme_recovery.startup(sys.modules[__name__])
    await run_in_threadpool(prepare_background_workers)
    if LIVE_DEMO:
        # Run only the local simulator. Real integration workers stay offline.
        if __package__:
            from . import demo_orders
        else:
            import demo_orders
        pos = sys.modules[__name__]
        jobs = await run_in_threadpool(demo_orders.start, pos)
        arrivals = asyncio.create_task(demo_orders.run(pos, jobs))
        try:
            yield
        finally:
            arrivals.cancel()
            await asyncio.gather(arrivals, return_exceptions=True)
            await run_in_threadpool(close_order_readers)
            await run_in_threadpool(CUSTOMER_CONTACTS.close)
        return
    async def printer_cleanup():
        while True:
            await run_in_threadpool(sweep_terminal_print_jobs)
            await asyncio.sleep(30)

    async def clock_addresses():
        while True:
            await asyncio.sleep(60)
            try:
                await run_in_threadpool(timeclock_location.retry_pending, sys.modules[__name__], int(time.time()))
            except (sqlite3.Error, OSError, ValueError):
                LOGGER.warning("Could not refresh pending timeclock addresses.")

    cleanup = asyncio.create_task(printer_cleanup())
    address_worker = asyncio.create_task(clock_addresses())
    wire_orders = asyncio.create_task(fsn_orders.run(sys.modules[__name__]))
    phone_alerts = asyncio.create_task(phone_notifications.run(sys.modules[__name__]))
    outbound_orders = asyncio.create_task(wire_out.run(sys.modules[__name__]))
    late_fee_worker = asyncio.create_task(late_fees.run(sys.modules[__name__]))
    review_worker = asyncio.create_task(storefront.storefront_marketing.run(sys.modules[__name__]))
    email_worker = asyncio.create_task(statement_email.run(sys.modules[__name__]))
    installments = asyncio.create_task(payment_requests.run(sys.modules[__name__]))
    try:
        yield
    finally:
        cleanup.cancel()
        address_worker.cancel()
        wire_orders.cancel()
        phone_alerts.cancel()
        outbound_orders.cancel()
        late_fee_worker.cancel()
        email_worker.cancel()
        installments.cancel()
        review_worker.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup
        with suppress(asyncio.CancelledError):
            await address_worker
        with suppress(asyncio.CancelledError):
            await wire_orders
        with suppress(asyncio.CancelledError):
            await phone_alerts
        with suppress(asyncio.CancelledError):
            await outbound_orders
        with suppress(asyncio.CancelledError):
            await late_fee_worker
        with suppress(asyncio.CancelledError):
            await email_worker
        with suppress(asyncio.CancelledError):
            await installments
        with suppress(asyncio.CancelledError):
            await review_worker
        await run_in_threadpool(close_order_readers)
        await run_in_threadpool(CUSTOMER_CONTACTS.close)


app = FastAPI(title="Flower Shop POS", docs_url=None, redoc_url=None, openapi_url=None, lifespan=app_lifespan)

NETWORK_SETUP_PATH = "/setup/network"
PASSWORD_CHANGE_PATH = "/password/change"
NETWORK_SETUP_PAGE = APP / "templates" / "network-setup.html"


def database_access(*, check_demo):
    with closing(get_db()) as con:
        con.execute("BEGIN")
        marked = demo.marked(con) if check_demo else False
        row = con.execute("SELECT value FROM settings WHERE key=?", (network_access.KEY,)).fetchone()
        if DEMO_MODE and marked and demo.live_sample(con) != LIVE_DEMO:
            return False, None, False
        return marked, row["value"] if row else None, (LIVE_DEMO or not DEMO_MODE) and storefront.live_enabled(con)


def request_on_lan(request):
    return bool(request.client and network_access.is_local(request.client.host))


def access_mode_error(request, mode):
    if mode not in (network_access.HTTPS, network_access.LAN_HTTP):
        return "Choose a supported network access mode.", 400
    if mode == network_access.LAN_HTTP and not request_on_lan(request):
        return "Choose local network mode from the shop’s network.", 403
    if mode == network_access.HTTPS and request.url.scheme != "https":
        return "Open the POS over HTTPS before requiring it.", 400
    return None


_migration_lock = Lock()


@lru_cache(maxsize=4)
def initialize_locations(path):
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if demo.marked(con) != DEMO_MODE or (DEMO_MODE and demo.live_sample(con) != LIVE_DEMO):
            return
        db_schema.initialize(con)
        if DEMO_MODE:
            if LIVE_DEMO:
                con.executemany("INSERT OR IGNORE INTO delivery_log_codes VALUES (?,?)",
                                [(uid, delivery_log.code_digest(SECRET, code)) for uid, code in demo.DRIVER_CODES.items()])
            else:
                demo.prepare(con)
            return
        owner_id = staff.seed_owner(con, INITIAL_PASSWORD_FILE, ARGON_HASH)
        if owner_id is not None:
            audit(con, "staff_accounts", owner_id, "created", None, "initial owner")
            if not ARGON_HASH:
                LOGGER.info("Initial POS administrator password is in %s", INITIAL_PASSWORD_FILE)


def current_staff(token):
    if not token:
        return None
    with closing(get_db()) as con:
        return staff.session(con, token)


@app.middleware("http")
async def staff_context(request: Request, call_next):
    if request.state.storefront_live and request.url.path in {
        "/static", "/static/", "/static/index.html", "/static/retail-register.html",
    }:
        destination = "/register" if request.url.path.endswith("retail-register.html") else storefront.pos_home(request)
        return RedirectResponse(destination, 303)
    if request.url.path.startswith("/static/"):
        return await call_next(request)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if (request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
                or origin is not None and origin != str(request.base_url).rstrip("/")):
            return JSONResponse({"error": "Submit this request from the POS."}, 403)
    if storefront.public_request(request):
        return await call_next(request)
    standalone = request.url.path.split("/", 2)[1] in ("delivery-log", "timeclock")
    def prepare():
        with _migration_lock:
            initialize_locations(DB)
        return None if standalone else current_staff(request.cookies.get(COOKIE))
    started = time.perf_counter()
    user = await run_in_threadpool(prepare)
    request.state.staff_ms = (time.perf_counter() - started) * 1000
    token = staff.CURRENT.set(user)
    try:
        if user and user.must_change_password and request.url.path not in {PASSWORD_CHANGE_PATH, "/login", "/logout"}:
            if request.url.path.startswith("/api/"):
                response = JSONResponse({"error": "Change your temporary password before using the POS.",
                                         "password_change_url": PASSWORD_CHANGE_PATH}, 403)
            else:
                response = RedirectResponse(PASSWORD_CHANGE_PATH, 303)
        else:
            response = await call_next(request)
        return response
    finally:
        staff.CURRENT.reset(token)


@app.middleware("http")
async def enforce_access_mode(request: Request, call_next):
    check_demo = DEMO_MODE or not request.url.path.startswith("/static/")
    try:
        marked, saved, website_live = await run_in_threadpool(database_access, check_demo=check_demo)
    except sqlite3.Error:
        return PlainTextResponse("Initialize the POS database before starting the service.", 503)
    if marked != DEMO_MODE:
        return PlainTextResponse("This database does not match the configured POS mode.", 503)
    if LIVE_DEMO:
        if not demo.live_allowed(request.method, request.url.path):
            return JSONResponse({"error": "This action is unavailable in the public demo."}, 403)
    elif DEMO_MODE:
        if not demo.allowed(request.method, request.url.path):
            return JSONResponse({"error": "This public demo allows viewing sample records only."}, 403)
        if request.url.path.startswith("/print/") and request.query_params.get("format") == "original":
            return JSONResponse({"error": "Archived documents are unavailable in the demo."}, 403)
    mode = network_access.default_mode() if saved is None else network_access.mode({network_access.KEY: saved})
    request.state.access_mode = mode
    request.state.network_setup_pending = saved is None
    request.state.storefront_live = website_live
    on_lan = request_on_lan(request)
    over_https = request.url.scheme == "https"
    if storefront.public_request(request):
        if not over_https:
            return PlainTextResponse("Open the website using its HTTPS address.", 403)
        return await call_next(request)
    access_allowed = on_lan if mode == network_access.LAN_HTTP else over_https
    if (request.url.path == delivery_log.ROOT or request.url.path.startswith(delivery_log.ROOT + "/")) and not over_https:
        return PlainTextResponse("Open the Delivery Log using its HTTPS address.", 403)
    if (request.url.path == "/timeclock" or request.url.path.startswith("/timeclock/")) and not over_https:
        return PlainTextResponse("Open Timeclock using its HTTPS address.", 403)
    # Before a mode is saved, only the setup page can cross the default policy.
    setup_route = request.url.path == NETWORK_SETUP_PATH
    landing_page = request.method == "GET" and request.url.path in ("/", "/pos", "/pos/", "/login")
    if saved is None and (setup_route or landing_page):
        if not (over_https or on_lan):
            return PlainTextResponse("Open the POS using its HTTPS address.", 403)
        if setup_route:
            return await call_next(request)
        return RedirectResponse(NETWORK_SETUP_PATH, 303, headers={"Cache-Control": "no-store"})
    if not access_allowed:
        message = ("The POS is available on the shop's local network." if mode == network_access.LAN_HTTP
                   else "Open the POS using its HTTPS address.")
        return PlainTextResponse(message, 403)
    return await call_next(request)


def network_setup_page(request, error="", status=200):
    content = NETWORK_SETUP_PAGE.read_text(encoding="utf-8")
    content = content.replace("%%HTTPS_DISABLED%%", "disabled" if request.url.scheme != "https" else "")
    content = content.replace("%%LAN_DISABLED%%", "disabled" if not request_on_lan(request) else "")
    content = content.replace("%%ERROR%%", f'<p class="error" role="alert">{esc(error)}</p>' if error else "")
    return HTMLResponse(with_credits(content), status_code=status, headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": "frame-ancestors 'none'; form-action 'self'",
    })


def save_initial_network_mode(mode):
    with closing(get_rw()) as con, con:
        _, label, kind = SETTING_DEFAULTS[network_access.KEY]
        result = con.execute(
            "INSERT INTO settings(key,value,label,kind) VALUES (?,?,?,?) ON CONFLICT(key) DO NOTHING",
            (network_access.KEY, mode, label, kind))
        if not result.rowcount:
            return False
        audit(con, "settings", network_access.KEY, network_access.KEY, None, mode)
        return True


def set_session_cookie(response, request, token, ttl=SESSION_TTL):
    response.set_cookie(COOKIE, token, max_age=ttl, httponly=True,
                        secure=request.url.scheme == "https", samesite="lax")
    return response


@app.get(NETWORK_SETUP_PATH)
async def network_setup_form(request: Request):
    if not request.state.network_setup_pending:
        return RedirectResponse("/login", 303)
    return network_setup_page(request)


@app.post(NETWORK_SETUP_PATH)
async def network_setup_save(request: Request):
    if not request.state.network_setup_pending:
        return RedirectResponse("/login", 303)
    if not await run_in_threadpool(reserve_auth_attempt, request.client.host if request.client else None):
        return network_setup_page(request, "Too many attempts. Try again later.", 429)
    form = await credential_form(request)
    mode = form.get("access_mode")
    if error := access_mode_error(request, mode):
        return network_setup_page(request, *error)
    account = await run_in_threadpool(verify_staff_credentials, form.get("username"), form.get("password"))
    if not account or account["company_role"] not in {"owner", "admin"}:
        await asyncio.sleep(1.5)
        return network_setup_page(request, "Enter the owner or administrator credentials.", 401)
    await run_in_threadpool(save_initial_network_mode, mode)
    return RedirectResponse("/login", 303)


def login_appearance(preview=None):
    with closing(get_db()) as con:
        settings = read_settings(con)
        zone = staff.location_time_zone(con, 1)
    return login_themes.appearance(settings, zone=zone, preview=preview)


def account_page(page, error="", status=200, *, preview=None, next_url=None):
    theme = login_appearance(preview)
    page = page.replace("%%ERR%%", esc(error)).replace("%%LOGIN_THEME%%", theme['theme']).replace(
        "%%LOGIN_BACKGROUND%%", theme['background']).replace("%%LOGIN_LABEL%%", esc(theme['label']))
    if isinstance(preview, str) and preview in login_themes.THEMES:
        page = page.replace('data-theme-preview="false"', 'data-theme-preview="true"')
    if next_url and page.count('action="/login"'):
        page = page.replace('action="/login"', f'action="/login?next={quote(next_url, safe="")}"', 1)
    return HTMLResponse(with_credits(page), status,
                        headers={"Content-Security-Policy": "frame-ancestors 'none'; default-src 'none'; "
                                 "style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'; "
                                 "form-action 'self'; base-uri 'none'; object-src 'none'"})


@app.get("/api/login-theme")
async def public_login_theme():
    # Public by design: this returns only a built-in appearance identifier and asset.
    return await run_in_threadpool(login_appearance)


@app.get("/login")
async def login_form(request: Request):
    user = staff.CURRENT.get()
    preview = request.query_params.get("theme")
    destination = staff_destination(request, request.query_params.get("next", ""))
    switching = LIVE_DEMO and request.query_params.get("switch") == "1"
    if user and not switching and not (user.admin and preview in login_themes.THEMES):
        return RedirectResponse(PASSWORD_CHANGE_PATH if user.must_change_password else destination, 303)
    if LIVE_DEMO:
        template = (APP / "templates" / "demo-login.html").read_text(encoding="utf-8")
        return account_page(demo.login_page(template, destination))
    if DEMO_MODE:
        return account_page(LOGIN_PAGE[:LOGIN_PAGE.index('<form method="post"')] +
                            '<form method="post" action="/demo/start"><h1>Flower Shop POS Demo</h1>'
                            '<p>Explore fictional orders, customers, and reports in this read-only demo.</p>'
                            '<button>Open demo</button></form></main></body></html>')
    return account_page(LOGIN_PAGE, preview=preview, next_url=destination)


def staff_destination(request, value):
    home = storefront.pos_home(request)
    if not value or len(value) > 1500 or "\\" in value or any(ord(char) < 32 for char in value):
        return home
    try:
        parsed = urlsplit(value)
    except ValueError:
        return home
    if parsed.scheme or parsed.netloc or not value.startswith("/") or value.startswith("//"):
        return home
    if parsed.path in {"/", "/pos", "/pos/", "/register"}:
        return (home if parsed.path == "/" else parsed.path) + ("?" + parsed.query if parsed.query else "")
    return home


def verify_staff_credentials(identifier, password):
    with closing(get_db()) as con:
        return staff.authenticate(con, identifier, password)


def reserve_auth_attempt(client):
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        return auth_throttle.reserve(con, client)


def login_staff(form):
    identifier = form.get("username")
    account = verify_staff_credentials(identifier, form.get("password"))
    if not account:
        return None
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        current = staff.login_account(con, identifier)
        if not current or current["id"] != account["id"] or current["password_hash"] != account["password_hash"]:
            return None
        ttl = staff.TEMPORARY_SESSION_TTL if current["must_change_password"] else SESSION_TTL
        return staff.new_session(con, account["id"], ttl), ttl


@app.post("/demo/start")
async def start_demo(request: Request):
    if not DEMO_MODE:
        return Response(status_code=404)
    if not await run_in_threadpool(reserve_auth_attempt, request.client.host if request.client else None):
        return PlainTextResponse("Too many attempts. Try again later.", 429)
    role = request.query_params.get("role", "staff")
    # Keep the original quick-start URL for storefront order review. Admin
    # sign-in always goes through the credential form and the POS verifier.
    if LIVE_DEMO and role != "staff" and role not in demo.STANDALONE:
        return PlainTextResponse("Choose a demo login.", 400)
    return open_demo_role(request, role)


def open_demo_role(request, role):
    standalone = LIVE_DEMO and role in demo.STANDALONE
    ttl = 3600 if LIVE_DEMO else demo.SESSION_TTL
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if LIVE_DEMO:
            if not demo.live_sample(con):
                return Response(status_code=503)
            con.execute("DELETE FROM staff_sessions WHERE digest=?", (staff.digest(request.cookies.get(COOKIE, "")),))
        if not standalone:
            identity = demo.pos_id(con, role) if LIVE_DEMO else demo.visitor_id(con)
            token = staff.new_session(con, identity, ttl)
    destination = staff_destination(request, request.query_params.get("next", "")) if LIVE_DEMO else "/"
    response = RedirectResponse(demo.STANDALONE[role] if standalone else destination, 303)
    if LIVE_DEMO:
        response.delete_cookie(delivery_log.COOKIE, path=delivery_log.ROOT, secure=True)
        response.delete_cookie("__Secure-timeclock", path="/timeclock", secure=True)
    if standalone:
        response.delete_cookie(COOKIE)
        return response
    return set_session_cookie(response, request, token, ttl)


@app.post("/login")
async def login(request: Request):
    destination = staff_destination(request, request.query_params.get("next", ""))
    if request.state.network_setup_pending:
        return RedirectResponse(NETWORK_SETUP_PATH, 303)
    if not await run_in_threadpool(reserve_auth_attempt, request.client.host if request.client else None):
        return account_page(LOGIN_PAGE, "Too many attempts. Try again later.", 429, next_url=destination)
    form = await credential_form(request)
    if LIVE_DEMO:
        verified = await run_in_threadpool(verify_staff_credentials, form.get("username"), form.get("password"))
        for role, (uid, *_) in demo.POS_USERS.items():
            if verified and verified["id"] == uid:
                return open_demo_role(request, role)
        return PlainTextResponse("Choose a demo POS login.", 401)
    session = await run_in_threadpool(login_staff, form)
    if not session:
        await asyncio.sleep(1.5)
        return account_page(LOGIN_PAGE, "Sign-in details were incorrect.", 401, next_url=destination)
    token, ttl = session
    destination = PASSWORD_CHANGE_PATH if ttl == staff.TEMPORARY_SESSION_TTL else destination
    return set_session_cookie(RedirectResponse(destination, 303), request, token, ttl)


PASSWORD_CHANGE_PAGE = LOGIN_PAGE[:LOGIN_PAGE.index('<form method="post"')] + """
<form method="post" action="/password/change">
  <h1>Change your temporary password</h1>
  <p>Choose a new password of at least 6 characters before opening the POS.</p>
  <label>Temporary password <input name="current_password" type="password" autocomplete="current-password" required></label>
  <label>New password <input name="password" type="password" autocomplete="new-password" minlength="6" maxlength="256" required></label>
  <label>Confirm new password <input name="confirmation" type="password" autocomplete="new-password" minlength="6" maxlength="256" required></label>
  <div class="err" role="alert">%%ERR%%</div>
  <button>Change password and continue</button>
  <button type="submit" formaction="/logout" formnovalidate>Sign out</button>
</form></main><!-- site-credits --></body></html>"""


def update_staff_password(user, current_password, password, *, temporary_only=False):
    staff.validate_identity(user.username, user.name, password)
    account = verify_staff_credentials(user.username, current_password)
    if not account or account["id"] != user.id:
        raise ValueError("Current password is incorrect.")
    if password == current_password:
        raise ValueError("Choose a password different from your current password.")
    if temporary_only and not account["must_change_password"]:
        raise ValueError("The temporary password has already been changed. Sign in again.")
    password_hash = staff.PASSWORDS.hash(password)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        updated = con.execute("""UPDATE staff_accounts SET password_hash=?,must_change_password=0
                                 WHERE id=? AND active=1 AND password_hash=?""",
                              (password_hash, user.id, account["password_hash"]))
        if not updated.rowcount:
            raise ValueError("The account changed. Sign in again.")
        con.execute("DELETE FROM staff_sessions WHERE staff_id=?", (user.id,))
        audit(con, "staff_accounts", user.id, "password_changed", None, True)
        return staff.new_session(con, user.id, SESSION_TTL, location=user.location, register=user.register)


@app.get(PASSWORD_CHANGE_PATH)
async def password_change_form(request: Request):
    user = staff.CURRENT.get()
    if not user or not user.must_change_password:
        return RedirectResponse(storefront.pos_home(request) if user else "/login", 303)
    return account_page(PASSWORD_CHANGE_PAGE)


@app.post(PASSWORD_CHANGE_PATH)
async def password_change(request: Request):
    user = staff.CURRENT.get()
    if not user or not user.must_change_password:
        return RedirectResponse(storefront.pos_home(request) if user else "/login", 303)
    form = await credential_form(request)
    password = form.get("password") or ""
    if password != form.get("confirmation"):
        return account_page(PASSWORD_CHANGE_PAGE, "The new passwords do not match.", 400)
    try:
        token = await run_in_threadpool(update_staff_password, user, form.get("current_password"), password, temporary_only=True)
    except ValueError as exc:
        return account_page(PASSWORD_CHANGE_PAGE, str(exc), 400)
    if user.company_role == "owner" and user.username == staff.BOOTSTRAP_USERNAME and not ARGON_HASH:
        try:
            INITIAL_PASSWORD_FILE.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("Could not remove the expired POS initial password file.")
    return set_session_cookie(RedirectResponse(storefront.pos_home(request), 303), request, token)


@app.post("/logout")
async def logout(request: Request):
    if staff.CURRENT.get():
        with closing(get_rw()) as con, con:
            con.execute("DELETE FROM staff_sessions WHERE digest=?", (staff.digest(request.cookies[COOKIE]),))
    resp = RedirectResponse("/login", 303)
    resp.delete_cookie(COOKIE)
    return resp


# ------------------------------------------------------------- read APIs ----
@app.exception_handler(site_search.CardSearchError)
async def invalid_card_search(request: Request, exc: site_search.CardSearchError):
    return JSONResponse({"error": str(exc)}, exc.status)


@app.get("/api/orders")
async def api_orders(request: Request):
    redir = await guard(request)
    return redir or await run_in_threadpool(order_list, request.query_params)


def order_list_query(con, p):
    # Both the page and bulk selection run in a single read transaction. Skip
    # expensive normalization of every archive reference if nothing was rejected.
    rejected = fsn_orders.rejected_order() if con.execute(
        "SELECT 1 FROM fsn_orders WHERE state='rejected' LIMIT 1").fetchone() else "0"
    sql = (f"SELECT entity_id, increment_id, channel_suffix, {DISPLAY_ORDER_STATUS_SQL} AS detail_status, created_at, "
           "delivery_date, customer_name, customer_email, shipping_name AS recipient_name, "
           f"{order_intake.EFFECTIVE_TYPE_SQL} AS order_type, employee, designer, "
           "CASE WHEN source = 'clone' THEN COALESCE(pos_cents(grand_total),pos_cents(base_grand_total)) "
           "ELSE COALESCE(pos_cents(base_grand_total),pos_cents(grand_total)) END / 100.0 AS grand_total, "
           f"selling_location_id, fulfillment_location_id, payment_method_print, has_invoice, has_ticket, has_workorder, source, "
           f"{order_ticket.PRINTED_SQL} AS ticket_is_printed, status AS stored_status, "
           "orders.detail_status AS stored_detail_status, "
           "coalesce((SELECT max(v.id) FROM order_versions v WHERE v.entity_id=orders.entity_id),0) AS status_version_id "
           f"FROM orders WHERE 1=1 AND entity_id NOT IN (SELECT entity_id FROM refunded_order_removals) "
           f"AND NOT {rejected} AND coalesce(order_type,'') <> 'House Account / Late Fee'")
    args = []
    if branch_id() is not None:
        sql += " AND coalesce(selling_location_id,1)=?"
        args.append(branch_id())
    if p.get("status"):
        sql += f" AND {DISPLAY_ORDER_STATUS_SQL} = ?"
        args.append(p["status"])
    if p.get("type"):
        sql += f" AND {order_intake.EFFECTIVE_TYPE_SQL} = ?"
        args.append(p["type"])
    if p.get("channel"):
        sql += " AND channel_suffix = ?"
        args.append(p["channel"])
    if p.get("employee"):
        sql += " AND employee = ?"
        args.append(p["employee"])
    if p.get("designer"):
        sql += " AND designer = ?"
        args.append(p["designer"])
    if p.get("date_from"):
        sql += " AND created_at >= ?"
        args.append(p["date_from"])
    if p.get("date_to"):
        sql += " AND created_at < date(?, '+1 day')"
        args.append(p["date_to"])
    cards, only = site_search.card_filter(con, staff.CURRENT.get(), p.get("q"))
    terms = []
    if p.get("q") and not only:
        like = f"%{p['q']}%"
        terms.append("increment_id LIKE ? OR customer_name LIKE ? OR customer_email LIKE ? OR shipping_name LIKE ? OR card_message LIKE ?")
        args.extend([like] * 5)
    if cards or only:
        terms.append("entity_id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(sorted(cards)))
    if terms:
        sql += " AND (" + " OR ".join(terms) + ")"
    if p.get("payment_review") == "missing":
        # Narrow by store and the other search criteria before checking balances.
        # A saved tender label by itself does not establish that money changed hands.
        candidates = [row["entity_id"] for row in con.execute(sql + """
            AND source='clone' AND (payment_method IN ('cash','check','credit_card') OR payment_method GLOB 'custom-*')
            AND coalesce(is_draft,0)=0 AND coalesce(total_paid,0)=0 AND coalesce(total_refunded,0)=0
            AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.entity_id=orders.entity_id)
            AND NOT EXISTS (SELECT 1 FROM quick_ticket_entries q WHERE q.entity_id=orders.entity_id)
            AND NOT EXISTS (SELECT 1 FROM invoice_collections c WHERE c.entity_id=orders.entity_id)
            AND NOT EXISTS (SELECT 1 FROM invoice_adjustments a WHERE a.entity_id=orders.entity_id)
        """, args)]
        entries = financials.OrderLedger(con, entity_ids=candidates).entries if candidates else {}
        matches = [eid for eid in candidates if (entry := entries[eid])["kind"] == "Invoice"
                   and entry["included"] and not entry["house"] and not entry["flags"]
                   and entry["paid"] == 0 and (entry["due"] or 0) > 0]
        sql += " AND entity_id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(matches))
    return sql, args, cards


def order_status_revision(status, detail_status, version, delivery_recorded=False):
    fields = [status, detail_status, version]
    # A driver can log proof without writing an order version. Require a fresh
    # Today selection before correcting an order that now has a delivery record.
    if delivery_recorded:
        fields.append("delivery recorded")
    return hashlib.sha256(jdump(fields).encode()).hexdigest()


def add_status_revision(row):
    row["status_revision"] = order_status_revision(
        row.pop("stored_status"), row.pop("stored_detail_status"), row.pop("status_version_id"), row.get("delivery_recorded"))


@contextmanager
def order_page_snapshot(params):
    # Free-text scans and payment reviews can take much longer than paging.
    # Keep them off the shared connection, and never retain their predicates.
    if params.get("q") or params.get("payment_review"):
        with closing(get_db()) as con:
            con.execute("BEGIN")
            yield con, {}
    else:
        with ORDER_PAGES.read(DB) as con:
            yield con, ORDER_PAGES.cache


def order_list(p):
    sort_map = {"order": "CAST(substr(increment_id,1,11) AS INTEGER)", "created": "created_at",
                "delivery": "delivery_date", "customer": "customer_name COLLATE NOCASE",
                "recipient": "shipping_name COLLATE NOCASE",
                "status": "detail_status", "type": "order_type", "total": "grand_total",
                "employee": "employee COLLATE NOCASE", "designer": "designer COLLATE NOCASE"}
    sort = sort_map.get(p.get("sort", "order"), sort_map["order"])
    direction = "ASC" if (p.get("dir") or "").upper() == "ASC" else "DESC"
    try:
        page = max(1, int(p.get("page", 1)))
        size = min(250, max(5, int(p.get("pageSize", 50))))
    except ValueError:
        page, size = 1, 50
    with order_page_snapshot(p) as (con, counts):
        con.create_function("pos_cents", 1, financials.cents, deterministic=True)
        sql, args, cards = order_list_query(con, p)
        where = sql[sql.index("WHERE 1=1"):]
        # Includes the selling location. Re-read page contents and permissions.
        key = (where, tuple(args))
        total = counts.get(key)
        if total is None:
            total = con.execute("SELECT COUNT(*) FROM orders " + where, args).fetchone()[0]
            if len(counts) < 64:
                counts[key] = total
        offset = (page - 1) * size
        rows = [] if offset >= total else [dict(r) for r in con.execute(
            sql + f" ORDER BY {sort} {direction} NULLS LAST, entity_id DESC LIMIT ? OFFSET ?", (*args, size, offset))]
        user = staff.CURRENT.get()
        column_preferences = staff.order_columns_view(con, user.id if user else None)
        if user and user.allows("account_history"):
            customer_accounts.add_order_account_links(con, rows)
        states = wire_out.list_states(con, [row["entity_id"] for row in rows])
        for row in rows:
            add_status_revision(row)
            if row["entity_id"] in cards:
                row["card_match"] = True
            row["wire_out_status"] = states.get(row["entity_id"])
    return {"total": total, "page": page, "pageSize": size, "rows": rows, "column_preferences": column_preferences}


BULK_ORDER_LIMIT = 10000


@app.get("/api/orders/status-selection")
async def order_status_selection(request: Request):
    if denied := await guard(request):
        return denied
    return await run_in_threadpool(matching_order_status_selection, request.query_params)


def matching_order_status_selection(params):
    # Use the exact list filters and exclusions; pagination never narrows "all".
    with closing(get_db()) as con:
        con.execute("BEGIN")
        con.create_function("pos_cents", 1, financials.cents, deterministic=True)
        sql, args, _ = order_list_query(con, params)
        rows = [dict(row) for row in con.execute(
            sql + " ORDER BY entity_id LIMIT ?", (*args, BULK_ORDER_LIMIT + 1))]
        if len(rows) > BULK_ORDER_LIMIT:
            return JSONResponse({"error": "More than 10,000 orders match. Narrow the filters before selecting all."}, 400)
        for row in rows:
            add_status_revision(row)
        return {"rows": [{key: row[key] for key in ("entity_id", "increment_id", "status_revision")} for row in rows],
                "total": len(rows)}


@app.get("/api/filters")
async def api_filters(request: Request):
    redir = await guard(request)
    return redir or await run_in_threadpool(order_filter_options)


def order_filter_options():
    with ORDER_FILTERS.read(DB) as con:
        if "options" not in ORDER_FILTERS.cache:
            ORDER_FILTERS.cache["options"] = read_order_filters(con)
        return ORDER_FILTERS.cache["options"]


def read_order_filters(con):
    one = lambda sql: [r[0] for r in con.execute(sql) if r[0] is not None]
    return {"statuses": one(f"SELECT DISTINCT {DISPLAY_ORDER_STATUS_SQL} FROM orders ORDER BY 1"),
            "types": one(f"SELECT DISTINCT {order_intake.EFFECTIVE_TYPE_SQL} FROM orders ORDER BY 1"),
            "employees": one("SELECT DISTINCT employee FROM orders WHERE employee IS NOT NULL ORDER BY 1"),
            "designers": one("SELECT DISTINCT designer FROM orders WHERE designer IS NOT NULL ORDER BY 1"),
            "channels": one("SELECT DISTINCT channel_suffix FROM orders ORDER BY 1")}


@app.get("/api/order/{eid}")
async def api_order(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(order_detail, eid)


def order_detail(eid):
    with CUSTOMER_DIRECTORY.read(DB) as con:
        o = con.execute(f"SELECT *,{order_intake.EFFECTIVE_TYPE_SQL} AS effective_type,{order_ticket.PRINTED_SQL} AS ticket_is_printed FROM orders "
                        f"WHERE entity_id=? AND NOT {fsn_orders.rejected_order()}", (eid,)).fetchone()
        user = staff.CURRENT.get()
        removed = o is not None and order_refunds.removed(con, eid)
        if o is None or removed and not (user and user.admin):
            return JSONResponse({"error": "Order not found."}, 404)
        out = dict(o)
        out["fulfillment_location_id"] = out["fulfillment_location_id"] or out["selling_location_id"] or 1
        out["order_type"] = out.pop("effective_type")
        out["fulfillment_date"] = financials.date_text(out["delivery_date"]) or financials.date_text(out["delivery_date_disp"])
        checks = con.execute("SELECT DISTINCT check_number FROM payments WHERE entity_id=? AND source='clone' AND amount>0 AND check_number IS NOT NULL ORDER BY id", (eid,)).fetchall()
        out["check_number"] = ", ".join(row[0] for row in checks) or None
        cash_row = con.execute("SELECT sum(cash_received_cents),sum(cash_tender_cents),sum(cash_change_cents) FROM payments WHERE entity_id=? AND source='clone' AND cash_received_cents IS NOT NULL", (eid,)).fetchone()
        if cash_row[0] is not None:
            out.update(zip(cash_tender.FIELDS, cash_row))
        credit = con.execute("SELECT coalesce(sum(cents),0) FROM store_credit_entries WHERE source_key=?", (f"order:{eid}",)).fetchone()[0]
        out["store_credit_issued"] = credit / 100
        out["wire_out"] = wire_out.public(con, eid)
        out["fsn_reference"] = fsn_reference.public(con, o)
        if out["payment_method"] == "fsn-provider":
            delivery_sync = con.execute("SELECT delivered_day,confirmed_at FROM fsn_orders WHERE entity_id=?", (eid,)).fetchone()
            out["fsn_delivery_status"] = ("Confirmed in FSN" if delivery_sync and delivery_sync["confirmed_at"] else
                                          "Waiting for FSN confirmation" if delivery_sync and delivery_sync["delivered_day"] else None)
        out[order_ticket.ACK_FIELD] = order_ticket.saved_acknowledgment(con, eid)
        accepted = con.execute("""SELECT json_extract(coalesce(s.checkout, r.details), '$.acknowledgments')
            FROM web_order_decisions d
            LEFT JOIN storefront_payment_sessions s ON d.source='card' AND s.request_key=d.request_key
            LEFT JOIN storefront_requests r ON d.source='request' AND r.request_key=d.request_key
            WHERE d.order_id=? AND d.status='accepted'""", (eid,)).fetchone()
        if accepted and accepted[0]:
            out["website_acknowledgments"] = json.loads(accepted[0])
        out["delivery_completion"] = delivery_log.delivery_record(con, eid)
        if out["delivery_completion"] and "delivery_day" in out["delivery_completion"] and not removed and not any(
            (out[key] or "").strip().lower() in financials.CANCELLED for key in ("status", "detail_status")
        ):
            out["detail_status"] = "Taken/Delivered"
        ledger = financials.OrderLedger(con, entity_id=eid,
                                       reference_index=CUSTOMER_DIRECTORY.ticket_references(con, o["increment_id"]))
        entry = ledger.entries[eid]
        out["financial"] = financials.public_money(financials.ledger_record(entry))
        if entry["source"] != "clone" and entry["flags"]:
            issues = reconciliation.Issues(con, ledger, entity_id=eid).for_order(entry)
            out["financial"]["resolved_flags"] = [issue["flag"] for issue in issues if issue["outcome"] == "resolved"]
        if entry["house"] and entry["included"] and entry["kind"] == "Invoice" and entry["invoice_total"] > 0:
            key = CUSTOMER_DIRECTORY.directory(con).order_accounts.get(eid)
            balances = CUSTOMER_DIRECTORY.account_report(con, key)
            invoice = (balances if balances is not None else receivables.Receivables(con, ledger)).invoice(eid)
            if invoice:
                out["billing_account_key"] = invoice["account_key"]
                out["billing_account_name"] = invoice["name"]
                out["billing_review_reason"] = invoice["review_reason"]
                amounts = {"due": invoice["open_balance"], "collections": invoice["collected"],
                           "written_off": invoice["written_off"]}
                out["financial"].update({key: value / 100 if value is not None else None for key, value in amounts.items()})
                out["financial"]["balance_verified"] = invoice["verified_at"] is not None
        out["can_link_customer"] = not con.execute(
            "SELECT 1 FROM customers WHERE customer_id=?", (o["customer_id"],)).fetchone()
        assigned_id = customer_accounts.order_links(con).get(eid)
        if assigned_id is not None:
            primary_id = customer_accounts.links(con).get(assigned_id, assigned_id)
            buyer = con.execute("SELECT customer_id,name FROM customers WHERE customer_id=?", (primary_id,)).fetchone()
            out["linked_customer"] = dict(buyer) if buyer else None
        billing_customer_id = (out.get("linked_customer") or {}).get("customer_id", o["customer_id"])
        buyer = con.execute("SELECT company,phone,email FROM customers WHERE customer_id=?", (billing_customer_id,)).fetchone()
        out["billing_company"] = buyer["company"] if buyer else None
        out["receipt_email"] = customer_email.without_placeholder(buyer["email"] if buyer else o["customer_email"])
        out["contact_display"] = {}
        pickup = order_intake.is_pickup(out)
        out["pickup_schedule"] = order_intake.pickup_schedule(out) if pickup else None
        for role in ("sender", "recipient"):
            contact = print_contacts.order_contact(out, role)
            out["contact_display"][role] = "\n".join(contact.postal + contact.channels)
            if role == "sender" and not out[order_ticket.ACK_FIELD]:
                acknowledgment = order_ticket.automatic_acknowledgment(out, contact, buyer["phone"] if buyer else None)
                if acknowledgment:
                    out[order_ticket.ACK_FIELD] = acknowledgment
                    out["sympathy_acknowledgment_automatic"] = True
        out["items"] = [dict(r) for r in con.execute(
            "SELECT line_no,name,variant,recipe,category,sku,product_id,qty,price,subtotal,tax,"
            "discount,row_total,catalog_price,voided FROM order_items WHERE entity_id=? ORDER BY line_no", (eid,))]
        out["items"] = fsn_orders.ticket_items(out["items"], out.get("fsn_reference"))
        out["notes"] = [dict(r) for r in con.execute(
            "SELECT ts,kind,text,actor,source FROM notes WHERE entity_id=? ORDER BY source<>'archive',id", (eid,))]
        if __package__:
            from . import payment_details
        else:
            import payment_details
        out["payments"] = [payment_details.decorate_payment(con, {**row, "method_label": payment_types.label(con, row["method"])}) for row in con.execute(
            "SELECT id,method,amount,raw,note,paid_at,check_number,cash_received_cents,cash_tender_cents,cash_change_cents FROM payments WHERE entity_id=? ORDER BY id", (eid,))]
        cards = gateway_attempts.card_display.payment_labels(con, eid)
        if cards:
            out["card_labels"] = list(dict.fromkeys(cards.values()))
            for payment in out["payments"]:
                if payment["id"] in cards:
                    payment["method_label"] += " · " + cards[payment["id"]]
        out["checkout_refundable"] = []
        out["removed"] = removed
        out["removal_pending"] = order_removal.pending(con,eid)
        out["removal_receipt"] = order_removal.receipt(con,eid)
        out["can_request_removal"] = bool(user and user.allows('orders') and not removed)
        out["can_delete"] = bool(user and user.admin and not removed and (
            not has_recorded_financial_activity(con, eid) or order_refunds.can_cancel(con, o)))
        out["refund_collections"] = []
        if (user and user.location and user.register and not removed and not o["is_draft"]
                and not financials.is_cancelled(o["status"], o["detail_status"])):
            split_labels = {p['id']:p['label'] for p in split_payments.history(con,eid)} if o['payment_method']=='split' else {}
            out["checkout_refundable"] = [
                {**row, "label": (f"{split_labels[row['id']]} · Payment #{row['id']}" if row['id'] in split_labels
                                  else payment_types.label(con, row["method"])),
                 "gateway_linked":gateway_checkout.linked_payment(con,row["id"]),
                 "clover":bool(clover_cloud.installed(con) and con.execute(
                    "SELECT 1 FROM clover_sales WHERE payment_id=?",(row["id"],)).fetchone())}
                for row in order_refunds.refundable(con, eid, user.location)
            ]
            out["refund_collections"] = [
                {**row, "label": payment_types.label(con, row["method"]),
                 "gateway_linked":bool(con.execute("""SELECT 1 FROM invoice_collections c
                    JOIN gateway_payment_attempts g ON g.ledger_key='account:' || c.account_request_key
                    WHERE c.id=?""",(row["id"],)).fetchone())}
                for row in order_refunds.refundable_collections(con, eid, user.location)
            ]
        out["addresses"] = [dict(r) for r in con.execute(
            "SELECT kind,raw,street,city,state,zip FROM addresses WHERE owner_kind='order' AND owner_id=?",
            (str(eid),))]
        out["directions_origin"] = directions_origin(con, out["fulfillment_location_id"] or 1)
        out["directions_destination"] = None if pickup else (out["shipping_addr_raw"] or "").strip() or None
        out["audit"] = [dict(r) for r in con.execute(
            "SELECT at,actor,tbl,row_id,field,old,new FROM audit_log WHERE tbl='orders' AND row_id=? ORDER BY id DESC",
            (str(eid),))]
        out["versions"] = [dict(r) for r in con.execute(
            "SELECT at,actor,kind FROM order_versions WHERE entity_id=? ORDER BY id DESC", (eid,))]
        return out


@app.get("/api/order/{eid}/audit")
async def order_audit(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        a = [dict(r) for r in con.execute(
            "SELECT at,actor,tbl,row_id,field,old,new FROM audit_log WHERE tbl='orders' AND row_id=? ORDER BY id DESC",
            (str(eid),))]
        user = staff.CURRENT.get()
        a[:0] = gateway_attempts.card_display.audit_rows(con, eid, admin=bool(user and user.admin))
        v = [dict(r) for r in con.execute(
            "SELECT at,actor,kind FROM order_versions WHERE entity_id=? ORDER BY id DESC", (eid,))]
    finally:
        con.close()
    return JSONResponse({"audit": a, "versions": v}, headers={"Cache-Control": "private, no-store"})


@app.get("/api/billing")
async def api_billing(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        return financials.vendor_history(con)
    finally:
        con.close()


CATALOG_FIELDS = "fn_id,sku,name,price,cost,category,stock_status,stock_quantity"


@app.get("/api/catalog")
async def api_catalog(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(catalog_page, request.query_params)


def catalog_page(params):
    query = (params.get("q") or "").strip()
    category = (params.get("category") or "").strip()
    bucket = params.get("bucket", "active")
    if bucket not in ("active", "disabled"):
        return JSONResponse({"error": "Choose an active or disabled product view."}, 400)
    clauses, args = ["COALESCE(disabled,0)=?"], [1 if bucket == "disabled" else 0]
    if category:
        clauses.append("COALESCE(NULLIF(category,''),'(none)') = ?")
        args.append(category)
    if query:
        clauses.append("(name LIKE ? OR sku LIKE ? OR category LIKE ?)")
        args.extend([f"%{query}%"] * 3)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    sort = " ORDER BY name COLLATE NOCASE, sku, rowid"
    with closing(get_db()) as con:
        if "page" not in params:
            products = [dict(r) for r in con.execute(f"SELECT {CATALOG_FIELDS} FROM catalog{where}{sort} LIMIT 100", args)]
            return storefront.add_catalog_details(con, products)
        try:
            page = max(1, int(params["page"]))
        except ValueError:
            return JSONResponse({"error": "Choose a valid catalog page."}, 400)
        con.execute("BEGIN")
        total = con.execute(f"SELECT count(*) FROM catalog{where}", args).fetchone()[0]
        size = 50
        page = min(page, max(1, (total + size - 1) // size))
        rows = [dict(r) for r in con.execute(
            f"SELECT rowid AS id,{CATALOG_FIELDS} FROM catalog{where}{sort} LIMIT ? OFFSET ?",
            (*args, size, (page - 1) * size))]
        storefront.add_catalog_details(con, rows)
    return {"rows": rows, "total": total, "page": page, "pageSize": size}


def catalog_fields(body):
    if not isinstance(body, dict):
        raise ValueError("Send the product details.")
    read_text = proposal_contracts.text
    if body.get("price") is None or not str(body["price"]).strip():
        raise ValueError("Enter a product price.")
    price = float(order_pricing.amount(body["price"], "Price"))
    cost = body.get("cost")
    stock_status = body.get("stock_status")
    if stock_status is not None and stock_status not in ("untracked", "in-stock", "out-of-stock"):
        raise ValueError("Choose a valid stock status.")
    quantity = body.get("stock_quantity")
    if quantity is not None and quantity != "":
        if isinstance(quantity, bool) or (str(quantity) != '-1' and (not str(quantity).isascii() or not str(quantity).isdigit() or len(str(quantity)) > 7)):
            raise ValueError("Enter -1 for unlimited, or a whole number for on-hand quantity.")
        quantity = int(quantity)
    else:
        quantity = None
    return {"sku": read_text(body.get("sku"), "Product SKU", 120, required=True),
            "name": read_text(body.get("name"), "Product name", 240, required=True),
            "price": price,
            "cost": float(order_pricing.amount(cost, "Cost")) if cost is not None and str(cost).strip() else None,
            "category": read_text(body.get("category"), "Category", 120) or None,
            "stock_status": stock_status, "stock_quantity": quantity,
            **({"recipe": read_text(body.get("recipe"), "Staff recipe", 12000)} if "recipe" in body else {})}


@app.post("/api/catalog")
async def create_catalog_product(request: Request):
    return await save_catalog_product(request)


@app.put("/api/catalog/products/{product_row}")
async def edit_catalog_product(product_row: int, request: Request):
    return await save_catalog_product(request, product_row)


async def save_catalog_product(request, product_row=None):
    redir = await guard(request)
    if redir:
        return redir
    try:
        body = await json_object(request, STANDARD_JSON_LIMIT)
        product = catalog_fields(body)
        if product_row is not None and any(
            field not in body or (body[field] is not None and not isinstance(body[field], str))
            for field in ("original_sku", "original_fn_id")
        ):
            raise ValueError("Reload the catalog and choose a product to edit.")
    except (ValueError, DecimalException) as exc:
        return JSONResponse({"error": str(exc)}, 400)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        old = None
        if product_row is not None:
            old = con.execute(f"SELECT {CATALOG_FIELDS},disabled,recipe FROM catalog WHERE rowid=? AND sku IS ? AND fn_id IS ?",
                              (product_row, body.get("original_sku"), body.get("original_fn_id"))).fetchone()
            if old is None:
                return JSONResponse({"error": "This product changed or was deleted. Reload the catalog and try again."}, 409)
            expected = body.get("expected_product")
            if expected is not None and (not isinstance(expected, dict) or any(
                key not in expected or expected[key] != old[key] for key in CATALOG_FIELDS.split(",")
            )):
                return JSONResponse({"error": "This product changed. Reload it before saving."}, 409)
            if isinstance(expected, dict) and "recipe" in expected and expected["recipe"] != old["recipe"]:
                return JSONResponse({"error": "The product recipe changed. Reload it before saving."}, 409)
        if con.execute("SELECT 1 FROM catalog WHERE sku=? COLLATE NOCASE AND (? IS NULL OR rowid<>?)",
                       (product["sku"], product_row, product_row)).fetchone():
            return JSONResponse({"error": "A product with this SKU already exists."}, 409)
        product["stock_status"] = product["stock_status"] or (old["stock_status"] if old else "untracked")
        if "stock_quantity" not in body and old:
            product["stock_quantity"] = old["stock_quantity"]
        if "recipe" not in product:
            product["recipe"] = old["recipe"] if old else ""
        if old:
            try:
                inventory_reservations.protect_catalog_change(con, old["sku"], new_sku=product["sku"], quantity=product["stock_quantity"])
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 409)
        values = (product["sku"], product["name"], product["price"], product["cost"], product["category"], product["stock_status"], product["stock_quantity"], product["recipe"])
        if old is None:
            product["fn_id"] = "pos-" + uuid4().hex
            con.execute("INSERT INTO catalog(sku,name,price,cost,category,stock_status,stock_quantity,recipe,fn_id) VALUES (?,?,?,?,?,?,?,?,?)",
                        (*values, product["fn_id"]))
        else:
            product["fn_id"] = old["fn_id"]
            con.execute("UPDATE catalog SET sku=?,name=?,price=?,cost=?,category=?,stock_status=?,stock_quantity=?,recipe=? WHERE rowid=?",
                        (*values, product_row))
            storefront.catalog_changed(con, old, {**product, "stock_status": "out-of-stock" if old["disabled"] else product["stock_status"]})
        audit(con, "catalog", product["sku"], "product", jdump(dict(old)) if old else None, jdump(product))
    return {"ok": True, "product": product}


@app.post("/api/catalog/status")
async def set_catalog_status(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    actor = staff.CURRENT.get()
    if not actor or not actor.admin:
        return JSONResponse({"error": "An administrator must manage product status."}, 403)
    body = await json_object(request, STANDARD_JSON_LIMIT)
    selected, disabled = body.get("products"), body.get("disabled")
    if type(disabled) is not bool or not isinstance(selected, list) or not selected or len(selected) > 2000:
        return JSONResponse({"error": "Select products and a valid status."}, 400)
    keys = {}
    for entry in selected:
        if (not isinstance(entry, dict) or type(entry.get("id")) is not int or
            not -(2**63) <= entry["id"] < 2**63 or any(
                field not in entry or (entry[field] is not None and not isinstance(entry[field], str))
                for field in ("sku", "fn_id"))):
            return JSONResponse({"error": "Select valid products."}, 400)
        keys[entry["id"]] = (entry["sku"], entry["fn_id"])
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        products = []
        for row_id, identity in keys.items():
            row = con.execute(f"SELECT rowid AS id,{CATALOG_FIELDS},disabled FROM catalog WHERE rowid=? AND sku IS ? AND fn_id IS ?",
                              (row_id, *identity)).fetchone()
            if row is None or bool(row["disabled"]) == disabled:
                return JSONResponse({"error": "A selected product changed. Reload the catalog and select again."}, 409)
            products.append(dict(row))
        if disabled:
            try:
                for product in products:
                    inventory_reservations.protect_catalog_change(con, product["sku"], deleting=True)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 409)
        for product in products:
            con.execute("UPDATE catalog SET disabled=? WHERE rowid=?", (int(disabled), product["id"]))
            effective = {**product, "stock_status": "out-of-stock" if disabled else product["stock_status"]}
            storefront.catalog_changed(con, product, effective)
            audit(con, "catalog", product["sku"], "disabled" if disabled else "enabled", None, None)
    return {"ok": True, "updated": len(products)}


@app.post("/api/catalog/delete")
async def delete_catalog_products(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    selected = body.get("products")
    if not isinstance(selected, list) or not selected:
        return JSONResponse({"error": "Select products to delete."}, 400)
    keys = {}
    for entry in selected:
        if (not isinstance(entry, dict) or type(entry.get("id")) is not int or
                not -(2**63) <= entry["id"] < 2**63 or
                any(field not in entry or (entry[field] is not None and not isinstance(entry[field], str))
                    for field in ("sku", "fn_id"))):
            return JSONResponse({"error": "Select valid products to delete."}, 400)
        keys[entry["id"]] = (entry["sku"], entry["fn_id"])
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        products = []
        for row_id, identity in keys.items():
            row = con.execute(f"SELECT rowid AS id,{CATALOG_FIELDS} FROM catalog WHERE rowid=? AND sku IS ? AND fn_id IS ?",
                              (row_id, *identity)).fetchone()
            if row is None:
                return JSONResponse({"error": "A selected product changed or was deleted. Reload the catalog and select again."}, 409)
            products.append(dict(row))
        try:
            for product in products:
                inventory_reservations.protect_catalog_change(con, product["sku"], deleting=True)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 409)
        con.executemany("DELETE FROM catalog WHERE rowid=?", ((product["id"],) for product in products))
        storefront.catalog_removed(con, products)
        for product in products:
            audit(con, "catalog", product["sku"], "delete", jdump(product), None)
    return {"ok": True, "deleted": len(products)}


@app.get("/api/customers/search")
async def customer_search(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(customer_contacts, request.query_params.get("q") or "")


@app.get('/api/customers/matches')
async def customer_matches(request: Request):
    if denied := await guard(request):
        return denied
    profile = {field: request.query_params.get(field, '').strip()[:254] for field in customer_accounts.MATCH_FIELDS}
    def lookup():
        with CUSTOMER_CONTACTS.read(DB) as con:
            result = customer_accounts.possible_matches(CUSTOMER_CONTACTS.profiles(con), profile)
            for row in result['rows']:
                row.update(customer_updates.metadata(con, row['customer_id']))
            return result
    return await run_in_threadpool(lookup)


def customer_contacts(term):
    with CUSTOMER_CONTACTS.read(DB) as con:
        accounts = CUSTOMER_CONTACTS.profiles(con)
        matches = []
        for key, profile in accounts.search(term, registered_only=True, limit=10):
            profile = customer_updates.mailing_fields(profile)
            billing = customer_updates.mailing_address(profile, include_attention=False)
            shipping = (profile.get("shipping_raw") or "").strip()
            delivery = shipping or profile.get("billing_raw")
            if not shipping and profile.get("street"):
                delivery = customer_updates.mailing_address({**profile, "billing_custom": False}, include_attention=False)
            matches.append({**{field: profile.get(field) for field in
                               ("customer_id", "name", "email", "phone", "street", "city", "state", "zip", "country", "company")},
                            **customer_updates.metadata(con, profile["customer_id"]),
                            "account_key": key, "billing_address": billing, "billing_custom": bool(profile.get("billing_custom")),
                            "delivery_address": (delivery or "").strip() or None})
        return matches


def customer_history(params, *, key=None, cid=None):
    with CUSTOMER_DIRECTORY.read(DB) as con:
        if key is None and cid is None:
            return CUSTOMER_DIRECTORY.list_page(con, params)
        directory = CUSTOMER_DIRECTORY.directory(con)
        if key and key.startswith("customer:") and key.removeprefix("customer:").isdecimal():
            cid = int(key.removeprefix("customer:"))
        if cid is not None:
            key = customer_accounts.account_key(directory.aliases.get(cid, cid))
        report = CUSTOMER_DIRECTORY.account_report(con, key)
        if report is None:
            return JSONResponse({"error": "Customer account not found."}, 404)
        detail = report.accounts.detail(key, params)
        summary, invoices = report.customer_summary(key)
        detail["house_account"] = summary
        user = staff.CURRENT.get()
        if user and staff.authorized(user, "company_receivables"):
            available = statement_email.available(sys.modules[__name__], read_settings(con))
            detail["account_email_available"] = available
            detail["statement_email_available"] = bool(summary["open_balance"] and available)
            if available:
                _, detail["statement_email_issue"] = statement_email.recipient(report.accounts, key)
                if not detail["ambiguous_email"]:
                    statement_email.document_options(report, key, detail["history"]["rows"])
        for row in detail["history"]["rows"]:
            invoice = invoices.get(row["entity_id"])
            if invoice is not None:
                row["house_account_due"] = financials.public_money(invoice)["open_balance"]
        return detail


def commonly_ordered_items(cid):
    with CUSTOMER_DIRECTORY.read(DB) as con:
        directory = CUSTOMER_DIRECTORY.directory(con)
        key = customer_accounts.account_key(directory.aliases.get(cid, cid))
        report = CUSTOMER_DIRECTORY.account_report(con, key)
        if report is None:
            return JSONResponse({"error": "Customer account not found."}, 404)
        return {"rows": report.accounts.commonly_ordered(key, report.ledger)}


@app.get("/api/customers/{cid}/commonly-ordered")
async def api_commonly_ordered(cid: int, request: Request):
    redir = await guard(request)
    return redir or await run_in_threadpool(commonly_ordered_items, cid)


def customer_order_history(con, cid, location, user):
    directory = CUSTOMER_DIRECTORY.directory(con)
    key = customer_accounts.account_key(directory.aliases.get(cid, cid))
    if key not in directory.profiles:
        return None
    ids = CUSTOMER_DIRECTORY.order_ids(con, key)
    orders = []
    # Query only this account's tickets; chunk parameters for older SQLite builds.
    for offset in range(0, len(ids), 400):
        chunk = ids[offset:offset + 400]
        orders.extend(dict(row) for row in con.execute(
            "SELECT orders.* FROM orders WHERE entity_id IN (" + ",".join("?" for _ in chunk) + ")"
            " AND (? IS NULL OR coalesce(selling_location_id,1)=?)"
            " AND NOT coalesce(is_draft,0)"
            " AND entity_id NOT IN (SELECT entity_id FROM refunded_order_removals)"
            " AND NOT " + fsn_orders.rejected_order(), (*chunk, location, location)))
    return [order for order in sorted(orders, key=lambda row: (row.get("created_at") or "", row["entity_id"]), reverse=True)
            if user.allows("sell", order.get("selling_location_id") or 1)
            and not financials.is_cancelled(order.get("status"), order.get("detail_status"))
            and str(order.get("order_type") or "").strip().casefold() not in financials.ACCOUNT_PAYMENT_TYPES]


def previous_recipients(cid, location, user):
    with CUSTOMER_DIRECTORY.read(DB) as con:
        orders = customer_order_history(con, cid, location, user)
        if orders is None:
            return JSONResponse({"error": "Customer account not found."}, 404)
        rows = {}
        for order in orders:
            label = str(order.get("order_type") or "").strip().casefold()
            suffix = str(order.get("channel_suffix") or "").strip().casefold()
            if (not order_intake.needs_recipient(order) or suffix in {"pu", "pu-ha", "taken", "taken-ha"}
                    or label in financials.ACCOUNT_PAYMENT_TYPES):
                continue
            contact = print_contacts.order_contact(order, "recipient")
            name = " ".join(str(order.get("shipping_name") or "").split())
            postal = list(contact.postal)
            if not name and postal:
                name = postal[0]
            if postal and print_contacts.comparable(postal[0]) == print_contacts.comparable(name):
                postal.pop(0)
            address = "\n".join(postal) or str(order.get("shipping_addr_raw") or "").strip()
            if not name or not address:
                continue
            phone = next((re.sub(r"^(?:phone|tel|telephone|mobile|cell|fax)\s*:\s*", "", value, flags=re.I)
                          for value in contact.channels if print_contacts.PHONE.fullmatch(value)), "")
            email = next((re.sub(r"^e-?mail\s*:\s*", "", value, flags=re.I)
                          for value in contact.channels if print_contacts.EMAIL.fullmatch(value)), "")
            # The latest contact details win for repeated name/address pairs.
            normalized = lambda value: re.sub(r"[^\w]+", " ", value.casefold()).strip()
            identity = normalized(name), normalized(address)
            if identity in rows:
                rows[identity]["order_count"] += 1
                continue
            rows[identity] = {"name": name, "address": address, "phone": phone, "email": email,
                              "address_type": order.get("shipping_information") or "",
                              "last_order": order.get("increment_id") or str(order["entity_id"]),
                              "last_order_at": order.get("created_at"), "order_count": 1}
        return {"rows": list(rows.values())}


@app.get("/api/customers/{cid}/previous-recipients")
async def api_previous_recipients(cid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(previous_recipients, cid, branch_id(), staff.CURRENT.get())


def previous_card_messages(cid, location, user):
    with CUSTOMER_DIRECTORY.read(DB) as con:
        orders = customer_order_history(con, cid, location, user)
        if orders is None:
            return JSONResponse({"error": "Customer account not found."}, 404)
        messages = {}
        for order in orders:
            message = order.get("card_message")
            if not isinstance(message, str) or not message.strip():
                continue
            # Match printed line endings while keeping every space, blank line and letter.
            message = message.replace("\r\n", "\n").replace("\r", "\n")
            if message in messages:
                messages[message]["order_count"] += 1
                continue
            messages[message] = {"message": message, "order_count": 1,
                                 "last_order": order.get("increment_id") or str(order["entity_id"]),
                                 "last_order_at": order.get("created_at")}
        return {"rows": list(messages.values())}


@app.get("/api/customers/{cid}/previous-card-messages")
async def api_previous_card_messages(cid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(previous_card_messages, cid, branch_id(), staff.CURRENT.get())


@app.get("/api/customers")
async def api_customers(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(customer_history, request.query_params)


@app.get("/api/customer-account")
async def api_customer_account(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(customer_history, request.query_params,
                                   key=request.query_params.get("key") or "")


@app.get("/api/customer/{cid}")
async def api_customer(cid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(customer_history, request.query_params, cid=cid)


@app.get("/api/customer/{cid}/profile")
async def customer_profile(cid: int, request: Request):
    if denied := await guard(request):
        return denied
    def load():
        with closing(get_db()) as con:
            try:
                return customer_updates.profile(con, cid)
            except LookupError as exc:
                return JSONResponse({"error": str(exc)}, 404)
    return await run_in_threadpool(load)


@app.post("/api/customer/{cid}/profile")
async def save_customer_profile(cid: int, request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, STANDARD_JSON_LIMIT)
    def save():
        try:
            with closing(get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                saved = customer_updates.save_profile(sys.modules[__name__], con, cid, body)
            return {"ok": True, "profile": saved, "account_key": saved["account_key"]}
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        except customer_updates.StaleProfile as exc:
            return JSONResponse({"error": str(exc)}, 409)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
    return await run_in_threadpool(save)


@app.post("/api/customer/{cid}/link-profile")
async def link_customer_profile(cid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return JSONResponse({"error": "Direct customer linking has been retired. Review and confirm the merge in Administration → Merge duplicate customers.",
                         "replacement": "customer-duplicates"}, 410)


@app.post("/api/order/{eid}/link-customer")
async def link_order_customer(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    try:
        customer_id = int(body["customer_id"])
    except (KeyError, TypeError, ValueError):
        return JSONResponse({"error": "Choose an existing customer."}, 400)
    with closing(get_rw()) as con:
        con.execute("BEGIN IMMEDIATE")
        if (con.execute('SELECT 1 FROM cardpointe_test_accounts WHERE customer_id=?',(customer_id,)).fetchone()
                or con.execute('SELECT 1 FROM cardpointe_test_account_orders WHERE entity_id=?',(eid,)).fetchone()):
            return JSONResponse({'error':'Sandbox test orders cannot be relinked to customer accounts.'},409)
        try:
            primary, previous = customer_accounts.link_order(con, eid, customer_id)
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 409)
        if primary != previous:
            audit(con, "customer_order_links", eid, "customer_id", previous, primary)
        con.commit()
    return {"ok": True, "account_key": customer_accounts.account_key(primary)}


# --------------------------------------------------------------- prints -----

def imported_wire_fee(value):
    """Use the original fee until an owner saves a POS default, including zero."""
    try:
        return str(order_pricing.amount(value, "Wire service fee"))
    except (ValueError, DecimalException):
        return CHECKOUT_SETTINGS["wire_service_fee"][0]


def read_settings(con, *, branding=False, location=None, register=None):
    settings = dict(con.execute("SELECT key,value FROM settings"))
    if "wire_service_fee" not in settings and IMPORTED_WIRE_FEE in settings:
        settings["wire_service_fee"] = imported_wire_fee(settings[IMPORTED_WIRE_FEE])
    if location is not None:
        if location != 1:
            for key in ("shop_addr1", "shop_addr2", "shop_phone", "receipt_address", "receipt_queue"):
                settings.pop(key, None)
            settings["receipt_mode"] = "disabled"
        settings.update(staff.location_settings(con, location))
        row = con.execute("SELECT name FROM locations WHERE id=?", (location,)).fetchone()
        if row and location != 1:
            settings["shop_name"] = row["name"]
    if register is not None:
        settings.update(staff.register_settings(con, register, location))
    settings["time_zone"] = staff.location_time_zone(con, location)
    if branding:
        settings["has_shop_logo"] = shop_branding.logo_exists(con)
    return settings


def print_css(con) -> str:
    restored = backup_restore.stored_print_file(con, "css", "layout")
    if restored is not None:
        return restored.decode("utf-8")
    global _CSS_INLINE
    if _CSS_INLINE is None:
        cssp = Path(os.environ.get("POS_PRINT_CSS", str(PRINTS / "archived-print.css")))
        _CSS_INLINE = cssp.read_text() if cssp.exists() else ""
    return _CSS_INLINE


def original_print(con, print_id, view, *, exists=False):
    if print_id is None:
        return None
    name = f"{print_id}-{view}.html.gz"
    if backup_restore.managed_originals(con):
        data = backup_restore.stored_print_file(con, "original", name, exists=exists)
        return data if exists or data is None else io.BytesIO(data)
    path = PRINTS / name
    return path if path.is_file() else None


_REMOTE_CSS = re.compile(r"<link[^>]*print\.css[\"'][^>]*>", re.I)


@app.get("/print/ticket-test")
async def print_ticket_test(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_db()) as con:
        return HTMLResponse(order_ticket.calibration_ticket(read_settings(con, branding=True)))


@app.get("/print/imported-payments/{source_key}")
async def print_imported_payment(source_key: str, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_db()) as con:
        row = imported_payments.payment_record(con, source_key)
        if row is None:
            return JSONResponse({"error": "Verified invoice payment record not found."}, 404)
        settings = read_settings(con, branding=True)
    return HTMLResponse(receipt_printing.browser_receipt(settings, activity=dict(row)),
                        headers={"Cache-Control": "private, no-store"})


@app.get("/print/proposal-template/{layout}")
async def preview_proposal_template(layout: str, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    if layout not in proposal_contracts.LAYOUTS:
        return JSONResponse({"error": "Proposal layout not found."}, 404)
    with closing(get_db()) as con:
        return HTMLResponse(proposal_contracts.sample_contract(layout, read_settings(con, branding=True)),
                            headers={"Cache-Control": "private, no-store"})


@app.get("/print/{eid}/{view}")
async def print_view(eid: int, view: str, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    if view == "receipt":
        order = await run_in_threadpool(order_detail, eid)
        if isinstance(order, Response):
            return order
        finance = order["financial"]
        if not finance["included"] or finance["kind"] not in receipt_printing.POSTED_KINDS:
            return JSONResponse({"error": "A receipt requires a posted order or account payment."}, 409)
        with closing(get_db()) as con:
            settings = read_settings(con, branding=True, location=order["selling_location_id"] or 1)
            settings["review_qr_url"] = storefront.storefront_marketing.receipt_url(con, order)
        if "payment" in request.query_params:
            try:
                receipt = payment_receipts.individual(settings,order,int(request.query_params["payment"]))
            except ValueError:
                return JSONResponse({"error":"Choose a payment on this order."},404)
            return HTMLResponse(receipt.replace("<body>",'<body><button class="print-toolbar" onclick="window.print()">Print / Save as PDF</button>'),
                                headers={"Cache-Control":"private, no-store"})
        return HTMLResponse(receipt_printing.browser_receipt(settings, order=order),
                            headers={"Cache-Control": "private, no-store"})
    if view not in _PRINT_VIEWS:
        return JSONResponse({"error": "view must be invoice|workorder|ticket"}, 400)
    archived = request.query_params.get("format") == "original"
    path = None
    archived_directions = ""
    if archived:
        with closing(get_db()) as con:
            order = con.execute(f"SELECT * FROM orders WHERE entity_id=? AND NOT {fsn_orders.rejected_order()}", (eid,)).fetchone()
            fulfillment = (order["fulfillment_location_id"] or order["selling_location_id"] or 1) if order else None
            print_id = order_numbers.archived_print_id(con, eid)
            path = original_print(con, print_id, view) if order is not None else None
            if view == "ticket" and order is not None and not order_intake.is_pickup(dict(order)):
                archived_directions = order_ticket.directions_control({
                    "directions_origin": directions_origin(con, fulfillment),
                    "directions_destination": order["shipping_addr_raw"],
                })
    if (path is not None
            and (view == "invoice" or fulfillment == 1)
            and (view == "invoice" or staff.CURRENT.get().allows("orders", fulfillment))):
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as stream:
            html = stream.read(8 * 1024 * 1024 + 1)
        if len(html) > 8 * 1024 * 1024:
            return JSONResponse({"error": "Original print is too large to display."}, 413)
        if html.lstrip().startswith("{"):
            # 2026-11-06+ capture format: JSON envelope {print_content: b64, ...}
            try:
                env = json.loads(html)
                html = base64.b64decode(env["print_content"]).decode("utf-8", "replace")
            except (json.JSONDecodeError, KeyError, ValueError):
                pass  # fall through and serve as-is
        if archived_directions:
            toolbar = ('<style>.pos-archive-directions{padding:.75rem 1rem}'
                       '@media print{.pos-archive-directions{display:none!important}}</style>'
                       f'<div class="pos-archive-directions">{archived_directions}</div>')
            body_tag = re.search(r"<body\b[^>]*>", html, re.IGNORECASE)
            offset = body_tag.end() if body_tag else 0
            html = html[:offset] + toolbar + html[offset:]
        if _REMOTE_CSS.search(html):
            with closing(get_db()) as con:
                css = print_css(con)
            html = _REMOTE_CSS.sub(lambda _: f"<style>{css}</style>", html, count=1)
        return HTMLResponse(html, headers={"Cache-Control": "private, no-store",
            "Content-Security-Policy": "sandbox allow-modals; default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'",
            "X-Content-Type-Options": "nosniff"})
    if view != "ticket" and archived:
        return JSONResponse({"error": "Original print is unavailable."}, 404)

    data = await run_in_threadpool(order_detail, eid)
    if isinstance(data, Response):
        return data
    if view == "invoice" and data.get("payment_method") == payment_types.WRITE_OFF:
        return JSONResponse({"error": "Shop write-offs are internal records, not customer invoices. Print the ticket or work order."}, 409)
    location_field = "selling_location_id" if view == "invoice" else "fulfillment_location_id"
    can_view_sale = staff.CURRENT.get().allows("orders", data["selling_location_id"] or 1)
    fsn_details = None
    paid_invoice = None
    with closing(get_db()) as con:
        settings = read_settings(con, branding=True, location=data[location_field] or 1)
        if view == 'invoice':
            report = receivables.Receivables(con, financials.OrderLedger(con))
            paid_invoice = account_documents.confirmed_paid_invoice(report, eid)
        if view == "ticket" and can_view_sale and data["payment_method"] == "fsn-provider":
            snapshot = con.execute("SELECT details FROM fsn_orders WHERE entity_id=? AND state='accepted'", (eid,)).fetchone()
            if snapshot:
                fsn_details = json.loads(snapshot["details"])
    if view == "ticket":
        if not can_view_sale:
            for key in ("subtotal", "tax", "grand_total", "delivery_charge", "total_paid", "pos_discount",
                        "wire_out_fee", "cc_fee", "tips", "payment_method", "payment_method_print", "card_labels",
                        "billing_addr_raw", "billing_name", "billing_company", "customer_name", "customer_email",
                        "sender_lines", "sender_text", "sender_email", "tax_exempt_id"):
                data.pop(key, None)
            if data.get("sympathy_acknowledgment_automatic"):
                data.pop(order_ticket.ACK_FIELD, None)
            data["financial"] = {key: data["financial"][key] for key in ("business_date", "kind")}
            data["items"] = [{key: item[key] for key in ("name", "variant", "recipe", "qty", "voided")} for item in data["items"]]
        return HTMLResponse(order_ticket.render(data, settings, fsn_details=fsn_details))
    show_sender = view == "workorder" and can_view_sale
    return HTMLResponse(order_prints.render(data, settings, view, show_sender=show_sender, confirmed_paid=bool(paid_invoice), paid_on=paid_invoice["paid_on"] if paid_invoice else None),
                        headers={"Cache-Control": "private, no-store"})


@app.post("/api/order/{eid}/ticket-printed")
async def confirm_ticket_printed(eid: int, request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 512)
    if body.get("printed") is not True:
        return JSONResponse({"error": "Confirm that the ticket printed."}, 400)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if not con.execute(f"SELECT 1 FROM orders WHERE entity_id=? AND NOT {fsn_orders.rejected_order()} "
                           "AND entity_id NOT IN (SELECT entity_id FROM refunded_order_removals)", (eid,)).fetchone():
            return JSONResponse({"error": "Order not found."}, 404)
        if order_ticket.mark_printed(con, eid, now_iso()):
            audit(con, "orders", eid, "ticket_printed", None, "browser confirmation")
    return {"ticket_is_printed": True}


@app.get("/api/order/{eid}/prints")
async def print_index(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(order_print_options, eid)


def order_print_options(eid):
    with closing(get_db()) as con:
        print_id = order_numbers.archived_print_id(con, eid)
        return {**{v: original_print(con, print_id, v, exists=True) is not None for v in _PRINT_VIEWS},
                "receipt_enabled": receipt_printing.enabled(read_settings(con, location=branch_id(), register=staff.CURRENT.get().register)),
                "receipt_status": receipt_printing.status(con, eid)}


def dispatch_receipt(eid, kind):
    checkout = kind == "checkout"
    if eid is not None:
        order = order_detail(eid)
        if isinstance(order, Response):
            return order
        finance = order["financial"]
        if not finance["included"] or finance["kind"] not in receipt_printing.POSTED_KINDS:
            return JSONResponse({"error": "A receipt requires a posted order or account payment."}, 409)
    else:
        order = None

    with closing(get_rw() if checkout else get_db()) as con:
        if checkout:
            con.execute("BEGIN IMMEDIATE")
            state = receipt_printing.status(con, eid)
            if state == "sent":
                return {"ok": True, "already_sent": True}
            if state != "pending":
                message = ("Check the printer before requesting a copy. The initial receipt may have been sent."
                           if state else "This order is available as a receipt copy.")
                return JSONResponse({"error": message}, 409)
        location = branch_id()
        register = staff.CURRENT.get().register
        if checkout:
            original = con.execute(
                "SELECT coalesce(collection_location_id,1), register_id FROM payments WHERE entity_id=? ORDER BY id LIMIT 1",
                (eid,)).fetchone()
            location = original[0] if original else order["selling_location_id"] or 1
            original_register = original[1] if original else order["register_id"]
            if branch_id() != location or original_register is not None and original_register != register:
                return JSONResponse({"error": "Send the first receipt from the collecting register."}, 403)
        if location is None or register is None:
            return JSONResponse({"error": "Select a register before printing."}, 400)
        settings = read_settings(con, location=location, register=register)
        try:
            printer = receipt_printing.configuration(settings)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 409)
        if printer.mode == "disabled":
            return JSONResponse({"error": "Enable a receipt printer in Settings."}, 409)

        cash = checkout and con.execute(
            "SELECT 1 FROM payments WHERE entity_id=? AND source='clone' AND method='cash' AND amount>0",
            (eid,),
        ).fetchone() is not None
        logo = shop_branding.read_logo(con)
        settings["review_qr_url"] = storefront.storefront_marketing.receipt_url(con, order)
        payload = receipt_printing.format_receipt(printer, settings, order, copy=kind == "copy", cash_drawer=cash,
                                                 logo=logo["data"] if logo else None)
        if checkout:
            con.execute("UPDATE receipt_dispatches SET status='sending' WHERE entity_id=?", (eid,))
            con.commit()

    state = "sent"
    result = {"ok": True}
    try:
        receipt_printing.send(printer, payload)
    except receipt_printing.PrinterError as exc:
        state = "uncertain" if exc.uncertain else "pending"
        result = JSONResponse({"error": str(exc)}, 502)
    if checkout:
        # Reserve the original before I/O. A crash after sending leaves it reserved
        # so a browser retry can never replay the cash drawer command.
        with closing(get_rw()) as con:
            con.execute("UPDATE receipt_dispatches SET status=? WHERE entity_id=?", (state, eid))
            con.commit()
    return result


@app.post("/api/order/{eid}/receipt")
async def print_receipt(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    kind = body.get("kind")
    if kind not in ("checkout", "copy"):
        return JSONResponse({"error": "Choose the initial receipt or a receipt copy."}, 400)
    return await run_in_threadpool(dispatch_receipt, eid, kind)


@app.post("/api/receipt/test")
async def print_test_receipt(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(dispatch_receipt, None, "test")


# --------------------------------------------------------------- static -----
app.mount("/static", StaticFiles(directory=str(APP / "static"), html=True), name="static")


@app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
async def favicon():
    # Browsers request this fallback for standalone pages such as print views.
    return FileResponse(APP / "static" / "flower-shop-pos-64.png", media_type="image/png")


def warm_house_accounts():
    try:
        with CUSTOMER_DIRECTORY.read(DB) as db:
            CUSTOMER_DIRECTORY.due_overview(db)
    except Exception:
        LOGGER.exception("Could not prepare house account balances in the background.")


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/pos", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/pos/", methods=["GET", "HEAD"], include_in_schema=False)
async def index(request: Request):
    if storefront.public_request(request):
        return await storefront.public_page(sys.modules[__name__], "/", request)
    redir = await guard(request)
    if redir:
        return redir
    page = with_credits((APP / "static" / "index.html").read_text(encoding="utf-8"))
    if LIVE_DEMO:
        page = page.replace('data-page="today">', 'data-page="today"><p class="bar" id="live-demo-notice" role="status">'
                            'Demo · Resets hourly · <a href="/login?switch=1">Switch role</a> · '
                            '<a href="/delivery-log">Driver app</a> · <a href="/timeclock">Timeclock</a> · '
                            '<a href="/">View storefront</a></p>', 1)
    elif DEMO_MODE:
        page = page.replace('data-page="today">', 'data-page="today"><p class="bar" role="status">Public demo · Fictional data · Read-only</p>', 1)
    background = None
    if request.method == "GET" and staff.authorized(staff.CURRENT.get(), "company_receivables"):
        background = BackgroundTask(warm_house_accounts)
    return HTMLResponse(page, background=background)


# =====================================================================
# Phase 3 — write model (audit-logged, additive; archived rows preserved)
# =====================================================================
def customer_tax_exempt_id(con, customer_id):
    # Resolve the account default from the canonical buyer.
    if type(customer_id) is str and customer_id.isdecimal():
        customer_id = int(customer_id)
    if type(customer_id) is not int or customer_id <= 0:
        return None
    cid = customer_accounts.links(con).get(customer_id, customer_id)
    row = con.execute("SELECT tax_exempt,tax_exempt_id FROM customers WHERE customer_id=?", (cid,)).fetchone()
    if row and row["tax_exempt"] and isinstance(row["tax_exempt_id"], str) and row["tax_exempt_id"].strip():
        return row["tax_exempt_id"].strip()
    return None


def checkout_price(body, settings, con, *, require_payment_type=False, allow_order_exemption=False):
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        raise ValueError("Order items must be a list.")
    charge = body.get("charge_to_house_account", False)
    if not isinstance(charge, bool):
        raise ValueError("Choose whether to charge this order to a house account.")
    override = body.get('delivery_fee_override', False)
    if type(override) is not bool:
        raise ValueError('Choose whether to override the delivery fee.')
    if override and body.get('delivery_charge') in (None, ''):
        raise ValueError('Enter the manual delivery charge, including zero for no charge.')
    payment = body.get("payment")
    if charge and payment is not None:
        raise ValueError("Remove the payment before charging this order to a house account.")
    method = payment_types.checkout_method(con, body, required=require_payment_type)
    if method == payment_types.WRITE_OFF:
        operator = staff.CURRENT.get()
        if not allow_order_exemption or operator is None or not operator.allows("write_off"):
            raise ValueError("Write-off orders require authorized staff Take Order.")
        payment_types.write_off_details(body)
    if method == payment_types.COD and not allow_order_exemption:
        raise ValueError("COD is available only for staff Take Order.")
    payment_types.check_number(body.get("check_number"), method)
    if isinstance(payment, dict):
        payment = {**payment, "method": method}
    p = order_pricing
    tax_rate = p.rate(settings.get("tax_rate", CHECKOUT_SETTINGS["tax_rate"][0]), "Shop sales tax rate")
    exemption_id = customer_tax_exempt_id(con, body.get("customer_id"))
    if "order_tax_exemption" in body:
        if not allow_order_exemption:
            raise ValueError("Order tax overrides are available only at the POS.")
        exemption_id = body["order_tax_exemption"]
        if exemption_id is not None:
            if (not isinstance(exemption_id, str) or len(exemption_id) > 254
                    or not exemption_id.isprintable() or not exemption_id.strip()):
                raise ValueError("Enter a tax exemption ID on one line (up to 254 characters).")
            exemption_id = exemption_id.strip()
    if exemption_id:
        tax_rate = p.ZERO
    fee_rate = p.configured_credit_fee_rate(settings)
    waive_fee = body.get("waive_credit_card_fee", False)
    if type(waive_fee) is not bool:
        raise ValueError("Choose whether to waive the credit-card fee.")
    if waive_fee:
        if not allow_order_exemption or method != "credit_card" or staff.CURRENT.get() is None:
            raise ValueError("Only staff credit-card checkouts can waive the fee.")
        fee_rate = p.ZERO
    wire_default = settings.get("wire_service_fee") if body.get("channel_suffix") in ("Wire Out", "Wire Out-HA") else None
    try:
        priced = p.price_order(
            body["items"], tax_rate=tax_rate,
            tax_delivery=str(settings.get("tax_delivery", "0")).strip().lower() in p.TRUE_VALUES,
            delivery=p.amount(body.get("delivery_charge", settings.get("delivery_default")), "Delivery charge"),
            wire_fee=p.amount(body.get("wire_out_fee", wire_default), "Wire-out fee"),
            tips=p.amount(body.get("tips"), "Tip"),
            order_discount=p.amount(body.get("discount_total"), "Order discount"),
            payment=payment, credit_fee_rate=fee_rate,
            tax_credit_card_fee=p.configured_credit_fee_tax(settings), allow_overpayment=True,
            sale_discount=body.get("sale_discount"), tax_exempt_id=exemption_id,
        )
        if charge and priced.total <= p.ZERO:
            raise ValueError("A house-account charge requires a positive order total.")
        return priced
    except DecimalException:
        raise ValueError("Order amounts exceed the supported precision.") from None


@app.post("/api/orders/{eid}/split-quote")
async def split_quote(eid: int, request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, STANDARD_JSON_LIMIT)
    with closing(get_db()) as db:
        try:
            return split_payments.quote(sys.modules[__name__],db,eid,body)
        except (ValueError, ArithmeticError) as exc:
            return JSONResponse({"error":str(exc)},409)


@app.post("/api/orders/quote")
async def quote_order(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        settings = read_settings(con, location=branch_id())
        body = await json_object(request, STANDARD_JSON_LIMIT)
        priced = checkout_price(body, settings, con, allow_order_exemption=True)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    finally:
        con.close()
    return {
        "subtotal": float(priced.subtotal),
        "discount": float(priced.discount),
        "delivery_tax": float(priced.delivery_tax),
        "tax": float(priced.tax),
        "tax_rate": float(priced.tax_rate),
        "tax_exempt": bool(priced.tax_exempt_id),
        "tax_exempt_id": priced.tax_exempt_id,
        "credit_card_fee": float(priced.credit_fee),
        "credit_card_fee_rate": float(priced.credit_fee_rate),
        "can_waive_card_fee": order_pricing.configured_credit_fee_rate(settings) > 0,
        "before_credit_fee": float(priced.before_credit_fee),
        "grand_total": float(priced.total),
        "payment_total": float(priced.payment_total) if priced.payment_total is not None else None,
        "house_account_charge": float(priced.total) if body.get("charge_to_house_account") else None,
        "store_credit_cents": max(financials.cents((priced.payment_total or order_pricing.ZERO) - priced.total), 0),
        "line_totals": {line.line_no: float(line.net) for line in priced.lines},
    }


def google_api_key(service):
    try:
        return google_keys.read(GOOGLE_KEYS_DIR, service)
    except (OSError, UnicodeError):
        return None


@app.post("/api/order-address/{operation}")
async def order_address_lookup(operation: str, request: Request):
    if denied := await guard(request):
        return denied
    handler = {"suggest": address_suggestions.suggest, "resolve": address_suggestions.resolve}.get(operation)
    if handler is None:
        return JSONResponse({"error": "Address lookup unavailable."}, 404)
    body = await json_object(request, 2048)
    try:
        return await run_in_threadpool(handler, body, google_api_key("places"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    except address_suggestions.PlacesError as exc:
        return JSONResponse({"error": str(exc)}, 503)


@app.post("/api/delivery/quote")
async def quote_delivery(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    with closing(get_db()) as con:
        settings = read_settings(con, location=branch_id())
    pricing_enabled = delivery_routing.enabled(settings)
    api_key = google_api_key("routes")
    if not pricing_enabled and not api_key:
        return JSONResponse({"error": "Driving mileage needs a Google Routes API key on the POS host."}, 409)
    try:
        origin = delivery_routing.shop_address(settings)
        destination, route_destination = delivery_routing.quote_addresses(body.get("address"), body.get("address_fields"))
        prices = delivery_routing.prices_for(settings, destination) if pricing_enabled else {}
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    warning = None
    try:
        distances = await run_in_threadpool(delivery_routing.driving_distances, api_key, origin, route_destination)
    except delivery_routing.RouteError as exc:
        distances, warning = delivery_routing.NO_ROUTE, str(exc)
    quote = (delivery_routing.estimate(prices, *distances) if pricing_enabled else
             delivery_routing.mileage_estimate(*distances))
    cutoff = prices.get("delivery_cutoff_miles")
    if cutoff is None:
        try:
            cutoff = order_pricing.amount(settings.get("delivery_cutoff_miles", delivery_routing.SETTINGS["delivery_cutoff_miles"][0]),
                                          "Service area")
        except (ValueError, DecimalException) as exc:
            return JSONResponse({"error": str(exc)}, 400)
    quote["cutoff_miles"] = float(cutoff)
    quote["out_of_area"] = distances != delivery_routing.NO_ROUTE and delivery_routing.miles(distances[0]) > cutoff
    if quote["requires_override"] and not warning:
        warning = f"This address is beyond the {quote['cutoff_miles']:g}-mile delivery cutoff."
    token = None if not pricing_enabled and warning else delivery_routing.make_quote(
        SECRET, prices, origin, destination, distances, location=branch_id())
    return {**quote, "warning": warning, "token": token,
            "directions_url": delivery_routing.directions_url(origin, route_destination)
            if quote["round_trip_miles"] is not None else None}


def gateway_preview_allowed(request):
    if (DEMO_MODE or (os.environ.get("POS_CARDPOINTE_UAT_PREVIEW") != "1" and not cardpointe_sandbox_ledger_enabled())
            or request.url.scheme != "https"):
        return JSONResponse({"error": "CardPointe UAT preview is disabled."}, 403)
    if not (staff.CURRENT.get().allows("sell") or
            cardpointe_sandbox_account_enabled() and staff.CURRENT.get().allows('collect')):
        return JSONResponse({"error": "Selling permission required."}, 403)


def cardpointe_uat_submit(preflight, token, expiry, actor):
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            return _cardpointe_uat_submit(preflight,token,expiry,actor)
    except (ValueError,OSError):
        return JSONResponse({"error":"Gateway operation busy or unavailable. Review existing transaction evidence before retrying."},409)


def _cardpointe_uat_submit(preflight, token, expiry, actor):
    # This route is for isolated test installations, not ordinary sales ledgers.
    if os.environ.get("POS_CARDPOINTE_UAT_SUBMIT") != "1" and not cardpointe_sandbox_ledger_enabled():
        return JSONResponse({"error": "Sandbox submission is disabled."}, 403)
    if not isinstance(token, str) or not re.fullmatch(r"9[0-9]{15}", token):
        return JSONResponse({"error": "Expected a CardSecure test token."}, 400)
    if not isinstance(expiry, str) or not re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}", expiry):
        return JSONResponse({"error": "Enter a valid test card expiration."}, 400)
    try:
        credentials = cardpointe_settings.read(CARDPOINTE_CONFIG, "uat")
        if not credentials or not credentials["site"].lower().endswith("-uat"):
            return JSONResponse({"error": "Configure the assigned UAT gateway site ending in -uat."}, 409)
        gateway = cardpointe.CardPointe(**credentials)
        with closing(get_rw()) as db:
            row = gateway_attempts.reserve_uat(db, checkout_key=preflight["checkout_key"],
                merchant=gateway.merchant_id, amount_cents=preflight["amount_cents"],
                actor=actor, context_hash=preflight["context_hash"])
            if row["status"] == "pending":
                row = cardpointe_execution.execute(db, gateway, row["id"], token=token,
                                                   expiry=expiry, environment="uat",
                                                   receipt_preview=os.environ.get("POS_CARDPOINTE_UAT_RECEIPT_PREVIEW")=="1")
    except (ValueError, LookupError, OSError, sqlite3.Error):
        return JSONResponse({"error": "Sandbox payment could not be confirmed. Do not submit another charge; review the checkout reference."}, 409)
    return JSONResponse({"id": row["id"], "status": row["status"],
                         "amount_cents": row["amount_cents"], "sandbox": True,
                         "order_saved": False}, headers={"Cache-Control": "no-store"})


def cardpointe_terminal_uat_submit(preflight, actor, register_id):
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            return _cardpointe_terminal_uat_submit(preflight,actor,register_id)
    except (ValueError,OSError):
        return JSONResponse({"error":"Gateway operation busy or unavailable. Review existing transaction evidence before retrying."},409)


def _cardpointe_terminal_uat_submit(preflight, actor, register_id):
    if os.environ.get("POS_CARDPOINTE_UAT_SUBMIT")!="1" or os.environ.get("POS_CARDPOINTE_UAT_TERMINAL")!="1":
        return JSONResponse({"error":"Sandbox terminal payments are disabled."},403)
    try:
        with cardpointe_terminal_config.lock(CARDPOINTE_CONFIG):
            config=cardpointe_terminal_config.read(CARDPOINTE_CONFIG)
            credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,"uat")
            if (not config or not credentials or not credentials["site"].lower().endswith("-uat")
                    or config["merchant_id"]!=credentials["merchant_id"]):
                raise ValueError("Configure matching UAT gateway and terminal merchants.")
            hsn=config["registers"].get(str(register_id))
            if not hsn:
                raise ValueError("Assign a UAT terminal to the collecting register.")
            gateway=cardpointe.CardPointe(**credentials)
            terminal=cardpointe_terminal.Terminal(config["merchant_id"],config["api_key"])
            with closing(get_rw()) as db:
                row=gateway_attempts.reserve_uat(db,checkout_key=preflight["checkout_key"],
                    merchant=gateway.merchant_id,amount_cents=preflight["amount_cents"],
                    actor=actor,context_hash=preflight["context_hash"])
                if row["status"]=="pending":
                    row=cardpointe_execution.execute_terminal(db,gateway,terminal,hsn,row["id"])
        return JSONResponse({"id":row["id"],"status":row["status"],"amount_cents":row["amount_cents"],
            "sandbox":True,"order_saved":False},headers={"Cache-Control":"no-store"})
    except (ValueError,LookupError,OSError,sqlite3.Error,cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Terminal payment could not be confirmed. Do not resend; review the checkout reference."},409)


@app.post("/api/orders/cardpointe/uat-terminal")
async def cardpointe_order_uat_terminal(request: Request):
    if denied := await guard(request):
        return denied
    if denied := sandbox_admin(request):
        return denied
    if request.headers.get("origin")!=str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)
    body=await json_object(request,STANDARD_JSON_LIMIT)
    preflight=await create_order_body(request,body,gateway_preflight=True)
    if isinstance(preflight,Response):
        return preflight
    user=staff.CURRENT.get()
    return await run_in_threadpool(cardpointe_terminal_uat_submit,preflight,str(user.id),user.register)


@app.post("/api/orders/cardpointe/uat-submit")
async def cardpointe_order_uat_submit(request: Request):
    if denied := await guard(request):
        return denied
    if denied := gateway_preview_allowed(request):
        return denied
    if not staff.CURRENT.get().admin and not cardpointe_sandbox_ledger_enabled():
        return JSONResponse({"error": "Sandbox submission requires administrator access."}, 403)
    if os.environ.get("POS_CARDPOINTE_UAT_SUBMIT") != "1" and not cardpointe_sandbox_ledger_enabled():
        return JSONResponse({"error": "Sandbox submission is disabled."}, 403)
    # Require same-origin browser requests; do not accept cross-site form posts.
    if request.headers.get("origin") != str(request.base_url).rstrip("/"):
        return JSONResponse({"error": "Same-origin HTTPS request required."}, 403)
    payload = await json_object(request, STANDARD_JSON_LIMIT)
    if set(payload) != {"order", "token", "expiry"} or not isinstance(payload["order"], dict):
        return JSONResponse({"error": "Send a checkout and test token."}, 400)
    if cardpointe_sandbox_ledger_enabled():
        return await sandbox_order_submit(request,payload['order'],payload['token'],payload['expiry'])
    preflight = await create_order_body(request, payload["order"], gateway_preflight=True)
    if isinstance(preflight, Response):
        return preflight
    return await run_in_threadpool(cardpointe_uat_submit, preflight, payload["token"],
                                   payload["expiry"], str(staff.CURRENT.get().id))


def sandbox_admin(request):
    if denied := gateway_preview_allowed(request):
        return denied
    if not staff.CURRENT.get().admin:
        return JSONResponse({"error": "Sandbox tools require administrator access."}, 403)


@app.get("/api/settings/cardpointe/sandbox")
async def cardpointe_sandbox_context(request: Request,scope: str=''):
    if denied := await guard(request):
        return denied
    if denied := gateway_preview_allowed(request):
        return denied
    if not staff.CURRENT.get().admin and not cardpointe_sandbox_ledger_enabled():
        return JSONResponse({"error":"Sandbox tools require administrator access."},403)
    if scope not in ('', 'order', 'register'):
        return JSONResponse({'error':'Choose a supported checkout scope.'},400)
    try:
        credentials = cardpointe_settings.read(CARDPOINTE_CONFIG, "uat")
    except (ValueError, OSError):
        return JSONResponse({"error": "Cannot read sandbox configuration."}, 409)
    site = credentials["site"] if credentials else ""
    if not site.lower().endswith("-uat"):
        return JSONResponse({"error": "Configure an assigned UAT site first."}, 409)
    with closing(get_db()) as db:
        rows = [dict(row) for row in db.execute("""SELECT a.id,a.checkout_key,a.amount_cents,a.status,a.updated_at,
                r.kind AS reversal_kind,r.status AS reversal_status,q.response AS checkout_response
            FROM gateway_payment_attempts a LEFT JOIN gateway_reversals r ON r.attempt_id=a.id
            LEFT JOIN checkout_requests q ON q.request_key=a.checkout_key
            WHERE a.environment='uat' AND a.provider='cardpointe'
            AND (?=1 OR a.actor=?) ORDER BY a.created_at DESC LIMIT 100""",
            (int(staff.CURRENT.get().admin),str(staff.CURRENT.get().id)))]
        returns = gateway_reversals.history(db, [row["id"] for row in rows])
        for row in rows:
            items = returns.get(row["id"], [])
            if items:
                row["recorded_return"] = gateway_reversals.recorded_return(items, row["amount_cents"])
            raw=row.pop('checkout_response',None)
            if raw:
                try:
                    result=json.loads(raw)
                    if isinstance(result,dict) and type(result.get('entity_id')) is int and isinstance(result.get('increment_id'),str):
                        row['order_id']=result['entity_id']
                        row['order_number']=result['increment_id']
                except (ValueError,TypeError):
                    pass
    terminal_enabled=False
    if os.environ.get("POS_CARDPOINTE_UAT_TERMINAL")=="1" and os.environ.get("POS_CARDPOINTE_UAT_SUBMIT")=="1":
        try:
            config=cardpointe_terminal_config.read(CARDPOINTE_CONFIG)
            terminal_enabled=bool(config and config["merchant_id"]==credentials["merchant_id"]
                and config["registers"].get(str(staff.CURRENT.get().register)))
        except (ValueError,OSError):
            pass
    ledger_enabled=cardpointe_sandbox_ledger_enabled()
    scoped_enabled=cardpointe_pos_sandbox_enabled() if scope else ledger_enabled
    # Explicit administrator diagnostics remain separate from native POS sales.
    # When Sandbox is active, its per-store POS option still controls new sales.
    diagnostic_enabled=not ledger_enabled and os.environ.get('POS_CARDPOINTE_UAT_SUBMIT')=='1'
    return JSONResponse({"site": site, "submit_enabled": scoped_enabled or diagnostic_enabled if scope else os.environ.get("POS_CARDPOINTE_UAT_SUBMIT") == "1" or ledger_enabled,
                         "ledger_enabled":scoped_enabled,"allow_external":bool(scope and ledger_enabled),
                         'pos_checkout_enabled':cardpointe_pos_sandbox_enabled(),
                         "account_enabled":cardpointe_sandbox_account_enabled(),
                         "terminal_enabled":terminal_enabled and not ledger_enabled,"attempts": rows}, headers={"Cache-Control": "no-store"})


def sandbox_inspect(attempt_id, actor, *, administrator=False):
    try:
        with closing(get_db()) as db:
            row = gateway_attempts.get(db, attempt_id)
            if (row["actor"] != actor and not administrator) or row["environment"] != "uat":
                raise LookupError
            returns = gateway_reversals.history(db, [attempt_id]).get(attempt_id, [])
        credentials = cardpointe_settings.read(CARDPOINTE_CONFIG, "uat")
        if not credentials or not credentials["site"].lower().endswith("-uat"):
            raise ValueError
        observed = gateway_reversals.inspect_payment(cardpointe.CardPointe(**credentials), row, returns, environment="uat")
    except LookupError:
        return JSONResponse({"error": "Sandbox attempt not found."}, 404)
    except (ValueError, OSError):
        return JSONResponse({"error": "Unable to verify sandbox merchant configuration."}, 409)
    return JSONResponse({"id": row["id"], "local_status": row["status"], **observed,
                         "changed": False}, headers={"Cache-Control": "no-store"})


@app.post("/api/settings/cardpointe/sandbox/{attempt_id}/inspect")
async def cardpointe_sandbox_inspect(request: Request, attempt_id: str):
    if denied := await guard(request):
        return denied
    if denied := sandbox_admin(request):
        return denied
    if request.headers.get("origin") != str(request.base_url).rstrip("/"):
        return JSONResponse({"error": "Same-origin HTTPS request required."}, 403)
    return await run_in_threadpool(sandbox_inspect, attempt_id, str(staff.CURRENT.get().id),administrator=True)


def sandbox_receipt_preview(attempt_id,actor,*,administrator=False):
    try:
        with closing(get_db()) as db:
            row=gateway_attempts.get(db,attempt_id)
        if (row["actor"]!=actor and not administrator) or row["environment"]!="uat":
            raise LookupError
        credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,"uat")
        if not credentials or not credentials["site"].lower().endswith("-uat"):
            raise ValueError
        evidence=cardpointe_execution.inspect_test_receipt(cardpointe.CardPointe(**credentials),row,environment="uat")
        return JSONResponse({"id":row["id"],"sandbox":True,"preview":evidence},
                            headers={"Cache-Control":"no-store"})
    except LookupError:
        return JSONResponse({"error":"Sandbox attempt not found."},404)
    except (ValueError,OSError,sqlite3.Error,cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Sandbox receipt evidence could not be verified. No payment was sent."},409,
                            headers={"Cache-Control":"no-store"})


@app.post("/api/settings/cardpointe/sandbox/{attempt_id}/receipt-preview")
async def cardpointe_sandbox_receipt_preview(request: Request,attempt_id: str):
    if denied:=await guard(request): return denied
    if denied:=sandbox_admin(request): return denied
    if request.headers.get("origin")!=str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)
    return await run_in_threadpool(sandbox_receipt_preview,attempt_id,str(staff.CURRENT.get().id),administrator=True)


def sandbox_reconcile(attempt_id, actor, *, administrator=False):
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            return _sandbox_reconcile(attempt_id,actor,administrator=administrator)
    except (ValueError,OSError):
        return JSONResponse({"error":"Gateway operation busy or unavailable. Review existing transaction evidence before retrying."},409)


def _sandbox_reconcile(attempt_id, actor, *, administrator=False):
    try:
        with closing(get_rw()) as db:
            row=gateway_attempts.get(db,attempt_id)
            if (row["actor"] != actor and not administrator) or row["environment"] != "uat":
                raise LookupError
            credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,"uat")
            if not credentials or not credentials["site"].lower().endswith("-uat"):
                raise ValueError
            resolved=cardpointe_execution.reconcile(db,cardpointe.CardPointe(**credentials),
                attempt_id,environment="uat")
        return JSONResponse({"id":row["id"],"status":resolved["status"],
            "changed":row["status"]!=resolved["status"],"order_saved":False},headers={"Cache-Control":"no-store"})
    except LookupError:
        return JSONResponse({"error":"Sandbox attempt not found."},404)
    except (ValueError,OSError,sqlite3.Error):
        return JSONResponse({"error":"Attempt could not be reconciled. Do not resend payment."},409)


@app.post("/api/settings/cardpointe/sandbox/{attempt_id}/reconcile")
async def cardpointe_sandbox_reconcile(request: Request, attempt_id: str):
    if denied := await guard(request):
        return denied
    if denied := sandbox_admin(request):
        return denied
    if request.headers.get("origin") != str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)
    return await run_in_threadpool(sandbox_reconcile,attempt_id,str(staff.CURRENT.get().id),administrator=True)


def settlement_report(environment,batch_id):
    try:
        credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,environment)
        if not credentials or credentials["site"].lower().endswith("-uat")!=(environment=="uat"):
            raise ValueError("Configure credentials for the selected environment.")
        gateway=cardpointe.CardPointe(**credentials)
        with closing(get_db()) as db:
            db.execute("BEGIN")
            result=gateway_settlement.report(db,gateway,environment,batch_id)
        return JSONResponse(result,headers={"Cache-Control":"no-store"})
    except (ValueError,OSError,sqlite3.Error,cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Settlement batch could not be verified."},409)


@app.post("/api/settings/cardpointe-settlement/report")
async def cardpointe_settlement_report(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!="https" or request.headers.get("origin")!=str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)
    payload=await json_object(request,8192)
    if set(payload)!={"environment","batch_id"} or payload["environment"] not in ("uat","production"):
        return JSONResponse({"error":"Choose an environment and batch ID."},400)
    return await run_in_threadpool(settlement_report,payload["environment"],payload["batch_id"])


def funding_report(environment,funding_date,page,bank_cents):
    try:
        credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,environment)
        if not credentials or credentials["site"].lower().endswith("-uat")!=(environment=="uat"):
            raise ValueError("Configure credentials for the selected environment.")
        gateway=cardpointe.CardPointe(**credentials)
        with closing(get_db()) as db:
            db.execute("BEGIN")
            result=gateway_funding.report(db,gateway,environment,funding_date,page,bank_cents)
        return JSONResponse(result,headers={"Cache-Control":"no-store"})
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error,cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Funding report could not be verified."},409)


@app.post("/api/settings/cardpointe-funding/report")
async def cardpointe_funding_report(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!="https" or request.headers.get("origin")!=str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)
    payload=await json_object(request,8192)
    if set(payload)!={"environment","funding_date","page","bank_cents"}:
        return JSONResponse({"error":"Choose environment, funding date and page."},400)
    return await run_in_threadpool(funding_report,payload["environment"],payload["funding_date"],
        payload["page"],payload["bank_cents"])


def sandbox_reverse(attempt_id,actor,operation,*,administrator=False):
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            return _sandbox_reverse(attempt_id,actor,operation,administrator=administrator)
    except (ValueError,OSError):
        return JSONResponse({"error":"Gateway operation busy or unavailable. Review existing transaction evidence before retrying."},409)


def _sandbox_reverse(attempt_id,actor,operation,*,administrator=False):
    if os.environ.get("POS_CARDPOINTE_UAT_SUBMIT")!="1" and not cardpointe_sandbox_ledger_enabled():
        return JSONResponse({"error":"Sandbox reversal is disabled."},403)
    try:
        credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,"uat")
        if not credentials or not credentials["site"].lower().endswith("-uat"):
            raise ValueError("Configure UAT merchant first.")
        gateway=cardpointe.CardPointe(**credentials)
        with closing(get_rw()) as db:
            if db.execute("""SELECT 1 FROM storefront_payment_sessions s JOIN gateway_payment_attempts a
                    ON a.checkout_key=s.request_key WHERE a.id=?""",(attempt_id,)).fetchone():
                return JSONResponse({"error":"Use Web Orders to reject or check this website payment."},409)
            action=gateway_reversals.reverse if operation=="reverse" else gateway_reversals.reconcile
            result=action(db,gateway,attempt_id,actor,administrator=administrator)
        return JSONResponse({"id":result["id"],"kind":result["kind"],"status":result["status"],
            "amount_cents":result["amount_cents"],"order_saved":False},headers={"Cache-Control":"no-store"})
    except (ValueError,LookupError,OSError,sqlite3.Error,cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Reversal not confirmed. Review processor evidence before any further action."},409)


@app.post("/api/settings/cardpointe/sandbox/{attempt_id}/reversal/{operation}")
async def cardpointe_sandbox_reversal(request: Request,attempt_id: str,operation: str):
    if denied := await guard(request):
        return denied
    if denied := sandbox_admin(request):
        return denied
    if operation not in ("reverse","reconcile"):
        return JSONResponse({"error":"Unknown reversal action."},400)
    if request.headers.get("origin")!=str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)
    return await run_in_threadpool(sandbox_reverse,attempt_id,str(staff.CURRENT.get().id),operation,administrator=True)


def production_payment_guard(request,permission,*,pos_checkout=False,require_enabled=True):
    u=staff.CURRENT.get()
    enabled = cardpointe_production_enabled() or pos_checkout and cardpointe_pos_production_enabled()
    if DEMO_MODE or require_enabled and not enabled:
        return JSONResponse({"error":"Production payments are disabled."},403)
    if not u or not u.allows(permission) or not u.location or not u.register:
        return JSONResponse({"error":"An authorized collecting register is required."},403)
    if request.url.scheme!="https" or (request.method=="POST" and request.headers.get("origin")!=str(request.base_url).rstrip("/")):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)


async def sandbox_order_submit(request,body,token,expiry,*,recovery_body=None,**options):
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            body,token,expiry=production_payment_payload({'checkout':body,'token':token,'expiry':expiry})
            if not cardpointe_sandbox_ledger_enabled():
                return JSONResponse({'error':'Sandbox order posting is disabled.'},403)
            credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,'uat')
            if not credentials or not credentials['site'].lower().endswith('-uat'):
                return JSONResponse({'error':'Sandbox gateway unavailable.'},409)
            gateway=cardpointe.CardPointe(**credentials)
            user=staff.CURRENT.get()
            if not user or not user.allows('sell') or not user.location or not user.register:
                return JSONResponse({'error':'An authorized selling register is required.'},403)
            kind='register' if options.get('retail_checkout') else 'order'
            body,recovery_body=freeze_cardpointe_pos_checkout(body,recovery_body,kind,user)
            def save_draft(db,stamp):
                order_drafts.checkout(db,body['request_key'],body.get("order_draft_revision"),user)
                if 'split_order_id' in body:
                    split_payments.check_reservation(db,body)
                gateway_recovery_drafts.put(db,SECRET,key=body['request_key'],actor=str(user.id),
                    location=user.location,register=user.register,kind=kind,
                    body=recovery_body if kind=='register' else body,created_at=stamp)
            result=await gateway_sandbox_ledger.complete_order(sys.modules[__name__],request,body,
                gateway=gateway,actor=str(user.id),token=token,expiry=expiry,
                pos_checkout=True,on_reserve=save_draft,**options)
            if isinstance(result,Response):
                return result
            return {'status':'approved','order_saved':True,'order':result}
    except (ValueError,LookupError,KeyError,OSError,sqlite3.Error):
        return JSONResponse({'error':'Test checkout is busy or unavailable. Review the original reference.'},409)


def sandbox_collection_guard(request):
    u=staff.CURRENT.get()
    if not cardpointe_sandbox_account_enabled():
        return JSONResponse({'error':'Sandbox account payments are disabled.'},403)
    if not u or not u.allows('collect') or not u.location or not u.register:
        return JSONResponse({'error':'An authorized collecting register is required.'},403)
    if request.url.scheme!='https':
        return JSONResponse({'error':'HTTPS is required.'},403)


def sandbox_collection_submit(customer_id,body,user,token,expiry):
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            if not cardpointe_sandbox_account_enabled():
                return JSONResponse({'error':'Sandbox account payments are disabled.'},403)
            credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,'uat')
            if not credentials or not credentials['site'].lower().endswith('-uat'):
                raise ValueError('Sandbox gateway unavailable.')
            gateway=cardpointe.CardPointe(**credentials)
            result=gateway_sandbox_ledger.complete_collection(sys.modules[__name__],gateway,customer_id,body,user,
                preflight=gateway_account_preflight,post_collection=gateway_account_post,token=token,expiry=expiry)
            if isinstance(result,Response):
                return result
            return {'status':'approved','collection_saved':True,'collection':result}
    except (ValueError,OSError):
        return JSONResponse({'error':'Test payment unavailable. Review the original reference.'},409)


def production_payment_payload(payload):
    if set(payload)!={"checkout","token","expiry"} or not isinstance(payload["checkout"],dict):
        raise ValueError("Send a reviewed checkout and hosted payment token.")
    token,expiry=payload["token"],payload["expiry"]
    if token is None and expiry is None:
        return payload["checkout"],None,None
    if not isinstance(token,str) or not re.fullmatch(r"9[0-9]{15}",token) or not isinstance(expiry,str) or not re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}",expiry):
        raise ValueError("Expected hosted card token and expiration.")
    return payload["checkout"],token,expiry


def production_gateway():
    credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,"production")
    if not credentials or credentials["site"].lower().endswith("-uat"):
        raise ValueError("Production gateway unavailable.")
    return cardpointe.CardPointe(**credentials)


def assigned_production_terminal(u,gateway):
    config=cardpointe_terminal_config.read(CARDPOINTE_CONFIG,"production")
    if not config or config["merchant_id"]!=gateway.merchant_id:
        raise ValueError("Matching production terminal merchant required.")
    hsn=config["registers"].get(str(u.register))
    if not hsn:
        raise ValueError("No production terminal assigned to this register.")
    return cardpointe_terminal.Terminal(config["merchant_id"],config["api_key"],environment="production"),hsn


def freeze_cardpointe_pos_checkout(body,recovery_body,kind,user):
    """Freeze server defaults and reuse the original defaults on a recovery retry."""
    body=deepcopy(body)
    recovery_body=deepcopy(recovery_body) if recovery_body is not None else None
    with closing(get_db()) as db:
        prior=None
        saved_identity=cardpointe_pos_checkout.get(db,SECRET,body.get('request_key'))
        if saved_identity and (saved_identity['actor'],saved_identity['location_id'],saved_identity['register_id'],saved_identity['kind'])==(
                str(user.id),user.location,user.register,kind):
            with suppress(LookupError):
                prior=gateway_recovery_drafts.get(db,SECRET,key=body['request_key'],actor=str(user.id),
                    location=user.location,register=user.register)['body']
        if 'designer' not in body and prior is not None:
            body['designer']=prior.get('designer')
        body['designer']=order_designers.checkout_name(db,body)
        if kind=='register':
            if not isinstance(recovery_body,dict):
                raise ValueError('A saved register checkout is required.')
            if prior is not None:
                for field in ('delivery_date','pickup_time'):
                    if not recovery_body.get(field):
                        body[field]=prior[field]
            recovery_body.update(designer=body['designer'],delivery_date=body['delivery_date'],pickup_time=body['pickup_time'])
    return body,recovery_body


async def production_order_submit(request,body,token,expiry,*,recovery_body=None,**options):
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            use_terminal = request.query_params.get('terminal') == '1'
            if denied:=production_payment_guard(request,"sell",pos_checkout=not use_terminal,require_enabled=use_terminal):
                return denied
            gateway=production_gateway()
            u=staff.CURRENT.get()
            kind='register' if options.get('retail_checkout') else 'order'
            body,recovery_body=freeze_cardpointe_pos_checkout(body,recovery_body,kind,u)
            def save_draft(db,stamp):
                order_drafts.checkout(db,body['request_key'],body.get("order_draft_revision"),u)
                saved=recovery_body if kind=='register' else body
                gateway_recovery_drafts.put(db,SECRET,key=body['request_key'],actor=str(u.id),
                    location=u.location,register=u.register,kind=kind,body=saved,created_at=stamp)
                if 'split_order_id' in body:
                    split_payments.check_reservation(db,body)
                else:
                    inventory_reservations.reserve_pos_checkout(db, body['request_key'], body.get('items', []))
            recovery=save_draft
            if use_terminal:
                if token is not None or expiry is not None:
                    raise ValueError("Choose one payment entry method.")
                with cardpointe_terminal_config.lock(CARDPOINTE_CONFIG,"production"):
                    terminal,hsn=assigned_production_terminal(u,gateway)
                    result = await gateway_production.complete_order(sys.modules[__name__],request,body,
                        gateway=gateway,actor=str(u.id),terminal=terminal,hsn=hsn,on_reserve=recovery,**options)
            else:
                result = await gateway_production.complete_order(sys.modules[__name__],request,body,
                    gateway=gateway,actor=str(u.id),token=token,expiry=expiry,on_reserve=recovery,pos_checkout=True,**options)
            if isinstance(result, Response) and isinstance(body.get('request_key'), str):
                with closing(get_rw()) as db, db:
                    db.execute('BEGIN IMMEDIATE')
                    inventory_reservations.release_declined_payment(db, body['request_key'])
            return result
    except (ValueError,LookupError,KeyError,OSError,sqlite3.Error):
        return JSONResponse({"error":"Payment service busy or unavailable. Keep the original checkout reference."},409)


def production_collection_submit(customer_id,body,u,token,expiry,use_terminal=False):
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            gateway=production_gateway()
            def save_draft(db,stamp):
                saved={'request_key':body['request_key'],'customer_id':str(customer_id),'checkout':body}
                gateway_recovery_drafts.put(db,SECRET,key=body['request_key'],actor=str(u.id),
                    location=u.location,register=u.register,kind='collection',body=saved,created_at=stamp)
            if use_terminal:
                if token is not None or expiry is not None:
                    raise ValueError("Choose one payment entry method.")
                with cardpointe_terminal_config.lock(CARDPOINTE_CONFIG,"production"):
                    terminal,hsn=assigned_production_terminal(u,gateway)
                    return gateway_production.complete_collection(sys.modules[__name__],gateway,customer_id,body,u,
                        preflight=gateway_account_preflight,post_collection=gateway_account_post,terminal=terminal,hsn=hsn,on_reserve=save_draft)
            return gateway_production.complete_collection(sys.modules[__name__],gateway,customer_id,body,u,
                preflight=gateway_account_preflight,post_collection=gateway_account_post,token=token,expiry=expiry,on_reserve=save_draft)
    except (ValueError,OSError):
        return JSONResponse({"error":"Payment service busy or unavailable. Keep the original collection reference."},409)


@app.get("/api/cardpointe/production/context")
async def production_payment_context(request: Request,scope: str=''):
    if denied:=await guard(request):
        return denied
    u=staff.CURRENT.get()
    if not u or not (u.allows("sell") or u.allows("collect")):
        return JSONResponse({"error":"Payment permission required."},403)
    if scope not in ('', 'collection', 'order', 'register'):
        return JSONResponse({'error':'Choose a supported checkout scope.'},400)
    pos_scope=scope in ('order','register')
    if pos_scope and not u.allows('sell'):
        return JSONResponse({'error':'Selling permission required.'},403)
    unresolved=[]
    if not DEMO_MODE:
        try:
            with closing(get_db()) as db:
                unresolved=gateway_attempts.unresolved_staff(db,str(u.id))
        except (ValueError,sqlite3.Error,OSError):
            return JSONResponse({"error":"Payment status is unavailable. Do not collect another card payment until it is checked."},503,
                headers={"Cache-Control":"no-store"})
        if unresolved and request.url.scheme!="https":
            return JSONResponse({"error":"A prior card payment needs review. Sign in over HTTPS before collecting another card payment."},403,
                headers={"Cache-Control":"no-store"})
    permitted=not DEMO_MODE and request.url.scheme=="https" and bool(u.location and u.register)
    full_enabled=cardpointe_production_enabled()
    scoped_enabled=pos_scope and cardpointe_pos_production_enabled()
    enabled=bool(permitted and (full_enabled or scoped_enabled))
    state=(cardpointe_pos_checkout_status('production') if scoped_enabled
           else cardpointe_activation_status() if enabled else {})
    terminal_ready=False
    if enabled and full_enabled:
        try:
            config=cardpointe_terminal_config.read(CARDPOINTE_CONFIG,"production")
            terminal_ready=bool(config and config["merchant_id"]==state["merchant_id"] and config["registers"].get(str(u.register)))
        except (ValueError,OSError):
            pass
    return JSONResponse({"enabled":enabled,"site":state.get("site",""),"allow_external":state.get("allow_external",True),
        "terminal_enabled":terminal_ready,"unresolved":unresolved,
        'recovery_enabled':bool(permitted and (pos_scope or full_enabled))},
        headers={"Cache-Control":"no-store"})


def remember_production_quote(result, kind):
    if isinstance(result, Response):
        return result
    try:
        with closing(get_rw()) as db:
            cardpointe_register.quote(db, staff.CURRENT.get(), kind, result)
        return result
    except (ValueError, sqlite3.Error, OSError):
        return JSONResponse({"error":"Cannot save the checkout reference. Review the original payment before continuing."}, 409)


def record_production_failure(result, body, kind):
    # Never infer failure from a transport error, or close a reserved attempt.
    if isinstance(result, Response) and 400 <= result.status_code < 500 and isinstance(body, dict):
        try:
            with closing(get_rw()) as db:
                cardpointe_register.reject_before_reservation(db, staff.CURRENT.get(), body.get("request_key"), kind)
        except (ValueError, sqlite3.Error, OSError):
            # The original error and the cashier's unresolved reference must survive.
            pass
    return result


def reconcile_production_payment(db, gateway, row):
    # Both admin inquiry and cashier recovery hold the processor lock.
    row = gateway_attempts.recover_interrupted_sender(db, row["id"])
    row = cardpointe_execution.reconcile(db, gateway, row["id"], environment="production")
    if row["status"] == "declined":
        with gateway_attempts.transaction(db):
            inventory_reservations.release_declined_payment(db, row["checkout_key"])
    return row


def production_recovery_lookup(checkout_key,u,*,reconcile=False):
    if DEMO_MODE or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}",checkout_key):
        return JSONResponse({"error":"Payment reference not found."},404)
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            with closing(get_rw() if reconcile else get_db()) as db:
                rows=db.execute("""SELECT id FROM gateway_payment_attempts
                    WHERE provider='cardpointe' AND environment='production' AND checkout_key=? AND actor=?""",
                    (checkout_key,str(u.id))).fetchall()
                if not rows:
                    rejected = cardpointe_register.rejected(db, u, checkout_key)
                    if rejected:
                        return JSONResponse(rejected, headers={"Cache-Control":"no-store"})
                if len(rows)!=1:
                    return JSONResponse({"error":"Payment reference not found."},404)
                row=gateway_attempts.get(db,rows[0][0])
                saved=cardpointe_pos_checkout.get(db,SECRET,checkout_key)
                if saved and (not cardpointe_pos_checkout.matches(saved,row)
                        or (saved['actor'],saved['location_id'],saved['register_id'])!=(str(u.id),u.location,u.register)
                        or not u.allows('sell')):
                    return JSONResponse({'error':'Payment reference not found for this selling register.'},404)
                if reconcile and row["status"] in ("sending","uncertain","review"):
                    if not cardpointe_production_enabled() and not cardpointe_pos_attempt_allowed(
                            db,row['id'],actor=str(u.id),location=u.location,register=u.register):
                        return JSONResponse({'error':'The original payment identity is unavailable for reconciliation.'},403)
                    gateway=production_gateway()
                    if gateway.merchant_id!=row["merchant"]:
                        raise ValueError("Merchant configuration does not match the payment.")
                    row = reconcile_production_payment(db, gateway, row)
                return JSONResponse({k:row[k] for k in ("id","checkout_key","status","amount_cents","ledger_key","updated_at")},
                    headers={"Cache-Control":"no-store"})
    except (ValueError,LookupError,OSError,sqlite3.Error,cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Payment evidence is unavailable. Do not submit a new charge."},409)


@app.get("/api/cardpointe/production/recovery/{checkout_key}")
async def production_payment_recovery_status(request: Request,checkout_key: str):
    if denied:=await guard(request):
        return denied
    u=staff.CURRENT.get()
    if request.url.scheme!="https" or not (u.allows("sell") or u.allows("collect")):
        return JSONResponse({"error":"Payment permission and HTTPS required."},403)
    return await run_in_threadpool(production_recovery_lookup,checkout_key,u)


@app.post("/api/cardpointe/production/recovery/{checkout_key}")
async def production_payment_recovery(request: Request,checkout_key: str):
    if denied:=await guard(request):
        return denied
    u=staff.CURRENT.get()
    if request.url.scheme!="https" or request.headers.get("origin")!=str(request.base_url).rstrip("/") or not (u.allows("sell") or u.allows("collect")):
        return JSONResponse({"error":"Same-origin HTTPS and payment permission required."},403)
    return await run_in_threadpool(production_recovery_lookup,checkout_key,u,reconcile=True)


@app.get("/api/cardpointe/production/recovery/{checkout_key}/draft")
async def production_payment_recovery_draft(request: Request,checkout_key: str):
    if denied:=await guard(request):
        return denied
    u=staff.CURRENT.get()
    if DEMO_MODE or request.url.scheme!="https" or not u or not (u.allows("sell") or u.allows("collect")) or not u.location or not u.register:
        return JSONResponse({"error":"Payment permission and HTTPS are required."},403,headers={"Cache-Control":"no-store"})
    try:
        with closing(get_db()) as db:
            row=db.execute("""SELECT id FROM gateway_payment_attempts WHERE checkout_key=? AND actor=?
                AND provider='cardpointe' AND environment='production' AND status!='declined'
                AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x WHERE x.attempt_id=gateway_payment_attempts.id)""",
                (checkout_key,str(u.id))).fetchone()
            if not row: raise LookupError
            result=gateway_recovery_drafts.get(db,SECRET,key=checkout_key,actor=str(u.id),location=u.location,register=u.register)
            if not u.allows("collect" if result["kind"]=="collection" else "sell"):
                raise LookupError
        return JSONResponse(result,headers={"Cache-Control":"no-store"})
    except (LookupError,ValueError,sqlite3.Error,OSError):
        return JSONResponse({"error":"Recovery draft not found or could not be verified."},404,headers={"Cache-Control":"no-store"})


@app.get("/api/settings/cardpointe/production/register")
async def production_transaction_register(request: Request, reference: str = "", employee: str = "",
                                          amount: str = "", day: str = "", status: str = "", page: int = 1):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme != "https":
        return JSONResponse({"error": "HTTPS required."}, 403)
    location = staff.CURRENT.get().location

    def load():
        with closing(get_db()) as db:
            return cardpointe_register.report(db, staff.location_time_zone(db, location),
                reference=reference, employee=employee, amount=amount, day=day, status=status, page=page)
    try:
        return JSONResponse(await run_in_threadpool(load), headers={"Cache-Control":"no-store"})
    except ValueError as exc:
        return JSONResponse({"error":str(exc)}, 400)


@app.get("/api/settings/cardpointe/production/review")
async def production_review_queue(request: Request):
    if denied:=await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!="https":
        return JSONResponse({"error":"HTTPS required."},403)
    with closing(get_db()) as db:
        rows=[dict(row) for row in db.execute("""SELECT g.id,g.checkout_key,g.status,g.amount_cents,g.actor,g.updated_at,
                CASE WHEN EXISTS(SELECT 1 FROM storefront_payment_sessions s WHERE s.request_key=g.checkout_key)
                    THEN 'storefront' ELSE 'staff' END AS channel
            FROM gateway_payment_attempts g WHERE g.provider='cardpointe' AND g.environment='production'
            AND g.status IN ('pending','sending','uncertain','review','approved')
            AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x WHERE x.attempt_id=g.id)
            ORDER BY g.created_at DESC LIMIT 200""")]
        refunds=[{**dict(row),"channel":"checkout"} for row in db.execute("""SELECT request_key,attempt_id,status,
            amount_cents,actor,updated_at FROM gateway_refund_intents WHERE status!='posted'
            ORDER BY created_at DESC LIMIT 100""")]
        refunds.extend({**dict(row),"channel":"collection"} for row in db.execute("""SELECT request_key,attempt_id,status,
            amount_cents,actor,updated_at FROM gateway_collection_refund_intents WHERE status!='posted'
            ORDER BY created_at DESC LIMIT 100"""))
        refunds.extend({**dict(row),"channel":"account-void"} for row in db.execute("""SELECT request_key,attempt_id,status,
            amount_cents,actor,updated_at FROM gateway_collection_void_batches WHERE status!='posted'
            ORDER BY created_at DESC LIMIT 100"""))
        posted=[dict(row) for row in db.execute("""SELECT g.checkout_key,g.amount_cents,g.actor,g.updated_at,g.ledger_key,
            p.entity_id FROM gateway_payment_attempts g LEFT JOIN payments p ON g.ledger_key='payments:' || p.id
            WHERE g.provider='cardpointe' AND g.environment='production'
            AND g.status='posted' ORDER BY g.updated_at DESC LIMIT 50""")]
        for row in posted:
            row["invoices"]=[]
            if row["ledger_key"].startswith("account:"):
                row["invoices"]=[dict(invoice) for invoice in db.execute("""SELECT DISTINCT o.entity_id,o.increment_id
                    FROM invoice_collections c JOIN orders o ON o.entity_id=c.entity_id
                    WHERE c.account_request_key=? ORDER BY o.entity_id""",(row["ledger_key"][8:],))]
    return JSONResponse({"attempts":rows,"refunds":refunds,"recent_posted":posted},headers={"Cache-Control":"no-store"})


def admin_production_inquire(attempt_id):
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            with closing(get_rw()) as db:
                row=gateway_attempts.get(db,attempt_id)
                if row["provider"]!="cardpointe" or row["environment"]!="production":
                    raise LookupError
                gateway=production_gateway()
                if row["merchant"]!=gateway.merchant_id:
                    raise ValueError("Merchant identity changed.")
                if row["status"] in ("sending","uncertain","review"):
                    if not (cardpointe_production_enabled()
                            or cardpointe_storefront_attempt_allowed(db,row['id'])
                            or cardpointe_pos_attempt_allowed(db,row['id'])):
                        raise ValueError('The original payment identity is unavailable for reconciliation.')
                    row = reconcile_production_payment(db, gateway, row)
                return JSONResponse({k:row[k] for k in ("id","checkout_key","status","amount_cents","ledger_key","updated_at")},
                    headers={"Cache-Control":"no-store"})
    except LookupError:
        return JSONResponse({"error":"Payment reference not found."},404)
    except (ValueError,OSError,sqlite3.Error,cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Processor outcome remains unverified. Do not charge again."},409)


@app.post("/api/settings/cardpointe/production/review/{attempt_id}/inquire")
async def production_review_inquire(request: Request,attempt_id: str):
    if denied:=await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!="https" or request.headers.get("origin")!=str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS required."},403)
    return await run_in_threadpool(admin_production_inquire,attempt_id)


def resolve_unprocessed_checkout(token, operator, body):
    headers = {"Cache-Control":"no-store"}
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG), closing(get_rw()) as db:
            result = cardpointe_register.resolve(sys.modules[__name__], db, token, operator, body)
            return JSONResponse(result, headers=headers)
    except PermissionError:
        return JSONResponse({"error":"Administrator session changed. Sign in again."}, 403, headers=headers)
    except (OSError, sqlite3.Error, LookupError, cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Cannot verify or close this checkout. Do not charge again."}, 409, headers=headers)
    except ValueError as exc:
        return JSONResponse({"error":str(exc)}, 409, headers=headers)


@app.post("/api/settings/cardpointe/production/resolve-not-processed")
async def production_resolve_not_processed(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme != "https" or request.headers.get("origin") != str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS required."}, 403)
    body = await json_object(request, 4096)
    return await run_in_threadpool(resolve_unprocessed_checkout, request.cookies.get(COOKIE), staff.CURRENT.get(), body)


def admin_recovery_retention_action(token,operator,body,operation):
    try:
        with closing(get_rw()) as db:
            with gateway_attempts.transaction(db):
                current=staff.session(db,token)
                if (not current or not current.admin or current.must_change_password or
                    (current.id,current.location,current.register)!=(operator.id,operator.location,operator.register)):
                    return JSONResponse({"error":"Administrator session or register changed."},403)
                if operation=='preview':
                    if set(body)!={'days'}:
                        raise ValueError('Choose a retention period.')
                    plan=gateway_recovery_drafts.retention_plan(db,SECRET,body['days'])
                    result={key:plan[key] for key in ('days','cutoff','count','review_hash')}
                else:
                    if set(body)!={'days','review_hash'}:
                        raise ValueError('Review cleanup before continuing.')
                    result=gateway_recovery_drafts.retention_apply(db,SECRET,body['days'],body['review_hash'])
                    if result['count']:
                        audit(db,'gateway_recovery_drafts','retention','cleanup',None,json.dumps(result),actor=current.username)
                    result['ok']=True
                return JSONResponse(result,headers={"Cache-Control":"no-store"})
    except (ValueError,sqlite3.Error,OSError):
        return JSONResponse({"error":"The cleanup could not be completed. Review the eligible drafts again."},409,
                            headers={"Cache-Control":"no-store"})


@app.post("/api/settings/cardpointe/production/recovery-retention/{operation}")
async def admin_recovery_retention(request: Request,operation: str):
    if denied:=await cardpointe_admin_guard(request): return denied
    if operation not in ('preview','apply'):
        return JSONResponse({"error":"Unknown action."},404)
    if request.url.scheme!='https' or request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({"error":"Same-origin HTTPS required."},403)
    body=await json_object(request,4096)
    if not isinstance(body,dict): return JSONResponse({"error":"Invalid request."},400)
    return await run_in_threadpool(admin_recovery_retention_action,request.cookies.get(COOKIE),staff.CURRENT.get(),body,operation)


def admin_collection_void_action(token,operator,body,operation):
    if not cardpointe_production_enabled() or DEMO_MODE:
        return JSONResponse({"error":"Production gateway refunds are disabled."},403)
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            if not cardpointe_production_enabled():
                return JSONResponse({"error":"Production gateway refunds are disabled."},403)
            with closing(get_rw()) as db:
                current=staff.session(db,token)
                if (not current or not current.admin or current.must_change_password or
                    (current.id,current.location,current.register)!=(operator.id,operator.location,operator.register)):
                    return JSONResponse({"error":"Administrator session or register changed."},403)
                gateway=production_gateway()
                if operation=='preview':
                    if set(body)!={"collection_id"} or type(body['collection_id']) is not int:
                        raise ValueError("Choose an account payment allocation.")
                    result=gateway_collection_refunds.plan_full_void(db,gateway,current,body['collection_id'])
                    return JSONResponse(result,headers={"Cache-Control":"no-store"})
                if operation=='recover':
                    if set(body)!={'request_key'} or not isinstance(body['request_key'],str):
                        raise ValueError('Choose an existing void reference.')
                    intent=gateway_collection_refunds.reconcile_batch(db,gateway,body['request_key'],current)
                    if intent['status']=='verified':
                        intent=gateway_collection_refunds.post_batch(sys.modules[__name__],db,body['request_key'],current)
                    if intent['status']!='posted':
                        return JSONResponse({"error":"The void is not verified. Retry only this reference.",
                            "request_key":body['request_key'],"status":intent['status']},409,headers={"Cache-Control":"no-store"})
                    return JSONResponse({"ok":True,"request_key":body['request_key'],"status":"posted"},headers={"Cache-Control":"no-store"})
                if set(body)!={"collection_id","expected","reason","request_key","review_hash"}:
                    raise ValueError("Review the full void before submitting.")
                intent=gateway_collection_refunds.send_batch(db,gateway,current,key=body['request_key'],
                    collection_id=body['collection_id'],expected=body['expected'],reason=body['reason'],review_hash=body['review_hash'])
                if intent['status'] in ('sending','uncertain','review'):
                    intent=gateway_collection_refunds.reconcile_batch(db,gateway,body['request_key'],current)
                if intent['status']=='verified':
                    intent=gateway_collection_refunds.post_batch(sys.modules[__name__],db,body['request_key'],current)
                if intent['status']!='posted':
                    return JSONResponse({"error":"The void is not verified. Retry only this reference.",
                        "request_key":body['request_key'],"status":intent['status']},409,headers={"Cache-Control":"no-store"})
                return JSONResponse({"ok":True,"request_key":body['request_key'],"status":"posted"},headers={"Cache-Control":"no-store"})
    except (ValueError,LookupError,OSError,sqlite3.Error,cardpointe.GatewayUncertain):
        if operation=='preview':
            return JSONResponse({"error":"The full account void cannot be reviewed right now. No void was sent."},409,
                headers={"Cache-Control":"no-store"})
        return JSONResponse({"error":"The void could not be confirmed. Keep the original reference and do not send another.",
            "request_key":body.get('request_key')},409,headers={"Cache-Control":"no-store"})


@app.post("/api/settings/cardpointe/production/account-void/{operation}")
async def admin_collection_void(request: Request,operation: str):
    if denied:=await cardpointe_admin_guard(request): return denied
    if operation not in ('preview','submit','recover'):
        return JSONResponse({"error":"Unknown action."},404)
    if request.url.scheme!='https' or request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({"error":"Same-origin HTTPS required."},403)
    body=await json_object(request,4096)
    if not isinstance(body,dict): return JSONResponse({"error":"Invalid request."},400)
    return await run_in_threadpool(admin_collection_void_action,request.cookies.get(COOKIE),staff.CURRENT.get(),body,operation)


@app.post("/api/orders/cardpointe/production/preflight")
async def production_order_preflight(request: Request):
    if denied:=await guard(request):
        return denied
    if denied:=production_payment_guard(request,"sell",pos_checkout=True):
        return denied
    result = await create_order_body(request,await json_object(request,STANDARD_JSON_LIMIT),gateway_preflight=True)
    return await run_in_threadpool(remember_production_quote, result, "order")


@app.post("/api/orders/cardpointe/production/submit")
async def production_order_payment(request: Request):
    if denied:=await guard(request):
        return denied
    if denied:=production_payment_guard(request,"sell",pos_checkout=True,require_enabled=False):
        return denied
    payload = await json_object(request,STANDARD_JSON_LIMIT)
    try:
        body,token,expiry=production_payment_payload(payload)
    except ValueError as exc:
        return await run_in_threadpool(record_production_failure, JSONResponse({"error":str(exc)},400),
                                       payload.get("checkout"), "order")
    result = await production_order_submit(request,body,token,expiry)
    return await run_in_threadpool(record_production_failure, result, body, "order")


@app.post("/api/orders/cardpointe/preflight")
async def cardpointe_order_preflight(request: Request):
    if denied := await guard(request):
        return denied
    if denied := gateway_preview_allowed(request):
        return denied
    body = await json_object(request, STANDARD_JSON_LIMIT)
    return await create_order_body(request, body, gateway_preflight=True)


@app.get("/api/cardpointe/attempts/{attempt_id}")
async def cardpointe_attempt_status(attempt_id: str, request: Request):
    if denied := await guard(request):
        return denied
    if denied := gateway_preview_allowed(request):
        return denied
    with closing(get_db()) as db:
        try:
            row = gateway_attempts.get(db, attempt_id)
        except LookupError:
            return JSONResponse({"error": "Payment attempt not found."}, 404)
        if row["actor"] != str(staff.CURRENT.get().id) or row["environment"] != "uat":
            return JSONResponse({"error": "Payment attempt not found."}, 404)
        return JSONResponse({key: row[key] for key in ("id","status","amount_cents","updated_at")},
                            headers={"Cache-Control": "no-store"})


@app.get("/api/order-drafts")
async def order_draft_list(request: Request):
    if denied := await guard(request):
        return denied
    user = staff.CURRENT.get()
    if user.location is None:
        return JSONResponse({"error": "Select a selling location."}, 400)
    with closing(get_db()) as con:
        return {"rows": order_drafts.list_for(con,user)}


@app.get("/api/order-drafts/{draft_id}")
async def order_draft_read(draft_id: str, request: Request):
    if denied := await guard(request):
        return denied
    try:
        with closing(get_db()) as con:
            return order_drafts.read(con,draft_id,staff.CURRENT.get())
    except LookupError as exc:
        return JSONResponse({"error": str(exc)},404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)},409)


@app.put("/api/order-drafts/{draft_id}")
async def order_draft_save(draft_id: str, request: Request):
    if denied := await guard(request):
        return denied
    user = staff.CURRENT.get()
    if user.location is None:
        return JSONResponse({"error": "Select a selling location."},400)
    body=await json_object(request, 150*1024)
    try:
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            return order_drafts.save(con,draft_id,user,body.get("revision"),body.get("payload"),now_iso())
    except LookupError as exc:
        return JSONResponse({"error": str(exc)},404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)},409)


@app.post("/api/order-drafts/{draft_id}/delete")
async def order_draft_delete(draft_id: str, request: Request):
    if denied := await guard(request):
        return denied
    body=await json_object(request)
    try:
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            order_drafts.delete(con,draft_id,staff.CURRENT.get(),body.get("revision"))
            return {"ok":True}
    except LookupError as exc:
        return JSONResponse({"error": str(exc)},404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)},409)


@app.post("/api/orders")
async def create_order(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, 1024 * 1024)
    return await create_order_body(request, body)


async def create_order_body(request, body, *, retail_checkout=False, retail_pickup=False, retail_taken=False, paper_entry=None, approved_gateway_attempt=None, gateway_preflight=False, gateway_environment='production', web_reviewer=None, clover_sale=False, clover_preview=False):
    if not isinstance(body, dict) or type(body.get("print_receipt", False)) is not bool:
        return JSONResponse({"error": "Send a valid order with an on or off receipt option."}, 400)
    if body.get("new_customer") is not None and not isinstance(body.get("new_customer"), dict):
        return JSONResponse({"error": "New customer must be an object."}, 400)
    if "amount_paid" in body and not isinstance(body.get("payment"), dict) and body["amount_paid"] not in (None, "", 0, "0", "0.00"):
        return JSONResponse({"error": "Enter the amount using a payment method."}, 400)
    if branch_id() is None:
        return JSONResponse({"error": "Select a selling location."}, 400)
    user = staff.CURRENT.get()
    if body.get("payment_method") == payment_types.WRITE_OFF:
        if not user.allows("write_off"):
            return JSONResponse({"error": "A staff member with write-off permission must record this order."}, 403)
        if retail_checkout or paper_entry is not None or web_reviewer is not None or body.get("print_receipt"):
            return JSONResponse({"error": "Write-off orders use staff Take Order and do not issue payment receipts."}, 400)
    if type(body.get('delivery_fee_override', False)) is not bool:
        return JSONResponse({'error':'Choose whether to override the delivery fee.'},400)
    items = body.get("items")
    if not isinstance(items, list):
        return JSONResponse({"error": "Order items must be a list."}, 400)
    try:
        discounts = [order_pricing.amount(body.get("discount_total"), "Order discount")] + [
            order_pricing.amount(item.get("discount"), "Item discount") for item in items if isinstance(item, dict)]
        if "sale_discount" in body:
            discounts.append(order_pricing.sale_discount_value(body["sale_discount"]))
    except (ValueError, DecimalException) as exc:
        return JSONResponse({"error": str(exc)}, 400)
    if any(discounts) and not user.allows("approvals"):
        return JSONResponse({"error": "A manager must approve discounts."}, 403)
    if body.get("delivery_route_override") and not user.allows("approvals"):
        return JSONResponse({"error": "A manager must approve the delivery override."}, 403)
    request_key = body.get("request_key")
    if request_key is not None and (not isinstance(request_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", request_key)):
        return JSONResponse({"error": "Invalid checkout reference."}, 400)
    if gateway_environment not in ('production','uat'):
        return JSONResponse({"error":"Invalid payment environment."},400)
    if approved_gateway_attempt is not None:
        allowed=cardpointe_production_enabled() if gateway_environment=='production' else cardpointe_sandbox_ledger_enabled()
        with closing(get_db()) as payment_db:
            scoped=payment_db.execute('''SELECT 1 FROM cardpointe_pos_checkouts p
                JOIN gateway_payment_attempts g ON g.checkout_key=p.checkout_key WHERE g.id=?''',
                (approved_gateway_attempt,)).fetchone()
            if scoped:
                allowed=cardpointe_pos_attempt_allowed(payment_db,approved_gateway_attempt,
                    checkout_key=request_key,environment=gateway_environment,actor=str(user.id),
                    location=user.location,register=user.register,kind='register' if retail_checkout else 'order')
            elif not allowed:
                allowed=(gateway_environment=='production' and cardpointe_storefront_attempt_allowed(
                    payment_db,approved_gateway_attempt,checkout_key=request_key)) or cardpointe_pos_attempt_allowed(
                    payment_db,approved_gateway_attempt,checkout_key=request_key,environment=gateway_environment,
                    actor=str(user.id),location=user.location,register=user.register,
                    kind='register' if retail_checkout else 'order')
        if not allowed:
            return JSONResponse({"error":"Payments for this environment are disabled."},403)
    if (approved_gateway_attempt is not None or gateway_preflight) and (DEMO_MODE or paper_entry is not None or not request_key):
        return JSONResponse({"error": "Integrated payment requires a supported checkout reference."}, 400)
    if any(key in body for key in ('gateway_attempt_id', 'card_token', 'cardpointe_token')):
        return JSONResponse({"error": "Integrated payment is not available through this endpoint."}, 400)
    payload_hash = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if approved_gateway_attempt is not None:
        payload_hash = hashlib.sha256((payload_hash + ':' + approved_gateway_attempt).encode()).hexdigest()
    with closing(get_rw()) as con:
        con.execute("BEGIN IMMEDIATE")
        test_customer = body.get('customer_id')
        if isinstance(test_customer,str) and test_customer.isdecimal():
            test_customer=int(test_customer)
        is_marked_test = type(test_customer) is int and con.execute(
            'SELECT 1 FROM cardpointe_test_accounts WHERE customer_id=?',(test_customer,)).fetchone() is not None
        if is_marked_test and (cardpointe_sandbox_cleanup.mode(con)!='uat'
                or not cardpointe_test_accounts.is_test_account(con,test_customer)
                or body.get('wire_out') is not None):
            return JSONResponse({'error':'Sandbox test accounts may be used only for local sandbox orders.'},409)
        if request_key:
            if gateway_attempts.closed(con, request_key):
                return JSONResponse({"error":"Payment reference closed. Review the balance and use a fresh checkout."},409)
            saved = con.execute("SELECT * FROM checkout_requests WHERE request_key=?", (request_key,)).fetchone()
            if saved:
                if gateway_preflight:
                    return JSONResponse({'error': 'Checkout is already completed.'}, 409)
                if (saved["staff_id"], saved["location_id"], saved["register_id"], saved["payload_hash"]) != (
                        user.id, branch_id(), user.register, payload_hash):
                    return JSONResponse({"error": "This checkout reference is already in use."}, 409)
                result = json.loads(saved["response"])
                if (not con.execute("SELECT 1 FROM orders WHERE entity_id=?", (result["entity_id"],)).fetchone()
                        or order_refunds.removed(con, result["entity_id"])):
                    return JSONResponse({"error": "This checkout belongs to a deleted order. Start a new order."}, 409)
                return result
            if clover_cloud.installed(con) and con.execute(
                    "SELECT 1 FROM clover_sales WHERE checkout_key=? AND state<>'declined'",(request_key,)).fetchone():
                if not (clover_sale or clover_preview):
                    return JSONResponse({'error':'Recover the existing Clover payment.'},409)
            active = con.execute("SELECT id FROM gateway_payment_attempts WHERE checkout_key=? AND status <> 'declined'", (request_key,)).fetchone()
            if active and not gateway_preflight and approved_gateway_attempt != active[0]:
                return JSONResponse({'error': 'Resolve the existing electronic payment before completing checkout.'}, 409)
        if 'split_order_id' in body:
            if web_reviewer or paper_entry or not request_key or not isinstance(body.get('payment'),dict):
                return JSONResponse({'error':'Use a reviewed split payment.'},400)
            try:
                order_drafts.checkout(con,request_key,None,user)
                result = split_payments.post(sys.modules[__name__],con,body,preflight=gateway_preflight,
                    gateway_id=approved_gateway_attempt,environment=gateway_environment,clover=clover_sale or clover_preview)
                if not gateway_preflight:
                    con.execute("INSERT INTO checkout_requests VALUES(?,?,?,?,?,?)",
                        (request_key,user.id,user.location,user.register,payload_hash,json.dumps(result)))
                    con.commit()
                return result
            except (ValueError, ArithmeticError, LookupError) as exc:
                return JSONResponse({'error':str(exc)},409)
        try:
            order_drafts.checkout(con, request_key, body.get("order_draft_revision"), user)
            settings = read_settings(con, location=branch_id())
            if paper_entry is not None:
                quick_ticket.check_contacts(sys.modules[__name__], con, paper_entry)
            # Paper intake records the delivery fee already written on the ticket.
            # Only the private Quick Ticket adapter selects this path.
            draft = None
            storefront_policy = "storefront_delivery_policy" in body or "storefront_wire_out" in body
            if storefront_policy:
                # Only the private storefront adapter may bypass local routing.
                # Bind every policy value and routing field to its saved quote and
                # service identity; a staff API request cannot opt itself in.
                saved_web = con.execute("SELECT * FROM storefront_payment_sessions WHERE request_key=?", (request_key,)).fetchone()
                raw_checkout = json.dumps(body, sort_keys=True, separators=(",", ":"))
                if (not saved_web or not (gateway_preflight or (approved_gateway_attempt and web_reviewer))
                        or body.get("wire_out") is not None
                        or (saved_web["actor"], saved_web["location_id"], saved_web["register_id"]) != (user.id, branch_id(), user.register)
                        or saved_web["checkout"] != raw_checkout
                        or not hmac.compare_digest(saved_web["digest"], hashlib.sha256(raw_checkout.encode()).hexdigest())
                        or (not gateway_preflight and saved_web["environment"] != gateway_environment)):
                    raise ValueError("Review the saved storefront payment and delivery policy.")
                policy = body.get("storefront_delivery_policy")
                if not isinstance(policy, dict) or type(policy.get("wire_out")) is not bool:
                    raise ValueError("Storefront delivery policy is unavailable.")
                if policy["wire_out"]:
                    draft = body.get("storefront_wire_out")
                    expected_env = "development" if saved_web["environment"] == "uat" else "production"
                    if (not isinstance(draft, dict) or set(draft) != {"provider", "environment", "routing", "florist_id", "florist_name", "address", "phone"}
                            or draft["provider"] != "fsn" or draft["environment"] != expected_env
                            or draft["routing"] != "auto" or draft["florist_id"] is not None or draft["florist_name"] is not None
                            or body.get("order_type") != "Website / Wire Out" or body.get("channel_suffix") != "Web-Wire Out"):
                        raise ValueError("Storefront Wire-Out evidence is unavailable.")
                    route = None
                else:
                    if "storefront_wire_out" in body or body.get("order_type") != "Website / Delivery":
                        raise ValueError("Storefront delivery evidence is unavailable.")
                    route = {"round_trip_miles": policy["round_trip_miles"], "charge": body["delivery_charge"], "requires_override": False}
            else:
                route = None if paper_entry is not None else delivery_routing.checkout_quote(body, settings, SECRET, location=branch_id(), allow_estimate=True, paid_review=web_reviewer is not None)
            if body.get("wire_out") is not None:
                if (DEMO_MODE or not str(body.get("order_type") or "").endswith(" / Wire Out")
                        or body.get("channel_suffix") not in ("Wire Out", "Wire Out-HA")):
                    raise ValueError("Choose Wire Out as the fulfillment method.")
                draft = wire_out.options(get_db, body["wire_out"], body.get("shipping_address"))
            body["designer"] = order_designers.checkout_name(con, body)
            employee = order_intake.taker_name(con, user, body.get("employee_id"))
        except ValueError as exc:
            return wire_out.validation_error(exc)
        if route and route["charge"] is not None and not body.get("delivery_fee_override"):
            body["delivery_charge"] = route["charge"]
        elif route is None and delivery_routing.enabled(settings):
            body.setdefault("delivery_charge", 0)
        if body.get('match_sender_customer') is True and not body.get('customer_id'):
            profile = body.get('new_customer') or {}
            if not isinstance(profile.get('name'), str) or not profile['name'].strip():
                return JSONResponse({'error': 'Enter the sender name to create a customer account.'}, 400)
            if any(value is not None and not isinstance(value, str) for value in profile.values()):
                return JSONResponse({'error': 'Enter valid sender contact details.'}, 400)
            review = customer_accounts.possible_matches(customer_accounts.Accounts(con), profile)
            if review['total'] and body.get('customer_match_review') != review['review_token']:
                return JSONResponse({'error': 'Possible customer matches found. Review the sender matches and select an account or continue creating a new account.'}, 409)
        gateway_context = None
        if not clover_sale and not gateway_preflight and approved_gateway_attempt is None and paper_entry is None:
            try:
                payment=body.get('payment')
                received_method=payment_types.tender_code(payment.get('method')) if isinstance(payment,dict) else None
                selected_method=payment_types.tender_code(body.get('payment_method'))
                card_payment=(not body.get('charge_to_house_account')
                    and (received_method or selected_method)=='credit_card'
                    and all(method in (None,'credit_card') for method in (received_method,selected_method)))
                # Native checkout retains validation of custom/legacy tenders
                # and conflicting choices; only a card payment reaches this guard.
                if card_payment:
                    unresolved=cardpointe_pos_unresolved(con,str(user.id))
                    if unresolved:
                        return JSONResponse({'error':'Resolve the earlier card payment before recording an external terminal payment.',
                            'code':'prior_payment_unresolved','prior_reference':unresolved[0]['reference']},409)
                    if ((cardpointe_pos_sandbox_enabled() or cardpointe_pos_production_enabled())
                            and body.get('external_card_confirmed') is not True):
                        return JSONResponse({'error':'Confirm the card payment was completed on the external terminal.'},409)
            except ValueError as exc:
                return JSONResponse({'error':str(exc)},400)
            except sqlite3.Error:
                return JSONResponse({'error':'Card payment environment is unavailable.'},409)
        if (not clover_sale and not gateway_preflight and approved_gateway_attempt is None
                and cardpointe_production_enabled() and not cardpointe_pos_production_enabled()):
            try:
                method=payment_types.checkout_method(con,body,required=True)
                if method=="credit_card" and (not cardpointe_activation_status()["allow_external"]
                        or body.get("external_card_confirmed") is not True):
                    return JSONResponse({"error":"Use integrated card processing, or an explicitly permitted completed external card payment."},409)
            except (ValueError,OSError) as exc:
                return JSONResponse({"error":str(exc)},409)
        if clover_sale or gateway_preflight or approved_gateway_attempt is not None:
            try:
                priced = checkout_price(body, settings, con, require_payment_type=True,
                                        allow_order_exemption=not storefront_policy and web_reviewer is None)
                amount_cents = financials.cents(priced.payment_total)
                digest = gateway_checkout.context_digest(body, staff_id=user.id, location_id=branch_id(),
                    register_id=user.register, amount_cents=amount_cents)
                if payment_types.checkout_method(con, body, required=True) != 'credit_card' or not user.register:
                    raise ValueError('Integrated payment requires credit card tender and an active register.')
                if not amount_cents or priced.payment_total != priced.total:
                    raise ValueError('Integrated checkout currently requires full payment, without overpayment.')
                if body.get('wire_out') is not None:
                    raise ValueError('Integrated wire-out checkout is not supported yet.')
                if clover_sale:
                    if not clover_cloud.validate(con, {"checkout_key":request_key,"context_hash":digest,"amount_cents":amount_cents}, user):
                        raise ValueError("Clover approval does not match this checkout.")
                elif not gateway_preflight:
                    web = con.execute("SELECT 1 FROM storefront_payment_sessions WHERE request_key=?", (request_key,)).fetchone()
                    if web and (web_reviewer is None or gateway_reversals.get(con,approved_gateway_attempt)):
                        raise ValueError("Review this payment in Web Orders.")
                    gateway_context = gateway_checkout.validate_approved(con, approved_gateway_attempt,
                        checkout_key=request_key, actor=str(user.id), context_hash=digest, amount_cents=amount_cents,
                        environment=gateway_environment)
            except (ValueError, LookupError, DecimalException) as exc:
                return JSONResponse({'error': str(exc)}, 409)
        result = insert_order(con, body, employee=employee,
                              estimated_round_trip_miles=route["round_trip_miles"] if route else None,
                              require_contacts=not retail_pickup, require_full_payment=retail_checkout, paper_entry=paper_entry,
                              email_receipt=gateway_environment == "production" and not (
                                  gateway_preflight or clover_preview or is_marked_test),
                              clover_key=request_key if clover_sale else None,
                              gateway_context=gateway_context, allow_order_exemption=not storefront_policy and web_reviewer is None)
        if gateway_preflight:
            con.rollback()
            if isinstance(result, Response):
                return result
            return {'ok': True, 'amount_cents': amount_cents, 'context_hash': digest,
                    'checkout_key': request_key, 'charged': False, 'saved': False}
        if not isinstance(result, Response):
            if not clover_sale and approved_gateway_attempt is None and paper_entry is None and not is_marked_test:
                try:
                    for sku in inventory_reservations.consume_pos_sale(con, result["entity_id"]):
                        product = con.execute(f"SELECT {CATALOG_FIELDS} FROM catalog WHERE sku=?", (sku,)).fetchone()
                        if product:
                            storefront.catalog_changed(con, product, dict(product))
                except ValueError as exc:
                    return JSONResponse({"error": str(exc)}, 409)
            if (clover_sale or approved_gateway_attempt is not None) and gateway_environment == 'production' and request_key and not is_marked_test:
                hold_key = "card:" + request_key
                hold = con.execute("SELECT state FROM inventory_reservations WHERE request_key=?", (hold_key,)).fetchone()
                if hold:
                    try:
                        skus = [row[0] for row in con.execute("SELECT sku FROM inventory_reservation_lines WHERE request_key=?", (hold_key,))]
                        inventory_reservations.settle(con, hold_key, "consume")
                        for sku in skus:
                            product = con.execute(f"SELECT {CATALOG_FIELDS} FROM catalog WHERE sku=?", (sku,)).fetchone()
                            if product:
                                storefront.catalog_changed(con, product, dict(product))
                    except ValueError as exc:
                        return JSONResponse({"error": str(exc)}, 409)
            if is_marked_test:
                try:
                    cardpointe_test_accounts.record_order(con,test_customer,result['entity_id'])
                except ValueError as exc:
                    return JSONResponse({'error':str(exc)},409)
            if paper_entry is not None:
                try:
                    quick_ticket.finish(sys.modules[__name__], con, body, result, paper_entry)
                except ValueError as exc:
                    return JSONResponse({'error': str(exc)}, 409)
            if retail_taken and body.get("payment_method") == payment_types.SPLIT:
                audit(con, 'orders', result['entity_id'], 'split_pickup', None, 'immediate')
            elif retail_taken:
                previous = con.execute('SELECT detail_status FROM orders WHERE entity_id=?', (result['entity_id'],)).fetchone()[0]
                con.execute("UPDATE orders SET detail_status='Taken/Delivered' WHERE entity_id=?", (result['entity_id'],))
                audit(con, 'orders', result['entity_id'], 'detail_status', previous, 'Taken/Delivered')
                save_version(con, result['entity_id'], staff.actor(), 'retail-checkout')
            if draft:
                try:
                    wire_out.save_checkout(sys.modules[__name__], con, result["entity_id"], result["increment_id"], draft,
                                           auto_send=not storefront_policy)
                    if body.get('charge_to_house_account'):
                        wire_out.authorize_house_send(sys.modules[__name__],con,result['entity_id'],body.get('wire_house_confirmation'))
                except ValueError as exc:
                    return JSONResponse({"error": str(exc)}, 400)
                result["wire_out_queued"] = not storefront_policy and wire_out.send_authorized(con, result["entity_id"])
            if body.get('delivery_fee_override'):
                audit(con, 'orders', result['entity_id'], 'delivery_fee_override',
                      route['charge'] if route else settings.get('delivery_default'),
                      str(order_pricing.amount(body.get('delivery_charge'), 'Delivery charge')))
            if route and route["requires_override"]:
                audit(con, "orders", result["entity_id"], "delivery_area_override", None, route["override_reason"])
            if (not DEMO_MODE and not is_marked_test and gateway_environment == "production"
                    and not draft and (web_reviewer is not None or body.get("pos_review_consent"))):
                storefront.storefront_marketing.on_sale(con, result["entity_id"], request_key, body, web_reviewer is not None)
            if request_key:
                if web_reviewer is not None:
                    con.execute("INSERT INTO web_order_decisions VALUES(?,?,?,?,?,?,?,?)",
                                ("card",request_key,"accepted",web_reviewer,"",now_iso(),result["entity_id"],branch_id()))
                    audit(con,"storefront_payment_sessions",request_key,"accepted",None,result["entity_id"],actor=web_reviewer)
                con.execute("INSERT INTO checkout_requests VALUES(?,?,?,?,?,?)",
                            (request_key,user.id,branch_id(),user.register,payload_hash,json.dumps(result)))
                if body.get("order_draft_revision") is not None:
                    con.execute("UPDATE order_intake_drafts SET deleted=1,payload='{}' WHERE draft_id=?",(request_key,))
            con.commit()
        return result


def insert_order(con, body, *, employee=None, estimated_round_trip_miles=None, require_payment_type=True, require_contacts=True,
                 require_full_payment=False, paper_entry=None, gateway_context=None, allow_order_exemption=False,
                 email_receipt=False, clover_key=None):
    st = read_settings(con, location=branch_id())
    pickup = order_intake.is_pickup(body)
    omit_recipient = not pickup and not order_intake.needs_recipient(body)
    try:
        # Only the private Quick Ticket adapter can supply transcribed amounts.
        if paper_entry is not None:
            priced = paper_entry["price"]
        else:
            priced = checkout_price(body, st, con, require_payment_type=require_payment_type,
                                    allow_order_exemption=allow_order_exemption)
        order_intake.validate_fulfillment_date(body.get("delivery_date"))
        user = staff.CURRENT.get()
        if pickup:
            order_intake.validate_pickup(body.get("delivery_date"), body.get("pickup_time"))
        limit = st.get("manager_discount_limit")
        if limit and not user.admin and priced.discount > order_pricing.amount(limit, "Manager discount limit"):
            return JSONResponse({"error": "This discount exceeds the manager limit. Ask an administrator."}, 403)
        acknowledgment = order_ticket.acknowledgment_text(body.get(order_ticket.ACK_FIELD))
        if not priced.lines:
            return JSONResponse({"error": "Add at least one item."}, 400)
        recipes = {line.line_no: proposal_contracts.text(body["items"][line.line_no - 1].get("recipe"), "Item recipe", 12000)
                   for line in priced.lines}
        expected = {"expected_total": priced.total,
                    "expected_payment_total": (priced.payment_total or order_pricing.ZERO) if paper_entry is None or paper_entry['paid'] else order_pricing.ZERO}
        for key, value in expected.items():
            if key in body and order_pricing.amount(body[key], "Quoted total") != value:
                return JSONResponse({"error": "Totals changed. Review the updated quote before saving."}, 409)
        if body.get("payment_method") == payment_types.SPLIT:
            if (not user or not user.register or not body.get("request_key") or not allow_order_exemption
                    or priced.total <= 0 or body.get("wire_out") or financials.is_wire_out(body)
                    or body.get("fsn_number") or financials.is_house(body)):
                raise ValueError("Start split payments on a positive local ticket with an active register.")
        elif (require_full_payment or paper_entry is not None and paper_entry['paid']) and not body.get('charge_to_house_account'):
            if priced.payment_total != priced.total:
                return JSONResponse({'error':'Record the full payment before completing this retail sale.'},400)
            if require_full_payment and body.get('payment',{}).get('method') == 'cash' and order_pricing.amount(body.get('retail_cash_given'),'Cash received') < priced.total:
                return JSONResponse({'error':'Cash received is less than the total due.'},400)
    except (ValueError, DecimalException) as exc:
        return JSONResponse({"error": str(exc)}, 400)
    charge = body.get("charge_to_house_account", False)
    payment = body.get("payment") or {}
    payment_method = payment_types.checkout_method(con, body, required=require_payment_type)
    # Legacy clients can classify an unpaid cash/check ticket without submitting
    # payment fields. Take Order submits those fields even when left empty.
    label_only = (payment_method in ("cash", "check")
                  and not {"payment", "amount_paid", "cash_received", "order_draft_revision"}.intersection(body))
    if (require_payment_type and paper_entry is None and not require_full_payment
            and not label_only and payment_method not in (payment_types.HOUSE, payment_types.COD, payment_types.WRITE_OFF, payment_types.SPLIT)
            and (priced.payment_total is None or priced.payment_total <= order_pricing.ZERO)):
        return JSONResponse({"error": "Enter a payment amount greater than zero or choose Use full balance."}, 400)
    payment_label = payment_types.label(con, payment_method)
    write_off = payment_method == payment_types.WRITE_OFF
    if write_off and (charge or require_full_payment or paper_entry is not None or gateway_context is not None or
            body.get("wire_out") or financials.is_wire_out(body) or body.get("fsn_number") or
            str(body.get("channel_suffix") or "").casefold().startswith("fsn-") or body.get("print_receipt") or
            not str(body.get("order_type") or "").lower().endswith(("delivery", "pickup", "pick up", "taken")) or
            priced.tips or priced.wire_fee or priced.total <= order_pricing.ZERO):
        return JSONResponse({"error": "Write-off orders must be local arrangements with a positive value, no tip, wire fee, payment or payment receipt."}, 400)
    if payment_method == payment_types.COD and (charge or require_full_payment or paper_entry is not None or
            not str(body.get("order_type") or "").lower().endswith(("delivery","pickup","pick up")) or body.get("wire_out") or
            str(body.get("channel_suffix") or "").lower().startswith("fsn-")):
        return JSONResponse({"error":"COD is available only for local delivery and pickup orders."},400)
    check_number = payment_types.check_number(body.get("check_number"), payment_method)
    collect = paper_entry is None or paper_entry['paid']
    recorded_payment = float(priced.payment_total) if collect and priced.payment_total is not None else None
    total_paid = 0 if payment_method == payment_types.SPLIT else recorded_payment
    try:
        cash = cash_tender.quote(payment_method, financials.cents(priced.payment_total) if collect else None, body.get('cash_received', body.get('retail_cash_given')) if collect else None)
    except (ValueError, DecimalException) as exc:
        return JSONResponse({'error': str(exc)}, 400)
    if recorded_payment and not staff.CURRENT.get().register:
        return JSONResponse({"error": "Select a register before taking payment."}, 400)
    excess = max(financials.cents((priced.payment_total or order_pricing.ZERO) - priced.total), 0) if collect else 0
    try:
        store_credit.confirmed(body, excess)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "store_credit_cents": excess}, 400)
    if excess:
        recorded_payment = float(priced.total)
        total_paid = recorded_payment
    cid = body.get("customer_id")
    if cid:
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            return JSONResponse({"error": "Choose an existing customer."}, 400)
        if not con.execute("SELECT 1 FROM customers WHERE customer_id=?", (cid,)).fetchone():
            return JSONResponse({"error": "Customer profile not found."}, 404)
        cid = customer_accounts.links(con).get(cid, cid)
    newc = body.get("new_customer") or {}
    if not isinstance(newc, dict):
        return JSONResponse({"error": "Enter a valid customer profile."}, 400)
    try:
        customer_updates.clean({key: newc.get(key) for key in ('phone_home', 'phone_cell', 'attention')})
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, 400)
    if charge and not cid:
        name = newc.get("name") if isinstance(newc, dict) else None
        if not isinstance(name, str) or not name.strip():
            return JSONResponse({"error": "Select a buyer or enter a new buyer’s name to charge a house account."}, 400)
        newc = {**newc, "name": name.strip()}
    contacts = None
    if require_contacts:
        buyer_contact = dict(con.execute("SELECT * FROM customers WHERE customer_id=?", (cid,)).fetchone()) if cid else newc
        try:
            contacts = order_intake.checkout_contacts(body, buyer_contact, body.get("billing_address") or customer_address(buyer_contact))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
    if body.get('customer_update') is not None:
        try:
            customer_updates.apply(sys.modules[__name__], con, cid, body['customer_update'])
        except ValueError as exc:
            return JSONResponse({'error': str(exc)}, 409)
    if not cid and newc.get("name"):
        cid = create_customer_record(con, newc)
    if excess and not cid:
        return JSONResponse({"error": "Select a registered customer or create a customer account for store credit."}, 400)
    if excess and cardpointe_test_accounts.is_test_account(con,cid):
        return JSONResponse({'error':'Overpayments and store credit are unavailable for sandbox test accounts.'},409)
    buyer = dict(con.execute("SELECT * FROM customers WHERE customer_id=?", (cid,)).fetchone()) if cid else newc
    email = customer_email.without_placeholder(body.get("customer_email")) or buyer.get("email")
    email = (customer_email.without_placeholder(email) or "").strip() or None
    guest_key = None if cid else norm_email(email)

    seq = order_numbers.advance_sequences(con)
    eid, num = seq["entity_id"], seq["increment_id"]
    suffix = (body.get("channel_suffix") or "").strip() or None
    inc = f"{num}" + (f"-{suffix}" if suffix else "")
    entered_at = now_iso()[:19].replace("T", " ")
    now = paper_entry['order_at'] if paper_entry is not None else entered_at
    business_date = paper_entry['order_day'] if paper_entry is not None else financials.date_text(now, utc=True)
    due_date = financials.net_30_due_date(business_date) if charge else None
    order_type = body.get("order_type") or "Phone / Delivery"
    cust_name = body.get("customer_name") or buyer.get("name")
    billing_address = body.get("billing_address") or customer_address(buyer)
    sender_text = body.get("sender_text")
    sender_email = customer_email.without_placeholder(body.get("sender_email"))
    if not sender_text and not body.get("sender_lines"):
        sender_name = body.get("sender_name") or cust_name
        same_buyer = not body.get("sender_name") or str(sender_name).strip().casefold() == str(cust_name).strip().casefold()
        sender_address = body.get("sender_address") or (billing_address if same_buyer else None)
        sender_phone = body.get("sender_phone") or (buyer.get("phone") if same_buyer else None)
        sender_email = sender_email or (email if same_buyer else None)
        sender_company = body.get("sender_company") or (buyer.get("company") if same_buyer else None)
        sender_text = "\n".join(str(value).strip() for value in
                                (sender_name, sender_company, sender_address, sender_phone) if value) or None

    if contacts:
        company = body.get("sender_company")
        if not company and not body.get("sender_text") and not body.get("sender_lines"):
            if contacts["sender"]["name"].casefold() == str(cust_name or "").strip().casefold():
                company = buyer.get("company")
        sender_text = order_intake.contact_text(contacts["sender"], company)
        body = {**body, "sender_lines": None, "recipient_lines": None,
                "recipient_name": contacts["recipient"]["name"],
                "shipping_address": contacts["recipient"]["address"],
                "recipient_text": order_intake.contact_text(contacts["recipient"])}

    if pickup:
        # Register pickup may have optional contacts (including phone only).
        # Normalize the recipient even when full contact validation is skipped.
        try:
            recipient = order_intake.contact_parts(body, "recipient")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        body = {**body, "recipient_name": recipient["name"] or None,
                "shipping_address": recipient["address"] or None,
                "recipient_text": order_intake.contact_text(recipient) or None,
                "recipient_lines": None}
    try:
        extra_phones = customer_updates.clean({key: body.get('sender_' + key) for key in ('phone_home', 'phone_cell')})
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, 400)
    sender_text = "\n".join([sender_text or '', *[label + ': ' + extra_phones[key]
        for key, label in (('phone_home', 'Home'), ('phone_cell', 'Cell')) if extra_phones[key]]]).strip() or None
    grand = float(priced.total)
    status0 = (st.get("statuses") or STATUSES_DEFAULT).split("|")[0].strip()

    data = {
        "entity_id": eid, "increment_id": inc, "channel_suffix": suffix,
        "status": "processing", "detail_status": status0,
        "created_at": now, "updated_at": entered_at,
        "order_date_disp": business_date, "house_account_due_date": due_date,
        "delivery_date": body.get("delivery_date"),
        "delivery_date_disp": body.get("delivery_date"), "pickup_time": body.get("pickup_time") if pickup else None,
        "estimated_round_trip_miles": estimated_round_trip_miles,
        "order_type": order_type,
        "customer_id": cid, "customer_name": cust_name, "customer_email": email,
        "guest_email_key": guest_key,
        "billing_name": cust_name, "shipping_name": None if omit_recipient else body.get("recipient_name"),
        "billing_addr_raw": billing_address,
        "shipping_addr_raw": None if omit_recipient else body.get("shipping_address"),
        "shipping_information": None if omit_recipient else body.get("shipping_information"),
        "payment_method": payment_method,
        "payment_method_print": payment_label,
        "fsn_number": body.get("fsn_number"),
        "employee": employee or user.name, "designer": body.get("designer"),
        "occasion": body.get("occasion"),
        "ticket_printed": "No", "printed_on": "No",
        "has_ticket": 0, "has_invoice": 0, "has_workorder": 0,
        "delivery_instructions": body.get("delivery_instructions"),
        "card_message": body.get("card_message"),
        "sender_lines": jdump(body.get("sender_lines")),
        "sender_email": sender_email, "sender_text": sender_text,
        "sender_phone_home": extra_phones["phone_home"], "sender_phone_cell": extra_phones["phone_cell"],
        "recipient_lines": None if omit_recipient else jdump(body.get("recipient_lines")),
        "recipient_email": None if omit_recipient else customer_email.without_placeholder(body.get("recipient_email")),
        "recipient_text": None if omit_recipient else body.get("recipient_text"),
        "wire_out_fee": float(priced.wire_fee) or None, "tips": float(priced.tips) or None,
        "subtotal": float(priced.subtotal), "delivery_charge": float(priced.delivery),
        "pos_discount": -float(priced.discount) if priced.discount else None,
        "cc_fee": float(priced.credit_fee) or None, "tax": float(priced.tax), "report_tax_rate": None if paper_entry is not None else str(priced.tax_rate),
        "tax_exempt_id": priced.tax_exempt_id,
        "grand_total": grand, "base_grand_total": grand,
        "total_paid": total_paid,
        "source": "clone", "selling_location_id": branch_id(), "fulfillment_location_id": branch_id(),
        "register_id": staff.CURRENT.get().register,
    }
    con.execute(INSERT_ORDER_SQL, [data.get(c) for c in ORDER_COLS])
    for line in priced.lines:
        item = body["items"][line.line_no - 1]
        unpriced = paper_entry is not None and line.line_no in paper_entry["unpriced"]
        con.execute(
            "INSERT INTO order_items(entity_id,line_no,name,variant,category,sku,product_id,"
            "qty,price,subtotal,tax,discount,row_total,catalog_price,source,recipe)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (eid, line.line_no, item["name"], item.get("variant"), item.get("category"),
             item.get("sku"), str(item["product_id"]) if item.get("product_id") else None,
             float(line.quantity), None if unpriced else float(line.price), None if unpriced else float(line.subtotal),
             None if paper_entry is not None else float(line.tax), float(line.discount),
             None if unpriced else float(line.total), money(item.get("catalog_price")), "clone", recipes[line.line_no]))
    if recorded_payment is not None:
        payment_row = con.execute("INSERT INTO payments(entity_id,method,amount,raw,note,source,collection_location_id,register_id,check_number,paid_at) VALUES (?,?,?,?,?,'clone',?,?,?,?)",
                    (eid, payment_method, recorded_payment,
                     payment.get("raw"), payment.get("note"), branch_id(), staff.CURRENT.get().register, check_number,
                     paper_entry['payment_at'] if paper_entry is not None else None))
    if recorded_payment is not None:
        cash_tender.save(con, 'payments', payment_row.lastrowid, cash)
    if gateway_context is not None:
        if recorded_payment is None:
            return JSONResponse({'error': 'Approved gateway payment requires a native payment record.'}, 409)
        try:
            gateway_checkout.bind_payment(con, gateway_context['id'], payment_id=payment_row.lastrowid,
                entity_id=eid, context_hash=gateway_context['context_hash'], checkout_key=gateway_context['checkout_key'],
                actor=str(user.id), location_id=branch_id(), register_id=user.register,
                amount_cents=financials.cents(priced.payment_total), environment=gateway_context['environment'])
        except (ValueError, LookupError, sqlite3.IntegrityError):
            return JSONResponse({'error': 'Approved payment could not be linked; recover the existing attempt before retrying.'}, 409)
    if clover_key is not None:
        try:
            clover_cloud.link(con, clover_key, eid)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 409)
    if excess:
        store_credit.post(sys.modules[__name__], con, cid, excess, source_key=f"order:{eid}",
            reference=inc, entity_id=eid, method=payment_method, check_number=check_number)
    if email_receipt and recorded_payment is not None:
        payment_receipts.queue(sys.modules[__name__], con, event=f"order:{eid}:{payment_row.lastrowid}",
            location=branch_id(), method=payment_method, cents=financials.cents(priced.payment_total),
            reference=f"Order #{inc}", customer_id=cid, email=email, credit=excess,
            paid_on=paper_entry["payment_day"] if paper_entry else None)
    if body.get("print_receipt"):
        receipt_printing.create_intent(con, eid)
    if acknowledgment:
        order_ticket.save_acknowledgment(con, eid, acknowledgment)
        audit(con, "orders", eid, order_ticket.ACK_FIELD, None, acknowledgment)
    con.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES (?,?,?,?,?,?)",
                (eid, entered_at, "Note", f"Order created in clone by {staff.actor()}", staff.actor(), "clone"))
    audit(con, "orders", eid, "increment_id", None, inc)
    audit(con, "orders", eid, "detail_status", None, status0)
    audit(con, "orders", eid, "grand_total", None, grand)
    if body.get("waive_credit_card_fee") and recorded_payment and order_pricing.configured_credit_fee_rate(st):
        audit(con, "orders", eid, "credit_card_fee_waived", None, "1")
    if write_off:
        category, reason = payment_types.write_off_details(body)
        con.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES (?,?,?,?,?,?)",
                    (eid, entered_at, "Shop write-off", category + ": " + reason, staff.actor(), "clone"))
        audit(con, "orders", eid, "shop_write_off", None, json.dumps({
            "category": category, "reason": reason, "order_value_cents": financials.cents(priced.total),
            "pre_tax_value_cents": financials.cents(priced.total - priced.tax),
            "tax_estimate_cents": financials.cents(priced.tax), "location_id": user.location, "staff_id": user.id}))
    if employee and body.get("employee_id") not in (None, ""):
        audit(con, "orders", eid, "employee", None, employee)
    if due_date:
        audit(con, "orders", eid, "house_account_due_date", None, due_date)
    if cid:
        audit(con, "customers", cid, "order", None, inc)
    phone_notifications.new_order(con, eid, branch_id())
    save_version(con, eid, staff.actor(), "create")
    con.execute("UPDATE seq SET next=next+1 WHERE name='entity_id'")
    con.execute("UPDATE seq SET next=next+1 WHERE name='increment_id'")
    return {"ok": True, "entity_id": eid, "increment_id": inc, "grand_total": grand, **cash}


def refund_authorizer(con, operator, approved):
    """Recheck the actual approver at the collecting store without inheriting cashier privileges."""
    identity = approved["id"] if approved is not None else operator.id
    current = con.execute("""SELECT id,username,name,password_hash,company_role,must_change_password
                             FROM staff_accounts WHERE id=? AND active=1""", (identity,)).fetchone()
    if (not current or current["must_change_password"] or
            approved is not None and current["password_hash"] != approved["password_hash"]):
        return None
    granted = con.execute("""SELECT 1 FROM staff_locations WHERE staff_id=? AND location_id=?
                             AND grant_name='approve_refunds'""", (identity, operator.location)).fetchone()
    authorizer = replace(operator, id=identity, username=current["username"], name=current["name"],
                         company_role=current["company_role"], grants={operator.location: {"approve_refunds"} if granted else set()})
    return authorizer if order_refunds.can_approve(authorizer) else None


def collection_limit_exceeded(con, user, collection_id, amount):
    if user.admin:
        return False
    limit = read_settings(con, location=user.location).get("manager_refund_limit")
    if not limit:
        return False
    refunded = con.execute("SELECT coalesce(sum(cents),0) FROM invoice_adjustments WHERE collection_id=?",
                           (collection_id,)).fetchone()[0]
    return refunded + amount > financials.cents(order_pricing.amount(limit, "Collection refund limit"))


@app.post("/api/order/{eid}/refund")
async def record_checkout_refund(eid: int, request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request)
    operator = staff.CURRENT.get()
    if operator.location is None or operator.register is None:
        return JSONResponse({"error": "Select the collecting location and an active register."}, 403)
    credentials = body.pop("admin", None)
    approved = None
    if not order_refunds.can_approve(operator) or credentials is not None:
        if not isinstance(credentials, dict):
            return JSONResponse({"error": "An authorized refund approver must sign in."}, 403)
        if not await run_in_threadpool(reserve_auth_attempt, request.client.host if request.client else None):
            return JSONResponse({"error": "Too many sign-in attempts. Try again later."}, 429)
        approved = await run_in_threadpool(verify_staff_credentials, credentials.get("username"),
                                            credentials.get("password"))
        credentials.clear()
        with closing(get_db()) as con:
            valid = approved is not None and refund_authorizer(con, operator, approved) is not None
        if not valid:
            await asyncio.sleep(1.5)
            return JSONResponse({"error": "Enter credentials for a refund approver at this store."}, 401)
    if body.get("gateway_refund") is True:
        if request.url.scheme!="https" or request.headers.get("origin")!=str(request.base_url).rstrip("/"):
            return JSONResponse({"error":"Same-origin HTTPS request required."},403)
        return await run_in_threadpool(save_gateway_order_refund,eid,operator,request.cookies.get(COOKIE),body,approved)
    return await run_in_threadpool(save_order_refund, eid, operator, request.cookies.get(COOKIE), body, approved)


def save_gateway_order_refund(eid,operator,token,body,approved):
    if DEMO_MODE:
        return JSONResponse({"error":"Gateway refunds are disabled."},403)
    kind=body.get("kind","checkout")
    if kind not in ("checkout","collection"):
        return JSONResponse({"error":"Choose a supported refund type."},400)
    key,payment_id,amount,reason=(body.get(k) for k in ("request_key","payment_id","cents","reason"))
    try:
        order_refunds.validate_request(key,payment_id,amount,reason)
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            with closing(get_rw()) as con:
                session=staff.session(con,token)
                if (not session or session.must_change_password or not session.allows("orders")
                        or (session.id,session.location,session.register)!=(operator.id,operator.location,operator.register)):
                    return JSONResponse({"error":"Your POS session changed. Open the order again."},409)
                authorizer = refund_authorizer(con, session, approved)
                if authorizer is None:
                    return JSONResponse({"error": "Refund approval expired. Sign in again."}, 403)
                order=con.execute("SELECT * FROM orders WHERE entity_id=?",(eid,)).fetchone()
                if not order or (order["selling_location_id"] or 1)!=operator.location:
                    return JSONResponse({"error":"Open the order at its selling location."},403)
                prior=(gateway_collection_refunds.get(con,key) if kind=="collection" else gateway_refunds.get(con,key))
                if not prior and (order["is_draft"] or order_removal.pending(con,eid) or order_refunds.removed(con,eid)
                        or financials.is_cancelled(order["status"],order["detail_status"])):
                    return JSONResponse({"error":"Refunds require an active posted order."},409)
                if kind=="collection":
                    linked=con.execute('''SELECT g.environment FROM invoice_collections c
                        JOIN gateway_payment_attempts g ON g.ledger_key='account:' || c.account_request_key
                        WHERE c.id=? AND g.provider='cardpointe' AND g.status='posted' ''',(payment_id,)).fetchone()
                    if not linked:
                        return JSONResponse({'error':'This collection is not linked to a verified gateway payment.'},409)
                    environment=linked[0]
                    if environment=='uat' and cardpointe_sandbox_account_enabled():
                        credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,'uat')
                        if not credentials or not credentials['site'].lower().endswith('-uat'):
                            raise ValueError('Sandbox credentials unavailable.')
                        gateway=cardpointe.CardPointe(**credentials)
                    elif environment=='production' and cardpointe_production_enabled():
                        gateway=production_gateway()
                    else:
                        return JSONResponse({'error':'Collection refund environment unavailable.'},403)
                    if not prior and collection_limit_exceeded(con,authorizer,payment_id,amount):
                        return JSONResponse({"error":"This refund exceeds the store limit. Ask an administrator."},403)
                    if not prior:
                        invoice=receivables.Receivables(con,financials.OrderLedger(con,entity_id=eid)).invoice(eid)
                        if not invoice or invoice["open_balance"] is None:
                            return JSONResponse({"error":"Verify the invoice balance in Accounting first."},409)
                    intent=gateway_collection_refunds.send(con,gateway,authorizer,key=key,eid=eid,
                        collection_id=payment_id,principal=amount,expected=body.get("expected_refund_cents"),reason=reason,environment=environment)
                    if intent["status"] in ("sending","uncertain","review"):
                        intent=gateway_collection_refunds.reconcile(con,gateway,key,authorizer,environment=environment)
                    if intent["status"]=="verified":
                        intent=gateway_collection_refunds.post(sys.modules[__name__],con,key,authorizer,environment=environment)
                    if intent["status"]!="posted":
                        return JSONResponse({"error":"Processor reversal not verified. Retry the original reference for inquiry only.",
                            "refund_status":intent["status"],"request_key":key},409,headers={"Cache-Control":"no-store"})
                    return {"ok":True,"id":intent["adjustment_id"],"replayed":bool(prior)}
                linked=con.execute("""SELECT id,environment FROM gateway_payment_attempts
                    WHERE provider='cardpointe' AND ledger_key=? AND status='posted'""",(f"payments:{payment_id}",)).fetchone()
                if not linked:
                    return JSONResponse({"error":"This payment is not linked to a verified gateway transaction."},409)
                environment=linked[1]
                scoped=con.execute('''SELECT 1 FROM cardpointe_pos_checkouts p
                    JOIN gateway_payment_attempts g ON g.checkout_key=p.checkout_key WHERE g.id=?''',(linked[0],)).fetchone()
                if scoped and not cardpointe_pos_attempt_allowed(con,linked[0],environment=environment):
                    return JSONResponse({'error':'The original POS payment identity is unavailable.'},403)
                if environment=='uat':
                    if not cardpointe_sandbox_ledger_enabled():
                        return JSONResponse({"error":"Sandbox refunds are disabled."},403)
                    credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,'uat')
                    if not credentials or not credentials['site'].lower().endswith('-uat'):
                        raise ValueError('Sandbox credentials unavailable.')
                    gateway=cardpointe.CardPointe(**credentials)
                elif environment=='production' and (cardpointe_production_enabled()
                        or cardpointe_storefront_attempt_allowed(con,linked[0])
                        or cardpointe_pos_attempt_allowed(con,linked[0])):
                    gateway=production_gateway()
                else:
                    return JSONResponse({"error":"Payment environment is unavailable."},403)
                intent=gateway_refunds.send(con,gateway,linked[0],authorizer,key=key,eid=eid,
                    payment_id=payment_id,amount=amount,reason=reason,environment=environment)
                if intent["status"]=="sending":
                    intent=gateway_refunds.recover_interrupted_sender(con,key)
                if intent["status"] in ("uncertain","review"):
                    intent=gateway_refunds.reconcile(con,gateway,key,authorizer,environment=environment)
                if intent["status"]=="verified":
                    intent=gateway_refunds.post(sys.modules[__name__],con,key,authorizer,environment=environment)
                if intent["status"]!="posted":
                    return JSONResponse({"error":"Processor reversal not verified. Retry the same refund reference for inquiry only.",
                        "refund_status":intent["status"],"request_key":key},409,headers={"Cache-Control":"no-store"})
                return {"ok":True,"id":intent["refund_id"],"replayed":bool(prior)}
    except gateway_refunds.SettlementRequired:
        return JSONResponse({"error":"This payment has not settled. Wait for settlement before refunding part of it. No refund was sent for this request.",
            "request_key":key,"refund_status":"not_sent"},409,headers={"Cache-Control":"no-store"})
    except (ValueError,LookupError,OSError,sqlite3.Error,cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Refund outcome could not be confirmed. Keep the original reference and do not issue another refund.",
            "request_key":key},409,headers={"Cache-Control":"no-store"})


def save_order_refund(eid, operator, token, body, approved):
    kind = body.get("kind", "checkout")
    if kind not in ("checkout", "collection"):
        return JSONResponse({"error": "Choose a supported refund type."}, 400)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        session = staff.session(con, token)
        if (not session or session.must_change_password or not session.allows("orders")
                or (session.id, session.location, session.register) != (operator.id, operator.location, operator.register)):
            return JSONResponse({"error": "Your POS session changed. Open the order again."}, 409)
        order = con.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
        if order is None:
            return JSONResponse({"error": "Order not found."}, 404)
        if (order["selling_location_id"] or 1) != operator.location:
            return JSONResponse({"error": "Switch to the order’s selling location."}, 403)
        authorizer = refund_authorizer(con, session, approved)
        if authorizer is None:
            return JSONResponse({"error": "Refund approval expired. Sign in again."}, 403)
        actor = f"staff:{authorizer.id}:{authorizer.username}"
        key, amount = body.get("request_key"), body.get("cents")
        table = "invoice_adjustments" if kind == "collection" else "checkout_refunds"
        retry = isinstance(key, str) and con.execute(f"SELECT 1 FROM {table} WHERE request_key=?", (key,)).fetchone()
        if not retry and order_removal.pending(con,eid):
            return JSONResponse({'error':'Resume the pending removal to record this refund.'},409)
        if not retry and (order["is_draft"] or financials.is_cancelled(order["status"], order["detail_status"])
                          or order_refunds.removed(con, eid)):
            return JSONResponse({"error": "Refunds require an active posted order."}, 409)
        try:
            if kind == "collection":
                if not retry and type(amount) is int and type(body.get("payment_id")) is int and collection_limit_exceeded(con,authorizer,body["payment_id"],amount):
                    return JSONResponse({"error":"This refund exceeds the store limit. Ask an administrator."},403)
                if not retry:
                    invoice = receivables.Receivables(con, financials.OrderLedger(con, entity_id=eid)).invoice(eid)
                    if not invoice or invoice["open_balance"] is None:
                        return JSONResponse({"error": "Verify the invoice balance in Accounting first."}, 409)
                refund_id, replayed = order_refunds.record_collection(con, eid, authorizer, body, now_iso())
                order_refunds.restore_collection_credit(sys.modules[__name__],con,eid,refund_id,amount)
            else:
                refund_id, replayed = order_refunds.record(
                    con, eid, authorizer, key, body.get("payment_id"), amount, body.get("reason"), now_iso())
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 409)
        if not replayed:
            if kind == "checkout":
                con.execute("UPDATE orders SET total_refunded=(coalesce(round(total_refunded*100),0)+?)/100.0 WHERE entity_id=?",
                            (amount, eid))
            audit(con, "orders", eid, f"{kind}_refund", None, json.dumps({
                "id": refund_id, "cents": amount, "reason": body["reason"].strip(), "requested_by": operator.id,
            }), actor=actor)
            save_version(con, eid, actor, f"{kind}_refund")
        return {"ok": True, "id": refund_id, "replayed": replayed}


def has_recorded_financial_activity(con, eid):
    """Block destructive order changes until posted activity can be reconciled."""
    order = con.execute("SELECT total_paid,total_refunded FROM orders WHERE entity_id=?", (eid,)).fetchone()
    if order and any(value not in (None, 0, "0", "0.00", "") for value in order):
        return True
    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'late_fee_assessments' in tables and con.execute(
            'SELECT 1 FROM late_fee_assessments WHERE parent_entity_id=? OR fee_entity_id=? LIMIT 1', (eid, eid)).fetchone():
        return True
    for table in ("payments", "invoice_collections", "invoice_adjustments", "imported_payment_activity"):
        if table in tables and con.execute(f"SELECT 1 FROM {table} WHERE entity_id=? LIMIT 1", (eid,)).fetchone():
            return True
    return False


@app.delete("/api/order/{eid}")
async def delete_order(eid: int, request: Request):
    denied = await guard(request)
    if denied:
        return denied
    if not staff.CURRENT.get().admin:
        return JSONResponse({"error": "Only administrators can delete orders."}, 403)
    body = await json_object(request, allow_empty=True)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        order = con.execute("SELECT * FROM orders WHERE entity_id=?",
                            (eid,)).fetchone()
        if order is None:
            return JSONResponse({"error": "Order not found."}, 404)
        if branch_id() not in (None, order["selling_location_id"] or 1):
            return JSONResponse({"error": "Switch to the order’s selling location."}, 403)
        if body.get("confirmed") is not True:
            return JSONResponse({"error": "Confirm permanent order deletion."}, 400)
        if order_refunds.removed(con, eid):
            return {"ok": True, "retained_for_accounting": True}
        if not order['is_draft']:
            return JSONResponse({'error':'Open Delete order to preview and confirm the refunds and account reversal.'},409)
        relay = wire_out.row_for(con, eid)
        if relay and relay["state"] != "ready" and relay["remote_status"] != "Cancelled":
            return JSONResponse({"error": "Resolve this Wire-Out with FSN before deleting the POS order."}, 409)
        if not order_refunds.can_cancel(con,order):
            return JSONResponse({"error":"Open Delete order to preview and confirm the refunds and account reversal."},409)
        if has_recorded_financial_activity(con, eid):
            if not order_refunds.can_cancel(con, order):
                return JSONResponse({"error": "Refund all recorded payments before deleting this order. Review imported or unresolved activity in Accounting."}, 409)
            con.execute("INSERT INTO refunded_order_removals VALUES (?,?,?)",
                        (eid, now_iso(), staff.CURRENT.get().id))
            con.execute("UPDATE orders SET detail_status='Cancelled' WHERE entity_id=?", (eid,))
            audit(con, "orders", eid, "delete_after_refund", order["detail_status"], "Cancelled")
            save_version(con, eid, staff.actor(), "delete_after_refund")
            return {"ok": True, "retained_for_accounting": True}

        inventory_reservations.release_for_order(con, eid)
        # Preserve allocated numbers and keep archive imports from restoring deleted orders.
        order_numbers.advance_sequences(con)
        archive_id = order_numbers.archived_print_id(con, eid)
        if archive_id is not None:
            order_numbers.record_archived_deletion(con, archive_id)
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in (
            "order_items", "notes", "order_versions", "order_edit_balances", "customer_order_links", "receivable_reviews",
            "invoice_tax_reviews", "imported_order_ids", "delivery_log_proof", "delivery_assignments",
            "order_acknowledgments", "receipt_dispatches",
        ):
            if table in tables:
                con.execute(f"DELETE FROM {table} WHERE entity_id=?", (eid,))
        con.execute("DELETE FROM addresses WHERE owner_kind='order' AND owner_id=?", (str(eid),))
        con.execute("DELETE FROM search WHERE rowid=?", (eid,))
        con.execute("""DELETE FROM audit_log WHERE
            (row_id=? AND tbl IN ('orders','notes','customer_order_links','receivable_reviews',
                                  'invoice_tax_reviews','delivery_assignments'))
            OR (tbl='order_items' AND row_id GLOB ?)
            OR (tbl='customers' AND row_id=? AND field='order' AND new=?)""",
                    (str(eid), f"{eid}:*", str(order["customer_id"]), order["increment_id"]))
        route = delivery_log.dispatch.membership(con, eid)
        con.execute("DELETE FROM orders WHERE entity_id=?", (eid,))
        if route:
            delivery_log.dispatch.finish_empty(con, sys.modules[__name__], route["id"], staff.actor())
        audit(con, "orders", eid, "delete", order["increment_id"], None)
    return {"ok": True}


def status_change_error(con, row, new, user):
    if row["payment_method"] == payment_types.WRITE_OFF and (
            financials.is_cancelled(row["status"], row["detail_status"]) or new.casefold() in financials.CANCELLED
    ) and not user.allows("write_off"):
        return "A staff member with write-off permission must approve cancellation or reopening.", 403
    if new.casefold() in fsn_orders.DELIVERED:
        route = delivery_log.dispatch.membership(con, row["entity_id"])
        if route and not user.allows("dispatch", route["location"]):
            return "Complete this routed delivery in the driver app or ask dispatch.", 409
    if order_removal.pending(con,row['entity_id']):
        return 'This order has a removal pending. Complete or cancel removal before changing its status.',409
    if new.casefold() in financials.CANCELLED:
        if split_payments.pending(con,row["entity_id"]):
            return "Resolve the outstanding split card payment before canceling.",409
        if not user.allows("approvals"):
            return "A manager must approve cancellation changes.", 403
        if has_recorded_financial_activity(con, row["entity_id"]) and not order_refunds.can_cancel(con, row):
            return "Record any outstanding refunds before canceling. Review imported payments in Accounting.", 409
    if (row["detail_status"] or "").casefold() in financials.CANCELLED and not user.allows("approvals"):
        return "A manager must approve reopening the order.", 403
    return None


def write_order_status(con, row, new):
    eid = row["entity_id"]
    if row["detail_status"] == new:
        return False
    if new.casefold() in fsn_orders.DELIVERED:
        delivery_log.dispatch.completed(con, sys.modules[__name__], eid, staff.actor())
    if row["is_draft"] and new.casefold() in financials.CANCELLED:
        inventory_reservations.release_for_order(con, eid)
    con.execute("UPDATE orders SET detail_status=? WHERE entity_id=?", (new, eid))
    if new.casefold() in fsn_orders.DELIVERED and (row["detail_status"] or "").casefold() not in fsn_orders.DELIVERED:
        fsn_orders.queue_delivery(con, eid, now_iso())
    audit(con, "orders", eid, "detail_status", row["detail_status"], new)
    save_version(con, eid, staff.actor(), "status")
    return True


@app.post("/api/order/{eid}/status")
async def set_status(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request)
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
        if row is None:
            return JSONResponse({"error": "not found"}, 404)
        new = body.get("status")
        if not isinstance(new, str) or not new.strip():
            return JSONResponse({"error": "status required"}, 400)
        new = new.strip()
        if error := status_change_error(con, row, new, staff.CURRENT.get()):
            return JSONResponse({"error": error[0]}, error[1])
        write_order_status(con, row, new)
        con.commit()
        return {"ok": True, "status": new}
    finally:
        con.close()


@app.post("/api/orders/bulk-status")
async def bulk_order_status(request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 2 * 1024 * 1024)
    return await run_in_threadpool(change_order_statuses, body)


def change_order_statuses(body):
    selected, new = body.get("orders"), body.get("status")
    # The quick delivery action must still reject pickups and already completed stops.
    delivery_only = "delivery_day" in body
    day_key = "delivery_day" if delivery_only else "order_day"
    day = body.get(day_key)
    if day_key in body:
        try:
            order_intake.validate_fulfillment_date(day)
        except ValueError:
            return JSONResponse({"error": "Refresh Today to check the fulfillment date."}, 400)
        if delivery_only and new != "Taken/Delivered":
            return JSONResponse({"error": "Choose Taken/Delivered for this delivery selection."}, 400)
    if (set(body) - {day_key} != {"orders", "status"} or not isinstance(new, str)
            or new not in STATUSES_DEFAULT.split("|")):
        return JSONResponse({"error": "Choose a supported order status."}, 400)
    if not isinstance(selected, list) or not 1 <= len(selected) <= BULK_ORDER_LIMIT:
        return JSONResponse({"error": "Select between 1 and 10,000 orders."}, 400)
    ids = set()
    for item in selected:
        if (not isinstance(item, dict) or set(item) != {"entity_id", "status_revision"}
                or type(item["entity_id"]) is not int or item["entity_id"] in ids
                or not isinstance(item["status_revision"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", item["status_revision"])):
            return JSONResponse({"error": "The selection is invalid. Refresh the orders and select them again."}, 400)
        ids.add(item["entity_id"])
    user = staff.CURRENT.get()
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        eligible, recorded = "1", "0"
        if day:
            con.create_function("pos_date", 1, financials.date_text, deterministic=True)
            recorded = DELIVERY_RECORDED_SQL
            eligible = f"({TODAY_ORDER_SQL}) AND {DELIVERY_DAY_SQL}=? AND NOT is_draft"
            if delivery_only:
                eligible += f" AND ({OPEN_DELIVERY_SQL})"
        rows = []
        for item in selected:
            row = con.execute(f"""SELECT *,{eligible} AS eligible,({recorded}) AS delivery_recorded,
                coalesce((SELECT max(v.id) FROM order_versions v
                WHERE v.entity_id=orders.entity_id),0) AS status_version_id FROM orders WHERE entity_id=?
                AND entity_id NOT IN (SELECT entity_id FROM refunded_order_removals)
                AND coalesce(order_type,'') <> 'House Account / Late Fee'
                AND NOT {fsn_orders.rejected_order()}""",
                (day, item["entity_id"]) if day else (item["entity_id"],)).fetchone()
            # Match the single-order selling-location permission for every submitted ID.
            location = (row["selling_location_id"] or 1) if row else None
            if (not row or not user.allows("orders", location)
                    or user.location is not None and user.location != location
                    or user.location is None and not user.admin):
                return JSONResponse({"error": "No orders updated. A selected order is unavailable for this role or location. Refresh the selection."}, 403)
            revision = order_status_revision(row["status"], row["detail_status"], row["status_version_id"], row["delivery_recorded"])
            if (not row["eligible"] or delivery_only and row["delivery_recorded"]
                    or not hmac.compare_digest(item["status_revision"], revision)):
                return JSONResponse({"error": f"No orders updated. Order {row['increment_id'] or row['entity_id']} changed. Refresh the orders and select them again."}, 409)
            if error := status_change_error(con, row, new, user):
                return JSONResponse({"error": f"No orders updated. Order {row['increment_id'] or row['entity_id']}: {error[0]}"}, error[1])
            rows.append(row)
        # Validate the frozen selection before the first write or existing FSN queue update.
        changed = sum(write_order_status(con, row, new) for row in rows)
        return {"ok": True, "status": new, "selected": len(rows), "updated": changed,
                "unchanged": len(rows) - changed}


@app.post("/api/order/{eid}/note")
async def add_note(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    text, kind = body.get("text"), body.get("kind") or "Note"
    if not isinstance(text, str) or not text.strip() or not isinstance(kind, str):
        return JSONResponse({"error": "text required"}, 400)
    text = text.strip()
    con = get_rw()
    try:
        con.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES (?,?,?,?,?,?)",
                    (eid, now_iso()[:19], kind, text, staff.actor(), "clone"))
        audit(con, "notes", eid, "note", None, text)
        save_version(con, eid, staff.actor(), "note")
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/order/{eid}/correct")
async def correct_order(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, 16384)
    field = body.get("field") if isinstance(body, dict) else None
    if not isinstance(field, str) or (field not in CORRECTABLE and field != order_ticket.ACK_FIELD):
        return JSONResponse({"error": f"field not correctable: {field}"}, 400)
    value = body.get("value")
    if field in {"sender_email", "recipient_email"}:
        value = customer_email.without_placeholder(value)
    if field == order_ticket.ACK_FIELD:
        try:
            value = order_ticket.acknowledgment_text(value)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
        if row is None:
            return JSONResponse({"error": "Order not found."}, 404)
        pickup_edit = field in {"pickup_schedule", "pickup_time"} or (
            field == "delivery_date" and order_intake.is_pickup(dict(row)))
        if pickup_edit:
            if not order_intake.is_pickup(dict(row)):
                return JSONResponse({"error": "Pickup scheduling applies to pickup orders only."}, 400)
            if field == "pickup_schedule":
                if not isinstance(value, dict):
                    return JSONResponse({"error": "Enter a pickup date and time."}, 400)
                day, clock = value.get("date"), value.get("time")
            else:
                day = value if field == "delivery_date" else financials.date_text(row["delivery_date"])
                clock = value if field == "pickup_time" else row["pickup_time"]
            try:
                order_intake.validate_pickup(day, clock)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
            old = json.dumps({"date": row["delivery_date"], "time": row["pickup_time"]})
            value = json.dumps({"date": day, "time": clock})
            con.execute("UPDATE orders SET delivery_date=?,delivery_date_disp=?,pickup_time=? WHERE entity_id=?",
                        (day, day, clock, eid))
        elif field == "delivery_date":
            try:
                value = order_intake.validate_fulfillment_date(value)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
            old = row["delivery_date"]
            con.execute("UPDATE orders SET delivery_date=?,delivery_date_disp=? WHERE entity_id=?", (value, value, eid))
        elif field == order_ticket.ACK_FIELD:
            old = order_ticket.saved_acknowledgment(con, eid)
            order_ticket.save_acknowledgment(con, eid, value)
        else:
            old = row[field]
            con.execute(f"UPDATE orders SET {field}=? WHERE entity_id=?", (value, eid))
            if field == "recipient_text" and old != value:
                entered = print_contacts.lines(value)
                if entered:
                    con.execute("UPDATE orders SET shipping_name=? WHERE entity_id=?", (entered[0], eid))
            if old != value and field in {"shipping_addr_raw", "billing_addr_raw"}:
                con.execute("UPDATE orders SET address_validated=0 WHERE entity_id=?", (eid,))
                if field == "shipping_addr_raw":
                    con.execute("UPDATE orders SET estimated_round_trip_miles=NULL WHERE entity_id=?", (eid,))
        if old != value:
            con.execute("UPDATE orders SET ticket_printed='No',printed_on='No' WHERE entity_id=?", (eid,))
        audit(con, "orders", eid, field, old, value)
        save_version(con, eid, staff.actor(), "correct")
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/order/{eid}/void_item")
async def void_item(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        view, _, _ = order_editing.snapshot(sys.modules[__name__], con, eid)
        if view["blocked"] or view["pricing_locked"]:
            return JSONResponse({"error": view["blocked"] or view["pricing_locked"]}, 409)
        return JSONResponse({"error": "Use Edit items and pricing to remove an item and update the order balance together."}, 409)
    finally:
        con.close()


@app.get("/api/settings")
async def api_settings_get(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        rows = {r["key"]: dict(r) for r in con.execute("SELECT key,value,label,kind FROM settings ORDER BY key")}
        user = staff.CURRENT.get()
        if user and (not user.admin or request.query_params.get("view") == "location"):
            visible = {"shop_name", "shop_addr1", "shop_addr2", "delivery_default", "delivery_distance_enabled", "delivery_zip_enabled",
                       "receipt_mode", "tax_rate", "tax_delivery",
                       "wire_service_fee", IMPORTED_WIRE_FEE}
            effective = read_settings(con, location=branch_id(), register=user.register)
            if not DEMO_MODE and storefront.live_enabled(con):
                data = storefront.storefront_marketing.published(con)
                if storefront.storefront_marketing.branch(data, branch_id()):
                    visible.add("review_channels")
                    effective["review_channels"] = ",".join(k for k in ("email", "sms") if data["shop"].get("review_" + k))
            return [{"key": key, "value": effective.get(key, SETTING_DEFAULTS.get(key, ("",))[0])}
                    for key in sorted(visible)] + [
                        {"key": "delivery_routing_configured", "value": "1" if google_keys.source(GOOGLE_KEYS_DIR, "routes") != "missing" else "0"},
                        {"key": "address_suggestions_configured", "value": "1" if google_keys.source(GOOGLE_KEYS_DIR, "places") != "missing" else "0"},
                        {"key": "shop_logo_configured", "value": "1" if shop_branding.logo_exists(con) else "0"}]
        has_logo = shop_branding.logo_exists(con)
    finally:
        con.close()
    if "wire_service_fee" not in rows and IMPORTED_WIRE_FEE in rows:
        rows["wire_service_fee"] = {"value": imported_wire_fee(rows[IMPORTED_WIRE_FEE]["value"])}
    for key, (default, label, kind) in SETTING_DEFAULTS.items():
        value = rows.get(key, {}).get("value", default)
        rows[key] = {"key": key, "value": value, "label": label, "kind": kind}
        if key in order_ticket.SETTINGS:
            rows[key].update(order_ticket.setting_controls(key))
        if key in login_themes.OPTIONS:
            rows[key].update(options=login_themes.OPTIONS[key])
    order_notifications.add_controls(rows)
    mode = request.state.access_mode
    rows[network_access.KEY].update(value=mode, options=network_access.OPTIONS)
    rows["smtp_security"].update(options=smtp_relay.SECURITY, standard_ports=smtp_relay.STANDARD_PORTS,
                                 value=smtp_relay.encryption_mode(rows["smtp_security"]["value"]))
    rows["smtp_host"]["presets"] = smtp_relay.PROVIDERS
    rows["smtp_port"].update(min=1, max=65535)
    for key, maximum in smtp_relay.LIMIT_FIELDS.items():
        rows[key].update(min=0, max=maximum)
    smtp_settings = {key: rows[key]["value"] for key in smtp_relay.SETTINGS}
    capabilities = {
        "shop_logo_configured": has_logo,
        "smtp_password_configured": smtp_relay.password_configured(SMTP_PASSWORD_FILE, smtp_settings),
        "delivery_routing_configured": google_keys.source(GOOGLE_KEYS_DIR, "routes") != "missing",
        "invoice_payment_links_allowed": network_access.invoice_payment_links_allowed(mode, request.url.scheme),
    }
    for key, enabled in capabilities.items():
        rows[key] = {"key": key, "value": "1" if enabled else "0", "kind": "status"}
    rows["build_revision"] = {"key": "build_revision", "value": BUILD_REVISION, "kind": "status"}
    return list(rows.values())


@app.post("/api/settings")
async def api_settings_set(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    if LIVE_DEMO:
        protected = {network_access.KEY, fsn.SETTING, fsn.ENVIRONMENT_SETTING, wire_out.LIVE_SETTING,
                     "auto_email_receipts", *smtp_relay.SETTINGS}
        if body.keys() & protected:
            return JSONResponse({"error": "Network access and external services stay off in this demo."}, 403)
    try:
        if "payment_settings_provider" in body and body["payment_settings_provider"] not in ("cardpointe", "stripe", "external", "clover"):
            raise ValueError("Choose an available payment processor.")
        body.pop("clover_register_mode", None)
        if "payment_settings_provider" in body:
            body["clover_register_mode"] = "required" if body["payment_settings_provider"] == "clover" else "off"
        for key in ("tax_delivery", "credit_card_fee_enabled", "tax_credit_card_fee", "receipt_cut", "smtp_enabled", "delivery_distance_enabled", "delivery_zip_enabled",
                    "auto_email_receipts", fsn.SETTING, *order_notifications.TOGGLES, wire_out.LIVE_SETTING):
            if key in body:
                body[key] = order_pricing.checkbox(body[key])
        if "delivery_zip_prices" in body:
            body["delivery_zip_prices"] = delivery_routing.normalize_zip_prices(body["delivery_zip_prices"])
        if fsn.ENVIRONMENT_SETTING in body:
            body[fsn.ENVIRONMENT_SETTING] = fsn.validate_environment(body[fsn.ENVIRONMENT_SETTING])
        order_notifications.validate_changes(body)
        if "tax_rate" in body:
            body["tax_rate"] = format(order_pricing.rate(body["tax_rate"], "Shop sales tax rate"), "f")
        if "wire_service_fee" in body:
            body["wire_service_fee"] = order_pricing.wire_service_fee_setting(body["wire_service_fee"])
        if "credit_card_fee_rate" in body:
            body["credit_card_fee_rate"] = format(order_pricing.rate(
                body["credit_card_fee_rate"], "Credit-card fee",
                order_pricing.MAX_CREDIT_FEE_RATE, order_pricing.CENT), "f")
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    if network_access.KEY in body and (error := access_mode_error(request, body[network_access.KEY])):
        message, status = error
        return JSONResponse({"error": message}, status)
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        receipt_keys = receipt_printing.SETTINGS.keys() & body.keys()
        for key in receipt_keys:
            body[key] = str(body[key]).strip()
        before = read_settings(con)
        settings = {**before, **body}
        try:
            if body.get("auto_email_receipts") == "1" and not statement_email.available(sys.modules[__name__], settings):
                raise ValueError("Enable and configure the SMTP relay before turning on automatic payment receipts.")
            if receipt_keys:
                receipt_printing.configuration(settings)
            for keys, validate in ((order_ticket.SETTINGS, order_ticket.validate_settings),
                                   (smtp_relay.SETTINGS, smtp_relay.validated_settings),
                                   (delivery_routing.SETTINGS, delivery_routing.preferences),
                                   (delivery_routing.STOREFRONT_WIRE_SETTINGS, delivery_routing.storefront_wire_preferences),
                                   (login_themes.SETTINGS, login_themes.validated_settings)):
                if keys.keys() & body.keys():
                    body.update({key: value for key, value in validate(settings).items() if key in body})
            if delivery_routing.enabled(settings) and body.keys() & (delivery_routing.SETTINGS.keys() | {"shop_addr1", "shop_addr2"}):
                delivery_routing.shop_address(settings)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        if body.keys() & {"smtp_host", "smtp_username"} and (
            smtp_relay.password_identity(before) != smtp_relay.password_identity({**before, **body})
        ):
            try:
                smtp_relay.bind_legacy_password(SMTP_PASSWORD_FILE, before)
            except (OSError, ValueError):
                return JSONResponse({"error": "The POS could not preserve the saved SMTP password."}, 500)
        for k, v in body.items():
            old = con.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone()
            if old is not None and old["value"] != str(v):
                con.execute("UPDATE settings SET value=? WHERE key=?", (str(v), k))
                audit(con, "settings", k, k, old["value"], v)
            elif old is None and k in SETTING_DEFAULTS:
                _, label, kind = SETTING_DEFAULTS[k]
                con.execute("INSERT INTO settings(key,value,label,kind) VALUES (?,?,?,?)", (k, str(v), label, kind))
                audit(con, "settings", k, k, None, v)
        result = {"ok": True}
        if order_notifications.SETTINGS.keys() & body.keys():
            result["notifications"] = order_notifications.preferences(con)
        con.commit()
    finally:
        con.close()
    return result


@app.get(shop_branding.LOGO_URL)
async def get_shop_logo(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_db()) as con:
        row = shop_branding.read_logo(con)
        if row:
            return Response(row["data"], media_type=row["mime"],
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
    return Response(status_code=404)


@app.post(shop_branding.LOGO_URL)
async def upload_shop_logo(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > shop_branding.LOGO_MAX_BYTES:
            return JSONResponse({"error": "The shop logo must be 512 KB or smaller."}, 413)
        data.extend(chunk)
    data = bytes(data)
    try:
        mime = shop_branding.logo_type(data)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        old = "configured" if shop_branding.logo_exists(con) else None
        shop_branding.save_logo(con, mime, data)
        audit(con, "settings", "shop_logo", "logo", old, "uploaded")
    return {"ok": True}


@app.delete(shop_branding.LOGO_URL)
async def remove_shop_logo(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if shop_branding.logo_exists(con):
            con.execute("DELETE FROM shop_print_logo WHERE id=1")
            audit(con, "settings", "shop_logo", "logo", "configured", None)
    return {"ok": True}


# Do not lift this build-level gate until all production interfaces and
# merchant qualification checks are implemented and tested.
CARDPOINTE_PRODUCTION_INTERFACES_READY = False
CARDPOINTE_SANDBOX_LEDGER_READY = True
CARDPOINTE_SANDBOX_ACCOUNT_READY = True


def cardpointe_environment():
    with closing(get_db()) as db:
        return cardpointe_sandbox_cleanup.mode(db)


def cardpointe_sandbox_ledger_enabled():
    try:
        return CARDPOINTE_SANDBOX_LEDGER_READY and not DEMO_MODE and cardpointe_environment()=='uat'
    except (ValueError, OSError, sqlite3.Error):
        return False


def cardpointe_sandbox_account_enabled():
    return CARDPOINTE_SANDBOX_ACCOUNT_READY and cardpointe_sandbox_ledger_enabled()


def cardpointe_activation_status():
    return cardpointe_activation.status(CARDPOINTE_CONFIG,os.environ,demo=DEMO_MODE,
        ready=CARDPOINTE_PRODUCTION_INTERFACES_READY)


def cardpointe_production_enabled():
    try:
        return cardpointe_environment()=='production' and cardpointe_activation_status()["enabled"]
    except (ValueError,OSError,sqlite3.Error):
        return False


def cardpointe_pos_checkout_status(environment=None):
    return cardpointe_activation.pos_status(CARDPOINTE_CONFIG, os.environ,
        environment or cardpointe_environment(), demo=DEMO_MODE)


def cardpointe_pos_sandbox_enabled():
    try:
        return cardpointe_sandbox_ledger_enabled() and cardpointe_pos_checkout_status('uat')['enabled']
    except (ValueError, OSError, sqlite3.Error):
        return False


def cardpointe_pos_production_enabled():
    """Optional hosted staff checkout only; terminals and collections retain their gates."""
    try:
        return (not DEMO_MODE and cardpointe_environment() == 'production'
                and cardpointe_pos_checkout_status('production')['enabled'])
    except (ValueError, OSError, sqlite3.Error):
        return False


def cardpointe_pos_attempt_allowed(db, attempt_id, *, checkout_key=None, environment='production',
                                  actor=None, location=None, register=None, kind=None, allow_pending=False):
    """Service an already submitted staff sale against its original signed identity."""
    try:
        if DEMO_MODE or environment not in ('uat', 'production'):
            return False
        attempt = gateway_attempts.get(db, attempt_id)
        if (attempt['environment'] != environment
                or attempt['status'] not in (('pending',) if allow_pending else ()) + ('sending', 'uncertain', 'review', 'approved', 'posted')
                or checkout_key is not None and attempt['checkout_key'] != checkout_key):
            return False
        saved = cardpointe_pos_checkout.get(db, SECRET, attempt['checkout_key'])
        if not cardpointe_pos_checkout.matches(saved, attempt):
            return False
        if any(expected is not None and saved[key] != expected for key, expected in
               (('actor', actor), ('location_id', location), ('register_id', register), ('kind', kind))):
            return False
        if db.execute('SELECT 1 FROM storefront_payment_sessions WHERE request_key=?',
                      (attempt['checkout_key'],)).fetchone():
            return False
        credentials = cardpointe_settings.read(CARDPOINTE_CONFIG, environment)
        identity_policy = {key: os.environ[key] for key in
            ('POS_CARDPOINTE_QUALIFIED_MERCHANT', 'POS_CARDPOINTE_QUALIFIED_SITE') if key in os.environ}
        return bool(credentials and credentials['merchant_id'] == saved['merchant']
                    and credentials['site'].casefold() == saved['site'].casefold()
                    and not cardpointe_activation.pos_restriction(credentials, identity_policy, environment)
                    and cardpointe_activation.pos_approval_matches(CARDPOINTE_CONFIG, credentials, environment))
    except (ValueError, LookupError, KeyError, TypeError, OSError, sqlite3.Error):
        return False


def cardpointe_pos_record(db, preflight, gateway, *, actor, kind, created_at, environment='production'):
    user = staff.CURRENT.get()
    if not user or str(user.id) != actor or not user.allows('sell'):
        raise ValueError('An authorized selling register must reserve this payment.')
    unresolved=cardpointe_pos_unresolved(db,actor)
    if unresolved:
        raise gateway_attempts.StaffPaymentUnresolved(unresolved[0]['reference'])
    credentials = cardpointe_settings.read(CARDPOINTE_CONFIG, environment)
    if not credentials or credentials['merchant_id'] != gateway.merchant_id:
        raise ValueError('POS gateway identity changed before reservation.')
    cardpointe_pos_checkout.put(db, SECRET, preflight=preflight, environment=environment,
        merchant=gateway.merchant_id, site=credentials['site'], actor=actor,
        location=user.location, register=user.register, kind=kind, created_at=created_at)


def cardpointe_pos_unresolved(db, actor):
    """An external terminal must not bypass this operator's unresolved card payment."""
    return [dict(row) for row in db.execute("""SELECT g.checkout_key AS reference,g.status,g.environment
        FROM gateway_payment_attempts g WHERE g.provider='cardpointe' AND g.actor=?
        AND g.status IN ('pending','sending','uncertain','review','approved')
        AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x WHERE x.attempt_id=g.id)
        AND NOT EXISTS (SELECT 1 FROM storefront_payment_sessions s WHERE s.request_key=g.checkout_key)
        AND NOT EXISTS (SELECT 1 FROM gateway_reversals v WHERE v.attempt_id=g.id
            AND v.status='verified' AND v.amount_cents=g.amount_cents)
        ORDER BY g.created_at,g.id LIMIT 21""", (actor,))]


def cardpointe_storefront_activation_status():
    return cardpointe_activation.storefront_status(CARDPOINTE_CONFIG,os.environ,demo=DEMO_MODE)


def cardpointe_storefront_enabled():
    """Owner-approved website charges; never enables staff or terminal entry."""
    try:
        return (not DEMO_MODE and cardpointe_environment()=='production'
                and cardpointe_storefront_activation_status()['enabled'])
    except (ValueError,OSError,sqlite3.Error):
        return False


def _cardpointe_storefront_session(db,checkout_key):
    """Return a persisted website quote only for its original approved gateway."""
    if DEMO_MODE or not isinstance(checkout_key,str):
        return None
    credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,'production')
    if not credentials or credentials['site'].lower().endswith('-uat'):
        return None
    # A new-charge kill switch must not strand funds already sent. Explicit
    # operator merchant/site restrictions still apply to the original gateway.
    identity_policy={key:os.environ[key] for key in
        ('POS_CARDPOINTE_QUALIFIED_MERCHANT','POS_CARDPOINTE_QUALIFIED_SITE') if key in os.environ}
    if (cardpointe_activation.storefront_restriction(credentials,identity_policy)
            or not cardpointe_activation.storefront_approval_matches(CARDPOINTE_CONFIG,credentials)):
        return None
    row=db.execute('SELECT * FROM storefront_payment_sessions WHERE request_key=?',(checkout_key,)).fetchone()
    if not row:
        return None
    row=dict(row)
    if (row['environment']!='production' or not isinstance(row['digest'],str)
            or not isinstance(row['checkout'],str)
            or any(type(row[key]) is not int or row[key]<=0
                   for key in ('actor','location_id','register_id','amount_cents'))
            or type(row['expires']) is not int or row['expires']<0
            or not hmac.compare_digest(row['digest'],hashlib.sha256(row['checkout'].encode()).hexdigest())):
        return None
    original_site=row.get('gateway_site','')
    original_merchant=row.get('gateway_merchant','')
    if not isinstance(original_site,str) or not isinstance(original_merchant,str):
        return None
    # Older sessions have neither identity column. Their retained, bound owner
    # approval is required above; partial or conflicting identity is rejected.
    if (original_site or original_merchant) and (
            original_site.casefold()!=credentials['site'].casefold()
            or original_merchant!=credentials['merchant_id']):
        return None
    body=json.loads(row['checkout'])
    if not isinstance(body,dict) or body.get('request_key')!=checkout_key:
        return None
    row['identity_bound']=bool(original_site and original_merchant)
    row['gateway_site']=credentials['site']
    row['gateway_merchant']=credentials['merchant_id']
    return row


def cardpointe_storefront_checkout_allowed(db,checkout_key,*,actor=None,amount_cents=None):
    """Check a server-created website quote before a new authorization."""
    try:
        if not cardpointe_storefront_enabled():
            return False
        row=_cardpointe_storefront_session(db,checkout_key)
        return bool(row and row['identity_bound'] and row['expires']>0 and row['expires']>=int(time.time())
            and (actor is None or str(row['actor'])==str(actor))
            and (amount_cents is None or row['amount_cents']==amount_cents))
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error):
        return False


def cardpointe_storefront_attempt_allowed(db,attempt_id,*,checkout_key=None):
    """Service existing website funds without permitting another authorization."""
    try:
        attempt=gateway_attempts.get(db,attempt_id)
        if (attempt['provider']!='cardpointe' or attempt['environment']!='production'
                or attempt['status'] not in ('sending','uncertain','review','approved','posted')
                or (checkout_key is not None and attempt['checkout_key']!=checkout_key)):
            return False
        row=_cardpointe_storefront_session(db,attempt['checkout_key'])
        if not row or (attempt['actor'],attempt['amount_cents'],attempt['merchant'])!=(
                str(row['actor']),row['amount_cents'],row['gateway_merchant']):
            return False
        body=json.loads(row['checkout'])
        # Match create_order_body's authoritative preflight normalization.
        body['designer']=order_designers.checkout_name(db,body)
        expected=gateway_checkout.context_digest(body,staff_id=row['actor'],location_id=row['location_id'],
            register_id=row['register_id'],amount_cents=row['amount_cents'])
        return hmac.compare_digest(attempt['context_hash'],expected)
    except (ValueError,LookupError,TypeError,KeyError,OSError,sqlite3.Error):
        return False


def cardpointe_storefront_decline_verified(db,attempt_id,*,checkout_key=None):
    """Allow only local cleanup of a matching, confirmed website decline."""
    try:
        attempt=gateway_attempts.get(db,attempt_id)
        if (attempt['provider']!='cardpointe' or attempt['environment']!='production'
                or attempt['status']!='declined' or attempt['ledger_key'] is not None
                or not isinstance(attempt['retrieval_ref'],str)
                or not re.fullmatch(r'[0-9]{12}',attempt['retrieval_ref'])
                or (checkout_key is not None and attempt['checkout_key']!=checkout_key)):
            return False
        saved=db.execute('SELECT * FROM storefront_payment_sessions WHERE request_key=?',
                         (attempt['checkout_key'],)).fetchone()
        if not saved:
            return False
        row=dict(saved)
        if (row['environment']!='production' or not isinstance(row['digest'],str)
                or not isinstance(row['checkout'],str)
                or not hmac.compare_digest(row['digest'],hashlib.sha256(row['checkout'].encode()).hexdigest())):
            return False
        site,merchant=row.get('gateway_site',''),row.get('gateway_merchant','')
        if not isinstance(site,str) or not isinstance(merchant,str):
            return False
        if site or merchant:
            # This is local cleanup of a confirmed decline, not gateway access.
            # Bound modern evidence survives removal of credentials or approval.
            if (not re.fullmatch(r'[a-zA-Z0-9-]{1,63}',site) or site.lower().endswith('-uat')
                    or not re.fullmatch(r'[0-9]{1,32}',merchant)):
                return False
        else:
            row=_cardpointe_storefront_session(db,attempt['checkout_key'])
        if not row or (attempt['actor'],attempt['amount_cents'],attempt['merchant'])!=(
                str(row['actor']),row['amount_cents'],row['gateway_merchant']):
            return False
        body=json.loads(row['checkout'])
        if not isinstance(body,dict) or body.get('request_key')!=attempt['checkout_key']:
            return False
        body['designer']=order_designers.checkout_name(db,body)
        expected=gateway_checkout.context_digest(body,staff_id=row['actor'],location_id=row['location_id'],
            register_id=row['register_id'],amount_cents=row['amount_cents'])
        return hmac.compare_digest(attempt['context_hash'],expected)
    except (ValueError,LookupError,TypeError,KeyError,OSError,sqlite3.Error):
        return False


async def cardpointe_admin_guard(request):
    if denied := await guard(request):
        return denied
    if not staff.CURRENT.get().admin:
        return JSONResponse({"error": "Administrator access required."}, 403)
    if DEMO_MODE:
        return JSONResponse({"error": "Payment gateway configuration is disabled in demo mode."}, 403)


def stripe_install_path():
    return SECRET_FILE.with_name('stripe-installation')


def stripe_can_enroll(request):
    if (DEMO_MODE or LIVE_DEMO or getattr(staff.CURRENT.get(), 'company_role', None) != 'owner'
            or not stripe_onboarding.discovery_available(str(request.base_url).rstrip('/'))
            or os.getenv('POS_STRIPE_UAT_SUBMIT') == '1' or os.getenv('POS_STRIPE_UAT_TERMINAL') == '1'
            or any(os.path.lexists(path) for path in (stripe_install_path(), stripe_test_path(),
                    stripe_test_readers_path(), SECRET_FILE.with_name('stripe-onboarding')))):
        return False
    with closing(get_db()) as db:
        return not db.execute("SELECT 1 FROM meta WHERE k='sample' AND v='1'").fetchone()


def stripe_enroll(request):
    with stripe_settings.lock(stripe_test_path()):
        if not stripe_can_enroll(request):
            raise ValueError('Stripe setup unavailable.')
        origin = str(request.base_url).rstrip('/')
        stripe_onboarding.discover(origin)
        stripe_onboarding.save_enrollment(stripe_install_path(), origin)
        return stripe_onboarding_config(request)


def stripe_onboarding_config(request, *, automatic_only=False):
    if DEMO_MODE or LIVE_DEMO:
        return None
    origin = str(request.base_url).rstrip('/')
    registration = stripe_onboarding.configuration(SECRET_FILE.with_name('stripe-onboarding'), origin)
    if registration:
        return None if automatic_only else registration
    if (os.path.lexists(stripe_test_path()) or os.path.lexists(stripe_test_readers_path())
            or os.getenv('POS_STRIPE_UAT_SUBMIT') == '1' or os.getenv('POS_STRIPE_UAT_TERMINAL') == '1'):
        return None
    config = stripe_onboarding.managed_configuration(origin, SECRET, stripe_install_path())
    if not config:
        return None
    with closing(get_db()) as db:
        if db.execute("SELECT 1 FROM meta WHERE k='sample' AND v='1'").fetchone():
            return None
    return config


@app.get(stripe_onboarding.IDENTITY_PATH)
def stripe_installation(request: Request):
    # The central service verifies the bearer against this public digest once, over HTTPS.
    headers = {'Cache-Control':'no-store', 'X-Robots-Tag':'noindex, nofollow'}
    try:
        config = stripe_onboarding_config(request, automatic_only=True)
        if config:
            fingerprint = hashlib.sha256(config['token'].encode()).hexdigest()
            return JSONResponse({'token_sha256':fingerprint}, headers=headers)
    except (ValueError, OSError):
        pass
    return JSONResponse({}, 404, headers=headers)


def stripe_record_tests(config):
    return bool(config and config['mode']=='test' and os.getenv('POS_STRIPE_MANAGED_UAT')=='1'
                and getattr(staff.CURRENT.get(),'company_role',None)=='owner')


@app.post('/api/settings/stripe/qualification')
async def stripe_qualification(request: Request):
    if denied := await cardpointe_admin_guard(request):return denied
    origin = str(request.base_url).rstrip('/')
    if request.url.scheme!='https' or request.headers.get('origin')!=origin:
        return JSONResponse({'error':'Same-origin HTTPS required.'},403)
    try:
        config = stripe_onboarding_config(request)
        if not stripe_record_tests(config):
            return JSONResponse({'error':'Use an isolated managed sandbox.'},403)
        data = await json_object(request,STANDARD_JSON_LIMIT)
        if not isinstance(data,dict) or set(data)!={'channel','source'}:
            raise ValueError
        channel,source = data['channel'],data['source']
        if channel=='pos':
            if not isinstance(source,dict) or source.get('payment',{}).get('method')!='credit_card':
                raise ValueError
            stripe_test_attempts.validate_checkout(source)
            preflight=await create_order_body(request,source,gateway_preflight=True)
            if isinstance(preflight,Response):return preflight
            key,context,amount = stripe_pos_test._preflight(preflight,str(staff.CURRENT.get().id))
            quote = stripe_quotes.quote(SECRET,channel,[key,context],amount)
        else:
            def price():
                with closing(get_db()) as db:
                    return stripe_quotes.record(sys.modules[__name__],db,channel,source,staff.CURRENT.get().location)
            quote = await run_in_threadpool(price)
        result = await run_in_threadpool(stripe_onboarding.send,config,'checkout',None,
                                         request.cookies.get(COOKIE),SECRET,quote)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})
    except ValueError as exc:
        message = str(exc).strip()
        return JSONResponse({'error':message[:300] if message
                             else 'Check the test record, enabled channel and previous checkout in Stripe settings.'},
                            409,headers={'Cache-Control':'no-store'})
    except (OSError,sqlite3.Error,LookupError,TypeError,AttributeError):
        return JSONResponse({'error':'Check the test record, enabled channel and previous checkout in Stripe settings.'},
                            409,headers={'Cache-Control':'no-store'})


@app.post('/api/settings/stripe/onboarding')
async def stripe_shop_onboarding(request: Request):
    if denied := await cardpointe_admin_guard(request):return denied
    if request.url.scheme!='https' or request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({'error':'Same-origin HTTPS request required.'},403)
    body=await json_object(request,1024)
    action = body.get('action') if isinstance(body,dict) else None
    if action not in stripe_onboarding.ACTIONS:
        return JSONResponse({'error':'Invalid Stripe onboarding request.'},400)
    extra = {'finish':{'receipt'},'disconnect':{'account'},'channels':{'channels'},
             'checkout':{'channel','reference'}}.get(action,set())
    if (set(body) != {'action'} | extra
            or (action=='finish' and (not isinstance(body['receipt'],str)
                or not re.fullmatch('[A-Za-z0-9_-]{43}',body['receipt'])))
            or (action=='disconnect' and (not isinstance(body['account'],str)
                or not re.fullmatch('acct_[A-Za-z0-9]{8,128}',body['account'])))
            or (action=='channels' and (not isinstance(body['channels'],list)
                or any(c not in stripe_onboarding.CHANNELS for c in body['channels'])))
            or (action=='checkout' and (body['channel'] not in stripe_onboarding.CHANNELS
                or not isinstance(body['reference'],str) or not re.fullmatch('[0-9a-f]{32}',body['reference'])))):
        return JSONResponse({'error':'Invalid Stripe onboarding request.'},400)
    try:
        if body['action'] != 'status' and getattr(staff.CURRENT.get(), 'company_role', None) != 'owner':
            return JSONResponse({'error':'Only the shop owner can change Stripe connections.'},403)
        config=stripe_onboarding_config(request)
        if not config and body['action'] in ('authorize','create','status') and stripe_can_enroll(request):
            try:
                config = await run_in_threadpool(stripe_enroll, request)
            except (OSError, ValueError):
                return JSONResponse({'error':'Strata could not verify this shop address. Check the shop URL and try again. No Stripe request was made.'},
                                    409,headers={'Cache-Control':'no-store'})
        if not config:
            return JSONResponse({'error':'Stripe onboarding has not been configured for this shop.'},403)
        options = {k:body[k] for k in extra if k!='receipt'}
        if action=='checkout':
            # No customer records or browser-supplied amounts enter a hosted qualification payment.
            options = {'channel':body['channel'], 'cents':100,
                       'quote':hashlib.sha256(('fixture:'+body['reference']).encode()).hexdigest()}
        result=await run_in_threadpool(stripe_onboarding.send,config,action,body.get('receipt'),
                                       request.cookies.get(COOKIE),SECRET,options)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})
    except ValueError as exc:
        message = str(exc).strip()
        return JSONResponse({'error':message[:300] if message
                             else 'Unable to verify Stripe. Check the existing connection before continuing.'},
                            409,headers={'Cache-Control':'no-store'})
    except (OSError,sqlite3.Error):
        return JSONResponse({'error':'Unable to verify Stripe. Check the existing connection before continuing.'},
                            409,headers={'Cache-Control':'no-store'})


@app.get('/stripe-connect-return')
async def stripe_shop_return(request: Request):
    if denied := await cardpointe_admin_guard(request):return denied
    try:
        if not stripe_onboarding_config(request):raise ValueError
    except (ValueError,OSError):
        return PlainTextResponse('Open Stripe settings in the registered shop.',403)
    return HTMLResponse("""<!doctype html><html lang="en"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Stripe connection</title><link rel="stylesheet" href="/static/app.css">
        <main><h1>Stripe connection</h1><p id="return-status" role="status">Checking your connection…</p>
        <p>You can close this tab after verification.</p><a href="/pos#settings">Return to Shop Settings</a></main>
        <script src="/static/stripe-return.js" defer></script></html>""",
        headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer',
                 'Content-Security-Policy':"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})


def stripe_test_path():
    return SECRET_FILE.with_name('stripe-test-config')


def stripe_test_readers_path():
    return SECRET_FILE.with_name('stripe-test-readers')


@app.get('/api/settings/stripe/test')
async def stripe_test_settings_get(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    try:
        registration=stripe_onboarding_config(request)
        if registration or stripe_can_enroll(request):
            return JSONResponse({'onboarding_mode':registration['mode'] if registration else stripe_onboarding.DEFAULT_MODE,
                                 'discovery':not registration,'owner':staff.CURRENT.get().company_role=='owner',
                                 'managed_uat':stripe_record_tests(registration),'configured':False,
                                 'live_enabled':False,'uat_enabled':False,'terminal_enabled':False},
                                headers={'Cache-Control':'no-store'})
        data=stripe_settings.read(stripe_test_path())
        stripe_connect.check_origin(data,str(request.base_url).rstrip('/'))
    except (ValueError,OSError):
        return JSONResponse({'error':'Could not read Stripe test settings.'},500)
    managed=bool(data and 'platform_account' in data)
    return JSONResponse({'configured':bool(data and (not managed or data['connected_account'])),
                         'connect':managed,'connected_account':data.get('connected_account') if data else None,
                         'setup_pending':bool(managed and data['setup_reference'] and not data['connected_account']),
                         'publishable_key':data['publishable_key'] if data and not managed else '',
                         'live_enabled':False,
                         'uat_enabled':request.url.scheme=='https' and os.environ.get('POS_STRIPE_UAT_SUBMIT')=='1'
                             and staff.CURRENT.get().allows('sell'),
                         'terminal_enabled':request.url.scheme=='https' and os.environ.get('POS_STRIPE_UAT_TERMINAL')=='1'},
                        headers={'Cache-Control':'no-store'})


@app.put('/api/settings/stripe/test')
async def stripe_test_settings_save(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!='https' or request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({'error':'Same-origin HTTPS request required.'},403)
    body=await json_object(request,4096)
    try:
        if stripe_onboarding_config(request):
            return JSONResponse({'error':'Use the shop Stripe connection.'},403)
        body=stripe_settings.validate(body)
        with stripe_settings.lock(stripe_test_path()):
            if os.path.lexists(stripe_install_path()):
                return JSONResponse({'error':'Use the shop Stripe connection.'},403)
            old=stripe_settings.read(stripe_test_path())
            with closing(get_db()) as db:stripe_settings.ensure_key_preserved(db,old,body)
            stripe_settings.save(stripe_test_path(),body)
    except ValueError as exc:
        return JSONResponse({'error':str(exc)},400)
    except OSError:
        return JSONResponse({'error':'Could not save Stripe test settings.'},500)
    return JSONResponse({'ok':True,'live_enabled':False},headers={'Cache-Control':'no-store'})


@app.post('/api/settings/stripe/test/connection')
async def stripe_test_settings_connection(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!='https' or request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({'error':'Same-origin HTTPS request required.'},403)
    def check():
        try:
            data=stripe_settings.read(stripe_test_path())
            if not data:raise ValueError('Save Stripe test keys first.')
            stripe_connect.gateway(data,str(request.base_url).rstrip('/')).test_connection()
            return JSONResponse({'ok':True,'charged':False},headers={'Cache-Control':'no-store'})
        except ValueError as exc:
            return JSONResponse({'error':str(exc)},400)
        except (OSError,stripe_gateway.StripeUncertain):
            return JSONResponse({'error':'Could not verify Stripe test credentials.'},502)
    return await run_in_threadpool(check)


def stripe_uat_guard(request):
    if (DEMO_MODE or request.url.scheme!='https' or os.environ.get('POS_STRIPE_UAT_SUBMIT')!='1'):
        return JSONResponse({'error':'Stripe sandbox payments are disabled.'},403)
    if request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({'error':'Same-origin HTTPS request required.'},403)
    if not staff.CURRENT.get().allows('sell'):
        return JSONResponse({'error':'Selling permission required.'},403)


@app.post('/api/settings/stripe/test/connect')
async def stripe_connect_setup(request: Request):
    if denied := await cardpointe_admin_guard(request):return denied
    if denied := stripe_uat_guard(request):return denied
    body=await json_object(request,1024)
    if not isinstance(body,dict) or set(body)!={'action'} or body['action'] not in ('create','resume','status'):
        return JSONResponse({'error':'Choose a Stripe sandbox setup action.'},400)
    def run():
        path=stripe_test_path()
        try:
            with stripe_settings.lock(path):
                config=stripe_settings.read(path)
                if body['action']=='create':
                    with closing(get_db()) as db:
                        stripe_settings.ensure_key_preserved(db,None,{})
                    if stripe_test_readers_path().exists():
                        raise ValueError('Use a fresh local shop without reader assignments.')
                result=stripe_connect.setup(path,config,str(request.base_url).rstrip('/'),body['action'])
            return JSONResponse(result,headers={'Cache-Control':'no-store'})
        except (OSError,ValueError,sqlite3.Error,stripe_gateway.StripeUncertain):
            return JSONResponse({'error':'Could not verify Stripe setup. Refresh settings and check the original account before continuing.'},
                                409,headers={'Cache-Control':'no-store'})
    return await run_in_threadpool(run)


@app.get('/stripe-uat/return')
@app.get('/stripe-uat/refresh')
async def stripe_connect_return(request: Request):
    if denied := await cardpointe_admin_guard(request):return denied
    if request.url.scheme!='https' or os.environ.get('POS_STRIPE_UAT_SUBMIT')!='1':
        return JSONResponse({'error':'Stripe sandbox payments are disabled.'},403)
    message=('This test link expired. Choose Continue setup to get a fresh link.'
             if request.url.path.endswith('/refresh') else
             'Choose Check status to verify whether the test florist can accept payments.')
    return HTMLResponse('<title>Stripe sandbox</title><main><h1>Stripe sandbox</h1>'
        '<p>Return to Shop Settings → Payment Processing → Stripe in Flower Shop POS.</p>'
        '<p>'+message+'</p><a href="/pos">Open POS</a></main>',headers={'Cache-Control':'no-store'})


@app.get('/stripe-uat')
async def stripe_uat_page(request: Request):
    if denied := await cardpointe_admin_guard(request):return denied
    if (request.url.scheme!='https' or os.environ.get('POS_STRIPE_UAT_SUBMIT')!='1'
            or not staff.CURRENT.get().allows('sell')):
        return JSONResponse({'error':'Stripe sandbox payments are disabled.'},403)
    page=(APP/'templates'/'stripe-sandbox.html').read_text(encoding='utf-8')
    return HTMLResponse(page,headers={
        'Cache-Control':'private, no-store',
        'Content-Security-Policy':"default-src 'none'; script-src 'self' https://js.stripe.com; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self' https://api.stripe.com https://m.stripe.com https://m.stripe.network; "
            "frame-src https://js.stripe.com https://hooks.stripe.com; img-src 'self' data: https://q.stripe.com; "
            "base-uri 'none'; object-src 'none'; form-action 'self'; frame-ancestors 'none'",
    })


@app.post('/api/orders/stripe/uat-create')
async def stripe_order_uat_create(request: Request):
    if denied := await cardpointe_admin_guard(request):return denied
    if denied := stripe_uat_guard(request):return denied
    body=await json_object(request,STANDARD_JSON_LIMIT)
    try:
        stripe_test_attempts.validate_checkout(body)
    except ValueError:
        return JSONResponse({'error':'Card credentials are not allowed in the checkout.'},400,
                            headers={'Cache-Control':'no-store'})
    preflight=await create_order_body(request,body,gateway_preflight=True)
    if isinstance(preflight,Response):return preflight
    def create():
        try:
            with stripe_settings.lock(stripe_test_path()):
                config=stripe_settings.read(stripe_test_path())
                if not config:raise ValueError('Save Stripe test keys first.')
                client=stripe_connect.gateway(config,str(request.base_url).rstrip('/'))
                if 'platform_account' in config:
                    stripe_connect.require_cards(client)
                with closing(get_rw()) as db:
                    result=stripe_pos_test.create(db,client,
                        preflight=preflight,actor=str(staff.CURRENT.get().id))
            row=result['attempt']
            return JSONResponse({'attempt_id':row['id'],'status':row['status'],
                'client_secret':result['client_secret'],'publishable_key':config['publishable_key'],
                'connected_account':config.get('connected_account'),
                'amount_cents':row['amount_cents'],'order_saved':False},headers={'Cache-Control':'no-store'})
        except (ValueError,LookupError,OSError,sqlite3.Error,stripe_gateway.StripeUncertain):
            return JSONResponse({'error':'Test payment outcome could not be verified. Keep the original reference.'},409,
                                headers={'Cache-Control':'no-store'})
    return await run_in_threadpool(create)


@app.post('/api/orders/stripe/uat-preflight')
async def stripe_order_uat_preflight(request: Request):
    if denied := await cardpointe_admin_guard(request):return denied
    if denied := stripe_uat_guard(request):return denied
    body=await json_object(request,STANDARD_JSON_LIMIT)
    try:
        stripe_test_attempts.validate_checkout(body)
    except ValueError:
        return JSONResponse({'error':'Card credentials are not allowed in the checkout.'},400,
                            headers={'Cache-Control':'no-store'})
    result=await create_order_body(request,body,gateway_preflight=True)
    if isinstance(result,Response):return result
    try:
        stripe_test_attempts.validate_amount(result['amount_cents'])
    except (ValueError,KeyError):
        return JSONResponse({'error':'The amount is not eligible for a Stripe test payment.'},400,
                            headers={'Cache-Control':'no-store'})
    # Check before the browser stores a pending reference. Creation rechecks under lock.
    def check_florist():
        config=stripe_settings.read(stripe_test_path())
        if config and 'platform_account' in config:
            stripe_connect.require_cards(stripe_connect.gateway(config,str(request.base_url).rstrip('/')))
    try:
        await run_in_threadpool(check_florist)
    except (ValueError,OSError,stripe_gateway.StripeUncertain):
        return JSONResponse({'error':'Check the florist account and card access in Stripe settings first.'},
                            409,headers={'Cache-Control':'no-store'})
    return JSONResponse({'amount_cents':result['amount_cents'],'order_saved':False},headers={'Cache-Control':'no-store'})


@app.get('/api/settings/stripe/test/attempts')
async def stripe_uat_attempts(request: Request):
    if denied := await cardpointe_admin_guard(request):return denied
    if (request.url.scheme!='https' or os.environ.get('POS_STRIPE_UAT_SUBMIT')!='1'):
        return JSONResponse({'error':'Stripe sandbox payments are disabled.'},403)
    if not staff.CURRENT.get().allows('sell'):
        return JSONResponse({'error':'Selling permission required.'},403)
    with closing(get_db()) as db:
        rows=[dict(row) for row in db.execute("""SELECT id,checkout_key,amount_cents,status,updated_at
            FROM gateway_payment_attempts WHERE provider='stripe' AND environment='uat' AND actor=?
            ORDER BY created_at DESC LIMIT 100""",(str(staff.CURRENT.get().id),))]
    return JSONResponse({'attempts':rows},headers={'Cache-Control':'no-store'})


@app.post('/api/settings/stripe/test/attempt/{attempt_id}/reconcile')
async def stripe_uat_reconcile(request: Request,attempt_id: str):
    if denied := await cardpointe_admin_guard(request):return denied
    if denied := stripe_uat_guard(request):return denied
    def reconcile():
        try:
            with stripe_settings.lock(stripe_test_path()):
                config=stripe_settings.read(stripe_test_path())
                if not config:raise ValueError('Stripe test configuration unavailable.')
                with closing(get_rw()) as db:
                    row=gateway_attempts.get(db,attempt_id)
                    if row['actor']!=str(staff.CURRENT.get().id):raise LookupError
                    row=stripe_test_attempts.reconcile(db,stripe_connect.gateway(config,str(request.base_url).rstrip('/')),attempt_id)
            return JSONResponse({'attempt_id':row['id'],'status':row['status'],'order_saved':False},headers={'Cache-Control':'no-store'})
        except (ValueError,LookupError,OSError,sqlite3.Error,stripe_gateway.StripeUncertain):
            return JSONResponse({'error':'Test payment could not be verified. Keep the original reference.'},409,
                                headers={'Cache-Control':'no-store'})
    return await run_in_threadpool(reconcile)


@app.post('/api/settings/stripe/test/attempt/{attempt_id}/cancel')
async def stripe_uat_cancel(request: Request,attempt_id: str):
    if denied := await cardpointe_admin_guard(request):return denied
    if denied := stripe_uat_guard(request):return denied
    body=await json_object(request,4096)
    if body!={'confirmation':'CANCEL TEST'}:
        return JSONResponse({'error':'Confirm cancellation of the Stripe test payment.'},400)
    def cancel():
        try:
            with stripe_settings.lock(stripe_test_path()):
                config=stripe_settings.read(stripe_test_path())
                if not config:raise ValueError('Stripe test configuration unavailable.')
                with closing(get_rw()) as db:
                    row=stripe_test_attempts.cancel(db,stripe_connect.gateway(config,str(request.base_url).rstrip('/')),
                        attempt_id,str(staff.CURRENT.get().id))
            return JSONResponse({'attempt_id':row['id'],'status':row['status'],'order_saved':False},headers={'Cache-Control':'no-store'})
        except (ValueError,LookupError,OSError,sqlite3.Error,stripe_gateway.StripeUncertain):
            return JSONResponse({'error':'Cancellation was not verified. Check the original test before another action.'},409,
                                headers={'Cache-Control':'no-store'})
    return await run_in_threadpool(cancel)


async def stripe_terminal_guard(request,*,mutation=False):
    if denied := await cardpointe_admin_guard(request):return denied
    if request.url.scheme!='https' or os.environ.get('POS_STRIPE_UAT_TERMINAL')!='1':
        return JSONResponse({'error':'Stripe test reader settings are disabled.'},403)
    if mutation and request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({'error':'Same-origin HTTPS request required.'},403)


@app.get('/api/settings/stripe/test/readers')
async def stripe_test_readers_get(request: Request):
    if denied := await stripe_terminal_guard(request):return denied
    try:
        config=stripe_terminal_config.read(stripe_test_readers_path())
        with closing(get_db()) as db:
            registers=[dict(row) for row in db.execute('SELECT id,name,location_id FROM registers WHERE active ORDER BY location_id,name')]
        return JSONResponse({'account_id':config['account_id'] if config else '',
            'assignments':config['registers'] if config else {},'registers':registers,'payment_enabled':False},
            headers={'Cache-Control':'no-store'})
    except (OSError,ValueError,sqlite3.Error):
        return JSONResponse({'error':'Could not read Stripe test reader settings.'},500)


def stripe_reader_discovery(request):
    config=stripe_settings.read(stripe_test_path())
    if not config:raise ValueError('Save Stripe test keys first.')
    gateway=stripe_connect.gateway(config,str(request.base_url).rstrip('/'))
    account=gateway.account_id()
    return account,gateway.list_readers()


@app.post('/api/settings/stripe/test/readers/discover')
async def stripe_test_readers_discover(request: Request):
    if denied := await stripe_terminal_guard(request,mutation=True):return denied
    def discover():
        try:
            with stripe_settings.lock(stripe_test_path()):account,result=stripe_reader_discovery(request)
            return JSONResponse({'account_id':account,**result},headers={'Cache-Control':'no-store'})
        except (ValueError,OSError,stripe_gateway.StripeUncertain):
            return JSONResponse({'error':'Could not verify Stripe test readers.'},409)
    return await run_in_threadpool(discover)


@app.put('/api/settings/stripe/test/readers')
async def stripe_test_readers_save(request: Request):
    if denied := await stripe_terminal_guard(request,mutation=True):return denied
    body=await json_object(request,65536)
    def save():
        try:
            choice=stripe_terminal_config.validate(body)
            with stripe_settings.lock(stripe_test_path()):
                account,found=stripe_reader_discovery(request)
                if account!=choice['account_id']:raise ValueError('The Stripe test account changed.')
                available={reader['id'] for reader in found['readers'] if reader['supported']}
                if not set(choice['registers'].values()).issubset(available):
                    raise ValueError('Choose a discovered compatible test reader.')
                with closing(get_db()) as db:
                    active={str(row[0]) for row in db.execute('SELECT id FROM registers WHERE active')}
                if not set(choice['registers']).issubset(active):raise ValueError('Choose an active POS register.')
                stripe_terminal_config.save(stripe_test_readers_path(),choice)
            return {'ok':True,'payment_enabled':False}
        except ValueError as exc:
            return JSONResponse({'error':str(exc)},400)
        except (OSError,sqlite3.Error,stripe_gateway.StripeUncertain):
            return JSONResponse({'error':'Could not verify or save Stripe test readers.'},409)
    return await run_in_threadpool(save)


@app.get("/api/settings/cardpointe")
async def cardpointe_config_status(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    try:
        status=cardpointe_settings.public_status(CARDPOINTE_CONFIG)
        activation=cardpointe_activation_status()
        status.update(activation=activation,activation_available=activation["qualified"],
            provider="cardpointe" if cardpointe_production_enabled() else "offline",
            environment=cardpointe_environment(),sandbox_ledger_available=CARDPOINTE_SANDBOX_LEDGER_READY,
            storefront_activation=cardpointe_storefront_activation_status(),
            pos_checkout=cardpointe_pos_checkout_status())
        return JSONResponse(status,headers={"Cache-Control":"no-store"})
    except (ValueError, OSError, sqlite3.Error):
        return JSONResponse({"error": "Could not read private gateway configuration."}, 500)


@app.get('/api/settings/cardpointe/test-accounts')
async def list_cardpointe_test_accounts(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    with closing(get_db()) as db:
        rows=[dict(row) for row in db.execute('''SELECT t.customer_id,c.name,t.created_at
            FROM cardpointe_test_accounts t JOIN customers c ON c.customer_id=t.customer_id
            ORDER BY t.created_at DESC,t.customer_id DESC''')]
    return JSONResponse({'accounts':rows},headers={'Cache-Control':'no-store'})


@app.post('/api/settings/cardpointe/test-accounts')
async def create_cardpointe_test_account(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!='https' or request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({'error':'Same-origin HTTPS request required.'},403)
    body=await json_object(request,2048)
    if set(body)!={'label'}:
        return JSONResponse({'error':'Enter a name for the new test account.'},400)
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG), closing(get_rw()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if cardpointe_sandbox_cleanup.mode(db)!='uat' or not cardpointe_sandbox_ledger_enabled():
                raise ValueError('Select sandbox mode to create a test account.')
            result=cardpointe_test_accounts.create(sys.modules[__name__],db,body['label'],staff.CURRENT.get().id)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})
    except (ValueError,OSError,sqlite3.Error) as exc:
        return JSONResponse({'error':str(exc) if isinstance(exc,ValueError) else 'Could not create test account.'},409)


@app.put('/api/settings/cardpointe-mode')
async def cardpointe_mode_save(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!='https' or request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({'error':'Same-origin HTTPS request required.'},403)
    body=await json_object(request,1024)
    if set(body)!={'environment'} or body['environment'] not in ('uat','production'):
        return JSONResponse({'error':'Choose sandbox or production.'},400)
    target=body['environment']
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            if target=='uat':
                if not CARDPOINTE_SANDBOX_LEDGER_READY:
                    raise ValueError('Sandbox order posting is not available on this deployment.')
                credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,'uat')
                if not credentials or not credentials['site'].lower().endswith('-uat'):
                    raise ValueError('Configure sandbox credentials before switching.')
            with closing(get_rw()) as db,db:
                db.execute('BEGIN IMMEDIATE')
                cardpointe_sandbox_cleanup.switch(db,target)
        return JSONResponse({'environment':target,'pos_checkout':cardpointe_pos_checkout_status(target)},
                            headers={'Cache-Control':'no-store'})
    except (ValueError, OSError, sqlite3.Error) as exc:
        return JSONResponse({'error':str(exc) if isinstance(exc,ValueError) else 'Could not change payment environment.'},409)


@app.put("/api/settings/cardpointe/{environment}")
async def cardpointe_config_save(environment: str, request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!="https" or request.headers.get("origin")!=str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)
    body = await json_object(request, 8192)
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            old=cardpointe_settings.read(CARDPOINTE_CONFIG,environment)
            if body.get("password") == "":
                if not old:
                    raise ValueError("Enter the API password to save new credentials.")
                identity=(cardpointe_settings.normalize_site(body.get("site")),
                          body.get("merchant_id"),body.get("username"))
                if identity != (old["site"],old["merchant_id"],old["username"]):
                    raise ValueError("Enter the API password when changing the gateway site, merchant ID, or API username.")
                body={**body,"password":old["password"]}
            body=cardpointe_settings.validate_environment(body,environment)
            with closing(get_db()) as db:
                cardpointe_settings.ensure_identity_preserved(db,old,body,environment)
            cardpointe_settings.save(CARDPOINTE_CONFIG, environment, body)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    except (OSError, sqlite3.Error):
        return JSONResponse({"error": "Could not save private gateway configuration."}, 500)
    return {"ok": True}


@app.delete("/api/settings/cardpointe/{environment}")
async def cardpointe_config_remove(environment: str, request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!="https" or request.headers.get("origin")!=str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            old=cardpointe_settings.read(CARDPOINTE_CONFIG,environment)
            with closing(get_db()) as db:
                cardpointe_settings.ensure_identity_preserved(db,old,None,environment)
            cardpointe_settings.path_for(CARDPOINTE_CONFIG, environment).unlink(missing_ok=True)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    except OSError:
        return JSONResponse({"error": "Could not remove private gateway configuration."}, 500)
    return {"ok": True}


def cardpointe_check(environment):
    if environment not in cardpointe_settings.ENVIRONMENTS:
        return JSONResponse({"error": "Choose sandbox or production."}, 400)
    try:
        credentials = cardpointe_settings.read(CARDPOINTE_CONFIG, environment)
        if not credentials:
            return JSONResponse({"error": "Save gateway credentials first."}, 400)
        credentials = cardpointe_settings.validate_environment(credentials, environment)
        cardpointe.CardPointe(**credentials).test_connection()
    except cardpointe.GatewayUncertain as exc:
        return JSONResponse({"error": getattr(exc, "diagnostic", "Could not verify gateway credentials. Check the assigned site and account."),
                             "charged": False}, 502, headers={"Cache-Control": "no-store"})
    except (ValueError, OSError):
        return JSONResponse({"error": "Could not read valid gateway credentials. Review and save the settings again."}, 400)
    return {"ok": True, "charged": False}


@app.post("/api/settings/cardpointe/{environment}/test")
async def cardpointe_config_test(environment: str, request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    return await run_in_threadpool(cardpointe_check, environment)


@app.put("/api/settings/cardpointe-activation")
async def cardpointe_activation_save(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!="https" or request.headers.get("origin")!=str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)
    body=await json_object(request,8192)
    if set(body)!={"enabled","allow_external","confirmation"} or body["confirmation"]!="ACTIVATE" and body["enabled"] is not False:
        return JSONResponse({"error":"Confirm the requested production payment change."},400)
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG):
            result=cardpointe_activation.save(CARDPOINTE_CONFIG,os.environ,enabled=body["enabled"],
                allow_external=body["allow_external"],demo=DEMO_MODE,ready=CARDPOINTE_PRODUCTION_INTERFACES_READY)
        return JSONResponse(result,headers={"Cache-Control":"no-store"})
    except (ValueError,OSError) as exc:
        return JSONResponse({"error":str(exc) if isinstance(exc,ValueError) else "Activation settings unavailable."},409)


@app.put('/api/settings/cardpointe-storefront-activation')
async def cardpointe_storefront_activation_save(request: Request):
    if denied:=await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme!='https' or request.headers.get('origin')!=str(request.base_url).rstrip('/'):
        return JSONResponse({'error':'Same-origin HTTPS request required.'},403)
    body=await json_object(request,4096)
    if (set(body)!={'enabled','merchant_approved','merchant_id','site','confirmation'}
            or type(body['enabled']) is not bool or type(body['merchant_approved']) is not bool
            or not isinstance(body['merchant_id'],str) or not isinstance(body['site'],str)
            or not isinstance(body['confirmation'],str)):
        return JSONResponse({'error':'Choose explicit website activation and merchant approval options.'},400)
    if body['enabled'] and (not body['merchant_approved'] or body['confirmation']!='ACTIVATE WEBSITE'):
        return JSONResponse({'error':'Confirm merchant approval and enable website payments.'},400)
    operator=staff.CURRENT.get()
    def save_website_activation():
        try:
            with cardpointe_settings.lock(CARDPOINTE_CONFIG):
                if body['enabled']:
                    if cardpointe_environment()!='production':
                        raise ValueError('Use Production for checkout before activating live website payments.')
                    credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,'production')
                    restriction=cardpointe_activation.storefront_restriction(credentials,os.environ,demo=DEMO_MODE)
                    if restriction:
                        raise ValueError(restriction)
                    if (body['merchant_id']!=credentials['merchant_id']
                            or body['site'].casefold()!=credentials['site'].casefold()):
                        raise ValueError('Production credentials changed. Review the saved merchant and site before activating.')
                    # A connection check authenticates saved credentials; the
                    # owner's separate assertion records live API approval.
                    cardpointe.CardPointe(**credentials).test_connection()
                result=cardpointe_activation.storefront_save(CARDPOINTE_CONFIG,os.environ,
                    enabled=body['enabled'],merchant_approved=body['merchant_approved'],
                    merchant_id=body['merchant_id'],site=body['site'],approved_by=str(operator.id),demo=DEMO_MODE)
            return JSONResponse(result,headers={'Cache-Control':'no-store'})
        except cardpointe.GatewayUncertain:
            return JSONResponse({'error':'Could not verify the saved production connection. Website payments were not activated.',
                                 'charged':False},502,headers={'Cache-Control':'no-store'})
        except ValueError as exc:
            return JSONResponse({'error':str(exc)},409,headers={'Cache-Control':'no-store'})
        except (OSError,sqlite3.Error):
            return JSONResponse({'error':'Website activation settings are busy or unavailable.'},409,
                                headers={'Cache-Control':'no-store'})
    return await run_in_threadpool(save_website_activation)


@app.put('/api/settings/cardpointe-pos-checkout')
async def cardpointe_pos_checkout_save(request: Request):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme != 'https' or request.headers.get('origin') != str(request.base_url).rstrip('/'):
        return JSONResponse({'error': 'Same-origin HTTPS request required.'}, 403)
    body = await json_object(request, 4096)
    if (set(body) != {'environment', 'enabled', 'merchant_approved', 'merchant_id', 'site', 'confirmation'}
            or body['environment'] not in ('uat', 'production')
            or type(body['enabled']) is not bool or type(body['merchant_approved']) is not bool
            or not all(isinstance(body[key], str) for key in ('merchant_id', 'site', 'confirmation'))):
        return JSONResponse({'error': 'Choose explicit POS checkout and merchant approval options.'}, 400)
    if (body['enabled'] and body['environment'] == 'production'
            and (not body['merchant_approved'] or body['confirmation'] != 'ACTIVATE POS')):
        return JSONResponse({'error': 'Confirm merchant approval for staff-entered Gateway API payments.'}, 400)
    operator = staff.CURRENT.get()
    def save_pos_checkout():
        try:
            with cardpointe_settings.lock(CARDPOINTE_CONFIG):
                if body['enabled']:
                    environment = body['environment']
                    if cardpointe_environment() != environment:
                        raise ValueError('Apply this checkout environment before enabling its POS checkout option.')
                    credentials = cardpointe_settings.read(CARDPOINTE_CONFIG, environment)
                    restriction = cardpointe_activation.pos_restriction(credentials, os.environ, environment, demo=DEMO_MODE)
                    if restriction:
                        raise ValueError(restriction)
                    if (credentials['merchant_id'] != body['merchant_id']
                            or credentials['site'].casefold() != body['site'].casefold()):
                        raise ValueError('Gateway credentials changed. Review the saved merchant and site first.')
                    if environment == 'production':
                        cardpointe.CardPointe(**credentials).test_connection()
                result = cardpointe_activation.pos_save(CARDPOINTE_CONFIG, os.environ,
                    environment=body['environment'], enabled=body['enabled'],
                    merchant_approved=body['merchant_approved'], merchant_id=body['merchant_id'],
                    site=body['site'], approved_by=str(operator.id), demo=DEMO_MODE)
            return JSONResponse(result, headers={'Cache-Control': 'no-store'})
        except cardpointe.GatewayUncertain:
            return JSONResponse({'error': 'Could not verify the saved production connection. POS checkout was not enabled.',
                                 'charged': False}, 502, headers={'Cache-Control': 'no-store'})
        except ValueError as exc:
            return JSONResponse({'error': str(exc)}, 409, headers={'Cache-Control': 'no-store'})
        except (OSError, sqlite3.Error):
            return JSONResponse({'error': 'POS checkout settings are busy or unavailable.'}, 409,
                                headers={'Cache-Control': 'no-store'})
    return await run_in_threadpool(save_pos_checkout)


async def terminal_admin_guard(request, *, mutation=False):
    if denied := await cardpointe_admin_guard(request):
        return denied
    if request.url.scheme != "https":
        return JSONResponse({"error":"HTTPS required."},403)
    if mutation and request.headers.get("origin") != str(request.base_url).rstrip("/"):
        return JSONResponse({"error":"Same-origin HTTPS request required."},403)


@app.get("/api/settings/cardpointe-terminal")
async def terminal_config_status(request: Request,environment: str="uat"):
    if denied := await terminal_admin_guard(request):
        return denied
    try:
        result=cardpointe_terminal_config.public(CARDPOINTE_CONFIG,environment)
        with closing(get_db()) as db:
            result["available_registers"]=[dict(row) for row in db.execute(
                "SELECT id,name,location_id FROM registers WHERE active ORDER BY location_id,name")]
        return JSONResponse(result,headers={"Cache-Control":"no-store"})
    except (ValueError,OSError):
        return JSONResponse({"error":"Could not read terminal configuration."},500)


@app.put("/api/settings/cardpointe-terminal")
async def terminal_config_save(request: Request,environment: str="uat"):
    if denied := await terminal_admin_guard(request,mutation=True):
        return denied
    body=await json_object(request,65536)
    try:
        with cardpointe_settings.lock(CARDPOINTE_CONFIG), cardpointe_terminal_config.lock(CARDPOINTE_CONFIG,environment):
            old=cardpointe_terminal_config.read(CARDPOINTE_CONFIG,environment)
            if body.get("api_key")=="" and old and old["merchant_id"]==body.get("merchant_id"):
                body["api_key"]=old["api_key"]
            body=cardpointe_terminal_config.validate(body)
            with closing(get_db()) as db:
                valid={str(row[0]) for row in db.execute("SELECT id FROM registers WHERE active")}
            if not set(body["registers"]).issubset(valid):
                raise ValueError("Assign terminals only to active registers.")
            credentials=cardpointe_settings.read(CARDPOINTE_CONFIG,environment)
            if not credentials or credentials["merchant_id"]!=body["merchant_id"]:
                raise ValueError("Configure the matching gateway merchant first.")
            other=cardpointe_terminal_config.read(CARDPOINTE_CONFIG,"production" if environment=="uat" else "uat")
            if other and set(other["registers"].values()) & set(body["registers"].values()):
                raise ValueError("Do not share assigned terminals between UAT and production.")
            cardpointe_terminal_config.save(CARDPOINTE_CONFIG,body,environment)
        return {"ok":True}
    except ValueError as exc:
        return JSONResponse({"error":str(exc)},400)
    except OSError:
        return JSONResponse({"error":"Terminal configuration is busy or unavailable."},409)


def terminal_check(register_id=None,environment="uat"):
    try:
        with cardpointe_terminal_config.lock(CARDPOINTE_CONFIG):
            config=cardpointe_terminal_config.read(CARDPOINTE_CONFIG)
            if not config:
                raise ValueError("Save terminal credentials first.")
            terminal=cardpointe_terminal.Terminal(config["merchant_id"],config["api_key"],environment=environment)
            devices=terminal.list_terminals()
            if register_id is None:
                return {"terminals":devices,"charged":False}
            hsn=config["registers"].get(str(register_id))
            if not hsn or hsn not in devices:
                raise ValueError("Assigned terminal is not available for this merchant.")
            session=terminal.connect(hsn)
            try:
                terminal.ping(hsn,session)
            finally:
                terminal.disconnect(hsn,session)
            return {"ok":True,"charged":False}
    except (ValueError,OSError,cardpointe.GatewayUncertain):
        return JSONResponse({"error":"Terminal discovery or connection could not be verified."},409)


@app.post("/api/settings/cardpointe-terminal/discover")
async def terminal_discover(request: Request,environment: str="uat"):
    if denied := await terminal_admin_guard(request,mutation=True):
        return denied
    return await run_in_threadpool(terminal_check,environment=environment)


@app.post("/api/settings/cardpointe-terminal/{register_id}/test")
async def terminal_test(register_id: int,request: Request,environment: str="uat"):
    if denied := await terminal_admin_guard(request,mutation=True):
        return denied
    return await run_in_threadpool(terminal_check,register_id,environment)


@app.get("/api/settings/google-keys")
async def google_key_status(request: Request):
    if denied := await guard(request):
        return denied
    return {service: google_keys.source(GOOGLE_KEYS_DIR, service) for service in google_keys.SERVICES}


@app.api_route("/api/settings/google-keys/{service}", methods=["PUT", "DELETE"])
async def change_google_key(service: str, request: Request):
    if denied := await guard(request):
        return denied
    if service not in google_keys.SERVICES:
        return JSONResponse({"error": "Choose Places or Routes."}, 404)
    try:
        if request.method == "PUT":
            body = await json_object(request, 512)
            google_keys.save(GOOGLE_KEYS_DIR, service, body.get("key"))
        else:
            google_keys.remove(GOOGLE_KEYS_DIR, service)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    except OSError:
        return JSONResponse({"error": "The POS could not update its Google API key file."}, 500)
    return {"source": google_keys.source(GOOGLE_KEYS_DIR, service)}


@app.post("/api/settings/smtp-password")
async def store_smtp_password(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request)
    try:
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            settings = read_settings(con)
            identity = smtp_relay.password_identity(settings)
            if not all(identity):
                return JSONResponse({"error": "Save the SMTP host and username before saving a password."}, 400)
            expected = body.get("identity")
            if expected is not None and expected != identity:
                return JSONResponse({"error": "The SMTP account changed. Reload settings and verify the account."}, 409)
            smtp_relay.save_password(SMTP_PASSWORD_FILE, body.get("password"), settings)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    except OSError:
        return JSONResponse({"error": "The POS could not save its SMTP password file."}, 500)
    return {"ok": True}


@app.delete("/api/settings/smtp-password")
async def remove_smtp_password(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    try:
        SMTP_PASSWORD_FILE.unlink(missing_ok=True)
    except OSError:
        return JSONResponse({"error": "The POS could not remove its SMTP password file."}, 500)
    return {"ok": True}


def check_smtp_relay():
    try:
        with closing(get_db()) as con:
            settings = read_settings(con)
        smtp_relay.test_connection(settings, smtp_relay.read_password(SMTP_PASSWORD_FILE, settings))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    except smtp_relay.RelayError as exc:
        return JSONResponse({"error": str(exc)}, 502)
    except OSError:
        return JSONResponse({"error": "The POS could not read its SMTP password file."}, 500)
    return {"ok": True}


@app.post("/api/settings/smtp-test")
async def test_smtp_relay(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(check_smtp_relay)


# ===============================================
# Phase 4 - order depth (email receipt, credit memo, designer notes/photos,
# address validation, drafts) — clone-side records; live site untouched
# ===============================================
@app.post("/api/order/{eid}/email-receipt")
async def queue_email_receipt(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request)
    recipient_email = None
    if "recipient_email" in body:
        try:
            recipient_email = statement_email.validate_recipient_email(body["recipient_email"])
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
    con = get_rw()
    try:
        order = con.execute("SELECT payment_method FROM orders WHERE entity_id=?", (eid,)).fetchone()
        if order is None:
            return JSONResponse({"error": "not found"}, 404)
        if order["payment_method"] == payment_types.WRITE_OFF:
            return JSONResponse({"error": "Shop write-offs do not have a payment receipt."}, 409)
        con.execute("UPDATE orders SET email_receipt_queued=1 WHERE entity_id=?", (eid,))
        audit(con, "orders", eid, "email_receipt_queued", 0, 1)
        if recipient_email:
            audit(con, "orders", eid, "email_receipt_recipient", None, recipient_email)
        if body.get("note"):
            audit(con, "orders", eid, "email_receipt_note", None, body["note"])
        save_version(con, eid, staff.actor(), "email_receipt")
        con.commit()
        return {"ok": True, "queued": True, "pending_send": True,
                "note": "email receipt queued - follow up manually"}
    finally:
        con.close()


@app.post("/api/order/{eid}/credit-memo")
async def record_credit_memo(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    note = body.get("note")
    if not isinstance(note, str) or not note.strip():
        return JSONResponse({"error": "note required"}, 400)
    note = note.strip()
    con = get_rw()
    try:
        if con.execute("SELECT 1 FROM orders WHERE entity_id=?", (eid,)).fetchone() is None:
            return JSONResponse({"error": "not found"}, 404)
        con.execute("UPDATE orders SET credit_memo_note=? WHERE entity_id=?", (note, eid))
        audit(con, "orders", eid, "credit_memo_note", None, note)
        save_version(con, eid, staff.actor(), "credit_memo")
        con.commit()
        return {"ok": True, "recorded": True,
                "note": "credit memo recorded - follow up manually"}
    finally:
        con.close()


@app.post("/api/order/{eid}/design-notes")
async def set_design_notes(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    notes = body.get("notes") or ""
    if not isinstance(notes, str):
        return JSONResponse({"error": "Design notes must be text."}, 400)
    notes = notes.strip()
    con = get_rw()
    try:
        if con.execute("SELECT 1 FROM orders WHERE entity_id=?", (eid,)).fetchone() is None:
            return JSONResponse({"error": "not found"}, 404)
        con.execute("UPDATE orders SET design_notes=? WHERE entity_id=?", (notes, eid))
        audit(con, "orders", eid, "design_notes", None, notes)
        save_version(con, eid, staff.actor(), "design_notes")
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/order/{eid}/photo-refs")
async def set_photo_refs(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    refs = body.get("refs") or []
    con = get_rw()
    try:
        if con.execute("SELECT 1 FROM orders WHERE entity_id=?", (eid,)).fetchone() is None:
            return JSONResponse({"error": "not found"}, 404)
        con.execute("UPDATE orders SET photo_refs=? WHERE entity_id=?", (json.dumps(refs), eid))
        audit(con, "orders", eid, "photo_refs", None, json.dumps(refs))
        save_version(con, eid, staff.actor(), "photo_refs")
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/order/{eid}/validate-address")
async def validate_address(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        o = con.execute("""SELECT billing_addr_raw,shipping_addr_raw,order_type,channel_suffix,address_validated
                           FROM orders WHERE entity_id=?""", (eid,)).fetchone()
        if o is None:
            return JSONResponse({"error": "Order not found."}, 404)
        delivery = bool(o["shipping_addr_raw"] or delivery_routing.is_delivery(dict(o))
                        or financials.is_wire_out(dict(o)))
        party = "Delivery" if delivery else "Billing"
        address = o["shipping_addr_raw"] if delivery else o["billing_addr_raw"]
        valid = print_contacts.has_postal_address(address)
        if valid != bool(o["address_validated"]):
            con.execute("UPDATE orders SET address_validated=? WHERE entity_id=?", (int(valid), eid))
            audit(con, "orders", eid, "address_validated", o["address_validated"], int(valid))
            save_version(con, eid, staff.actor(), "validate_address")
        message = (f"{party} address has a street and postal code." if valid else
                   f"Check the street, city, state and ZIP or postal code in the {party.lower()} address.")
        return {"ok": True, "validated": valid, "message": message}


@app.post("/api/order/{eid}/draft")
async def set_draft(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request)
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT 1 FROM orders WHERE entity_id=?", (eid,)).fetchone() is None:
            return JSONResponse({"error": "not found"}, 404)
        flag = 1 if body.get("is_draft") else 0
        if flag and has_recorded_financial_activity(con, eid):
            return JSONResponse({"error": "Orders with recorded financial activity cannot become drafts."}, 409)
        cur = con.execute("SELECT is_draft FROM orders WHERE entity_id=?", (eid,)).fetchone()
        old = cur["is_draft"] if cur else 0
        if old and not flag:
            row = con.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
            try:
                order_intake.validate_fulfillment_date(financials.date_text(row["delivery_date"]) or financials.date_text(row["delivery_date_disp"]))
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
            if row["source"] == "clone" and row["payment_method"] != "fsn-provider":
                try:
                    order_intake.checkout_contacts(dict(row))
                    payment_types.checkout_method(con, {"payment_method": row["payment_method"],
                        "charge_to_house_account": bool(row["house_account_due_date"])}, required=True)
                except ValueError as exc:
                    return JSONResponse({"error": str(exc)}, 400)
            try:
                for sku in inventory_reservations.consume_for_order(con, eid):
                    product = con.execute(f"SELECT {CATALOG_FIELDS} FROM catalog WHERE sku=?", (sku,)).fetchone()
                    if product:
                        storefront.catalog_changed(con, product, dict(product))
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 409)
        con.execute("UPDATE orders SET is_draft=? WHERE entity_id=?", (flag, eid))
        audit(con, "orders", eid, "is_draft", old, flag)
        save_version(con, eid, staff.actor(), "draft")
        con.commit()
        return {"ok": True, "is_draft": flag}
    finally:
        con.close()


@app.get("/api/search")
async def global_search(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(search_directory, (request.query_params.get("q") or "").strip(), request.query_params)


def search_directory(q, params=None):
    try:
        return site_search.search(sys.modules[__name__], q, params or {})
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)


@app.get("/api/cms/pages")
async def cms_list(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        return [dict(r) for r in con.execute("SELECT id,title,slug,updated_at,updated_by FROM cms_pages ORDER BY title")]
    finally:
        con.close()


@app.post("/api/cms/pages")
async def cms_create(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    title = (body.get("title") or "").strip()
    slug = (body.get("slug") or "").strip().lower()
    content = body.get("content") or ""
    if not title or not slug or not re.match(r"^[a-z0-9-]+$", slug):
        return JSONResponse({"error": "title and slug (lowercase alphanumeric/hyphen) required"}, 400)
    con = get_rw()
    try:
        if con.execute("SELECT 1 FROM cms_pages WHERE slug=?", (slug,)).fetchone():
            return JSONResponse({"error": f"slug exists: {slug}"}, 400)
        con.execute("INSERT INTO cms_pages(title,slug,content,updated_at,updated_by) VALUES (?,?,?,?,?)",
                    (title, slug, content, now_iso(), staff.actor()))
        audit(con, "cms_pages", slug, "page", None, title)
        con.commit()
        return {"ok": True, "slug": slug}
    finally:
        con.close()


@app.get("/api/cms/pages/{slug}")
async def cms_get(slug: str, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        p = con.execute("SELECT id,title,slug,content,updated_at,updated_by FROM cms_pages WHERE slug=?", (slug,)).fetchone()
        if p is None:
            return JSONResponse({"error": "not found"}, 404)
        return dict(p)
    finally:
        con.close()


@app.post("/api/cms/pages/{slug}")
async def cms_update(slug: str, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    con = get_rw()
    try:
        p = con.execute("SELECT id, content FROM cms_pages WHERE slug=?", (slug,)).fetchone()
        if p is None:
            return JSONResponse({"error": "not found"}, 404)
        content = body.get("content")
        if content is None:
            return JSONResponse({"error": "content required"}, 400)
        con.execute("UPDATE cms_pages SET content=?, updated_at=?, updated_by=? WHERE slug=?",
                    (content, now_iso(), staff.actor(), slug))
        audit(con, "cms_pages", slug, "content", p["content"], content)
        con.commit()
        return {"ok": True}
    finally:
        con.close()


# ===============================================
# Deliveries — route-sheet view over orders (delivery_date keyed)
# ===============================================
DELIVERY_TYPES_SQL = (
    "(order_type LIKE '%/ Delivery' OR order_type = 'Subscription / Standing Order' "
    f"OR {order_intake.LEGACY_HAND_DELIVERY_SQL}) "
    "AND lower(trim(coalesce(channel_suffix, ''))) NOT IN ('pu', 'pu-ha', 'wire out', 'wire out-ha')"
)
DELIVERY_DAY_SQL = "COALESCE(date(delivery_date), pos_date(delivery_date), pos_date(delivery_date_disp))"
DELIVERY_TOTAL_SQL = "COALESCE(CASE WHEN source != 'clone' THEN pos_cents(base_grand_total) END, pos_cents(grand_total))"
DELIVERY_STATUS_SQL = delivery_log.STATUS_SQL
# Use the same eligibility rules on Today and inside the bulk status write lock.
TODAY_ORDER_SQL = f"""coalesce(order_type,'') <> 'House Account / Late Fee'
    AND lower(trim({DELIVERY_STATUS_SQL})) NOT IN ('cancelled','canceled','void','voided')
    AND NOT EXISTS (SELECT 1 FROM order_removal_requests x WHERE x.entity_id=orders.entity_id AND x.state='pending')"""
DELIVERY_RECORDED_SQL = f"""{delivery_log.PAPER_LINK}
    OR EXISTS (SELECT 1 FROM delivery_log_proof p WHERE p.entity_id=orders.entity_id)
    OR EXISTS (SELECT 1 FROM delivery_assignments a WHERE a.entity_id=orders.entity_id AND a.outcome='delivered')"""
OPEN_DELIVERY_SQL = f"""({DELIVERY_TYPES_SQL})
    AND lower(trim(coalesce(channel_suffix,''))) NOT GLOB 'pu*'
    AND lower(trim(coalesce(channel_suffix,''))) NOT GLOB 'taken*'
    AND replace(replace(lower(coalesce(channel_suffix,'')), ' ', ''), '-', '') NOT LIKE 'wireout%'
    AND NOT EXISTS (SELECT 1 FROM wire_out_orders w WHERE w.entity_id=orders.entity_id)
    AND lower(trim({DELIVERY_STATUS_SQL})) NOT IN ('taken/delivered','taken','delivered','complete','completed')"""
DISPLAY_ORDER_STATUS_SQL = (
    f"CASE WHEN {delivery_log.PAPER_LINK} AND lower(trim({DELIVERY_STATUS_SQL})) "
    "NOT IN ('cancelled','canceled','void','voided') THEN 'Taken/Delivered' ELSE detail_status END"
)


@app.get("/api/reports/mileage")
async def report_mileage(request: Request):
    if denied := await guard(request):
        return denied
    return await run_in_threadpool(mileage_report, request.query_params)


def mileage_report(params):
    try:
        start, end = financials.date_bounds(params)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    location = branch_id()
    with closing(get_db()) as con:
        con.create_function("pos_date", 1, financials.date_text, deterministic=True)
        rows = [dict(row) for row in con.execute(f"""SELECT o.entity_id, o.increment_id,
            {DELIVERY_DAY_SQL} AS delivery_date, o.estimated_round_trip_miles,
            CASE WHEN p.id IS NOT NULL THEN p.actual_miles WHEN d.outcome='delivered' THEN d.actual_miles END AS actual_miles,
            CASE WHEN p.actual_miles IS NOT NULL OR p.id IS NULL AND d.outcome='delivered' AND d.actual_miles IS NOT NULL
                THEN a.name END AS reported_by
            FROM orders o LEFT JOIN delivery_assignments d USING (entity_id)
            LEFT JOIN delivery_log_paper p USING (entity_id)
            LEFT JOIN staff_accounts a ON a.id=coalesce(p.driver_id,d.driver_id)
            WHERE {DELIVERY_TYPES_SQL} AND NOT o.is_draft
            AND NOT {fsn_orders.rejected_order('o')}
            AND lower(trim({DELIVERY_STATUS_SQL})) NOT IN ('canceled','cancelled','void','voided')
            AND (? IS NULL OR coalesce(o.fulfillment_location_id,o.selling_location_id,1)=?)
            AND (? IS NULL OR {DELIVERY_DAY_SQL}>=?) AND (? IS NULL OR {DELIVERY_DAY_SQL}<=?)
            ORDER BY delivery_date DESC, o.entity_id DESC""", (location, location, start, start, end, end))]
    return financials.page_rows(rows, params)


def delivery_draft_column(con):
    # Older deployed archives predate the draft flag. Their orders are published.
    return "is_draft" if any(row["name"] == "is_draft" for row in con.execute("PRAGMA table_info(orders)")) else "0"


@app.get("/api/cod-orders")
async def outstanding_cod_orders(request: Request):
    if denied := await guard(request):
        return denied
    user=staff.CURRENT.get()
    if user.location is None:
        return JSONResponse({"error":"Select a selling location."},400)
    def load():
        with closing(get_db()) as con:
            records=[dict(row) for row in con.execute("""SELECT entity_id,increment_id,customer_name,delivery_date
                FROM orders WHERE payment_method='cod' AND source='clone' AND NOT is_draft
                AND coalesce(selling_location_id,1)=? ORDER BY delivery_date,entity_id""",(user.location,))]
            ledger=financials.OrderLedger(con,entity_ids=[row["entity_id"] for row in records])
            rows=[]
            for row in records:
                entry=ledger.entries.get(row["entity_id"])
                if not entry or not entry["included"] or entry["kind"]!="Invoice" or entry["house"] or entry.get("removed"):
                    continue
                if entry["due"] is None or entry["due"]>0:
                    rows.append({**row,"due_cents":entry["due"],"total_cents":entry["invoice_total"],
                                 "review":bool(entry["flags"] or entry["due"] is None)})
            return {"rows":rows,"total_cents":sum(row["due_cents"] or 0 for row in rows)}
    return await run_in_threadpool(load)


@app.get("/api/deliveries")
async def deliveries_day(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(delivery_schedule, request.query_params)


def delivery_schedule(p):
    date = (p.get("date") or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        return JSONResponse({"error": "date=YYYY-MM-DD required"}, 400)
    user = staff.CURRENT.get()
    counter_view = p.get("all") == "1" and (p.get("scope") == "sales" or not user.allows("dispatch"))
    fulfill = "" if p.get("all") == "1" else f" AND {DELIVERY_TYPES_SQL}"
    location = branch_id()
    location_sql = "coalesce(selling_location_id,1)" if counter_view else "coalesce(fulfillment_location_id,selling_location_id,1)"
    scope = f" AND {location_sql}=?" if location is not None else ""
    con = get_db()
    try:
        con.create_function("pos_date", 1, financials.date_text, deterministic=True)
        con.create_function("pos_cents", 1, financials.cents, deterministic=True)
        selectable = counter_view and user.allows("orders") and (LIVE_DEMO or not DEMO_MODE)
        selection_columns = f""", status AS stored_status, orders.detail_status AS stored_detail_status,
            coalesce((SELECT max(v.id) FROM order_versions v WHERE v.entity_id=orders.entity_id),0) AS status_version_id,
            ({TODAY_ORDER_SQL}) AS editable_order,
            ({DELIVERY_RECORDED_SQL}) AS delivery_recorded,
            ({OPEN_DELIVERY_SQL}) AS open_delivery,
            (SELECT r.location FROM dispatch_items i JOIN dispatch_routes r ON r.id=i.route
             WHERE i.entity_id=orders.entity_id AND NOT i.done) AS route_location""" if selectable else ""
        rows = [dict(r) for r in con.execute(
            f"""SELECT entity_id, increment_id, channel_suffix, {DELIVERY_DAY_SQL} AS delivery_date,
                      pickup_time, orders.delivery_date AS scheduled_delivery,
                      customer_name, customer_email, shipping_name, recipient_text, recipient_lines, recipient_email,
                      shipping_addr_raw, shipping_information, coalesce(fulfillment_location_id,selling_location_id,1) AS fulfillment_location_id,
                      (SELECT name FROM locations WHERE id=coalesce(orders.fulfillment_location_id,orders.selling_location_id,1)) AS fulfillment_location_name,
                      coalesce(selling_location_id,1) AS selling_location_id, delivery_instructions,
                      coalesce((SELECT driver_id FROM delivery_log_paper p WHERE p.entity_id=orders.entity_id),
                          (SELECT driver_id FROM delivery_assignments d WHERE d.entity_id=orders.entity_id),
                          (SELECT r.driver FROM dispatch_items i JOIN dispatch_routes r ON r.id=i.route
                           WHERE i.entity_id=orders.entity_id AND NOT i.done)) AS driver_id,
                      delivery_status,
                      CASE WHEN {delivery_log.PAPER_LINK}
                          AND lower(trim({DELIVERY_STATUS_SQL})) NOT IN ('cancelled','canceled','void','voided')
                          THEN 'Taken/Delivered' ELSE {DELIVERY_STATUS_SQL} END AS detail_status, employee, designer,
                      {order_intake.EFFECTIVE_TYPE_SQL} AS order_type, {DELIVERY_TOTAL_SQL} AS total_cents, payment_method_print, total_paid,
                      card_message, source, {delivery_draft_column(con)} AS is_draft, {order_ticket.PRINTED_SQL} AS ticket_is_printed
                      {selection_columns}
               FROM orders
               WHERE {delivery_log.DAY_KEY_SQL} IN (?, '') AND {DELIVERY_DAY_SQL} = ?{fulfill}{scope}
                 AND entity_id NOT IN (SELECT entity_id FROM refunded_order_removals)
                 AND NOT {fsn_orders.rejected_order()}
               ORDER BY entity_id""", (date, date, location) if scope else (date, date))]
        origins = {loc: directions_origin(con, loc) for loc in {row["fulfillment_location_id"] for row in rows}}
        origin = directions_origin(con, location) if location else None
    finally:
        con.close()
    out = []
    total_cents = 0
    for r in rows:
        if selectable:
            order_status = r["stored_detail_status"] or r["stored_status"] or ""
            add_status_revision(r)
            route = r.pop("route_location")
            open_delivery = r.pop("open_delivery")
            if not r.pop("editable_order") or r["is_draft"] or not user.allows("orders", r["selling_location_id"]):
                r.pop("status_revision")
            else:
                # A paper log can show a completed delivery independently of the editable order status.
                r["order_status"] = order_status
                r["can_complete"] = route is None or user.allows("dispatch", route)
                r["can_mark_delivered"] = bool(open_delivery and r["can_complete"] and not r["delivery_recorded"])
        amount = r.pop("total_cents")
        destination = (r["shipping_addr_raw"] or "").strip() or None
        addr = {"street": destination} if destination else {}
        identity = print_contacts.identity_lines(r, "recipient")
        recipient_name = "\n".join(identity) or None
        display_address = "\n".join(print_contacts.postal_lines(destination)) or None
        phone = None
        if r["recipient_text"]:
            m = re.search(r"\(?(\d{3})\)?[-. ]?(\d{3})[-. ]?(\d{4})", r["recipient_text"])
            if m:
                phone = f"({m.group(1)}) {m.group(2)}-{m.group(3)}"
        if not staff.CURRENT.get().allows("orders", r["selling_location_id"]):
            for field in ("customer_email", "payment_method_print", "total_paid", "card_message"):
                r.pop(field, None)
            amount = None
        total_cents += amount or 0
        for field in ("recipient_lines", "recipient_email"):
            r.pop(field, None)
        out.append({**r, "grand_total": amount / 100 if amount is not None else None,
                    "address": addr, "display_address": display_address, "recipient_name": recipient_name,
                    "phone": phone, "directions_origin": origins[r["fulfillment_location_id"]], "directions_destination": destination})
    return {"date": date, "count": len(out),
            "total": total_cents / 100,
            "rows": out, "directions_origin": origin}


@app.get("/api/deliveries/summary")
async def deliveries_month(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    return await run_in_threadpool(delivery_month_summary, request.query_params)


def delivery_month_summary(p):
    year = (p.get("year") or "").strip()
    month = (p.get("month") or "").strip()
    if not re.match(r"^\d{4}$", year or "") or not re.match(r"^\d{1,2}$", month or ""):
        return JSONResponse({"error": "year and month required"}, 400)
    location = branch_id()
    scope = " AND coalesce(fulfillment_location_id,selling_location_id,1)=?" if location is not None else ""
    period = f"{year}-{int(month):02d}"
    show_amounts = staff.CURRENT.get().admin
    con = get_db()
    try:
        con.create_function("pos_date", 1, financials.date_text, deterministic=True)
        con.create_function("pos_cents", 1, financials.cents, deterministic=True)
        days = [dict(r) for r in con.execute(
            f"""SELECT {DELIVERY_DAY_SQL} d, COUNT(*) n, CASE WHEN ? THEN SUM({DELIVERY_TOTAL_SQL}) / 100.0 END total
               FROM orders
               WHERE ({delivery_log.DAY_KEY_SQL} BETWEEN ? AND ? OR {delivery_log.DAY_KEY_SQL} = '')
                 AND {DELIVERY_TYPES_SQL}{scope}
                 AND NOT {delivery_draft_column(con)}
                 AND NOT {fsn_orders.rejected_order()}
                 AND lower({DELIVERY_STATUS_SQL}) NOT LIKE '%cancel%'
                 AND lower({DELIVERY_STATUS_SQL}) NOT LIKE '%void%'
                 AND substr({DELIVERY_DAY_SQL}, 1, 7) = ?
               GROUP BY 1 ORDER BY 1""", (show_amounts, period + "-01", period + "-31",
                                            *((location,) if scope else ()), period))]
    finally:
        con.close()
    return {"year": year, "month": int(month), "days": days}


# --- occasion reminders (event ids mapped from the crawl correlation) ---
EVENT_NAMES = order_intake.EVENT_NAMES


@app.get("/api/reports/occasion-reminders")
async def report_occasion_reminders(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    p = request.query_params
    days = 30
    try:
        days = min(365, max(1, int(p.get("days", 30))))
    except ValueError:
        pass
    con = get_db()
    try:
        rows = [dict(r) for r in con.execute(
            """SELECT entity_id, increment_id, customer_name, delivery_date,
                      event, event_reminder_status, event_reminder_email_sent,
                      event_reminder_sms_status, event_reminder_sms_send_date,
                      detail_status, grand_total
               FROM orders
               WHERE event_reminder_status = 1
                 AND entity_id NOT IN (SELECT entity_id FROM refunded_order_removals)
                 AND delivery_date IS NOT NULL
                 AND date(delivery_date) >= date('now', ?)
                 AND date(delivery_date) <= date('now', ?)
               ORDER BY date(delivery_date)""",
            (f"-{days} days", f"+{days} days"))]
    finally:
        con.close()
    for r in rows:
        r["occasion_name"] = EVENT_NAMES.get(r["event"] if isinstance(r["event"], int) else
                                             int(r["event"]) if str(r["event"]).isdigit() else None,
                                             f"event {r['event']}")
        r["delivery_date"] = (r["delivery_date"] or "")[:10]
    return {"rows": rows, "days": days}


# ===============================================
# Proposals — live-capture pipeline (REST V1 mirror)
# ===============================================
PROPOSAL_STATUS_NAMES = {
    0: "Draft", 1: "Send Estimate", 100: "Confirmed", 101: "Schedule Consultation",
    102: "Proposal Sent", 110: "Completed", 200: "Cancelled",
}  # mapping inferred from the SPA's active-pipeline filter order


@app.get("/api/proposals")
async def api_proposals(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    p = request.query_params
    con = get_db()
    try:
        types = proposal_contracts.templates(con)
        if not proposal_contracts.table_exists(con, "proposals"):
            return {"total": 0, "rows": [], "status_names": PROPOSAL_STATUS_NAMES,
                    "type_names": {key: template["name"] for key, template in types.items()}}
        sql = ("SELECT entity_id, title, type, status, payment_status, location_name, "
               "event_date, person_firstname, person_lastname, grand_total, total_paid_amount, "
               "tax_percentage, tax_amount, subtotal, captured_at FROM proposals WHERE 1=1")
        args = []
        if branch_id() is not None:
            sql += " AND coalesce(location_id,1)=?"
            args.append(branch_id())
        if p.get("status"):
            try:
                args.append(int(p["status"]))
            except ValueError:
                return JSONResponse({"error": "Choose a valid proposal status."}, 400)
            sql += " AND status = ?"
        if p.get("type"):
            sql += " AND type = ?"
            args.append(p["type"])
        if p.get("q"):
            like = f"%{p['q']}%"
            sql += " AND (title LIKE ? OR person_firstname LIKE ? OR person_lastname LIKE ? OR location_name LIKE ?)"
            args += [like, like, like, like]
        sql += " ORDER BY CASE WHEN source='clone' THEN 0 ELSE 1 END, ABS(entity_id) DESC"
        rows = [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()
    for r in rows:
        r["status_name"] = PROPOSAL_STATUS_NAMES.get(r["status"], f"status {r['status']}")
    return {"total": len(rows), "rows": rows, "status_names": PROPOSAL_STATUS_NAMES,
            "type_names": {key: template["name"] for key, template in types.items()}}


def proposal_customer(profile, fallback_name=""):
    return {"name": profile.get("name") or fallback_name, "company": profile.get("company"), "email": profile.get("email"),
            "phone": profile.get("phone"), "address": customer_address(profile)}


def proposal_contract(con, row):
    snapshot = proposal_contracts.saved_contract(con, row["entity_id"])
    if snapshot is not None and "company" in (snapshot.get("customer") or {}):
        return snapshot
    profile = con.execute("SELECT * FROM customers WHERE customer_id=?", (row["primary_customer_id"],)).fetchone()
    if snapshot is not None:
        customer = snapshot.get("customer") or {}
        return {**snapshot, "customer": {**customer, "company": profile["company"] if profile else None}}
    templates = proposal_contracts.templates(con)
    template = templates.get(row["type"], templates["event"])
    name = " ".join(part for part in (row["person_firstname"], row["person_lastname"]) if part)
    return {**template, **proposal_contracts.contract_terms({}, {}),
            "customer": proposal_customer(dict(profile) if profile else {}, name)}


@app.get("/api/proposal-components")
async def proposal_component_list(request: Request):
    if denied := await guard(request):
        return denied
    with closing(get_db()) as con:
        data = proposal_components.catalog(con)
        return {**data, "revision": proposal_components.revision(data),
                "can_administer": staff.CURRENT.get().admin,
                "shop": read_settings(con, branding=True).get("shop_name") or "Flower Shop POS"}


@app.post("/api/proposal-components")
async def proposal_component_manage(request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, STANDARD_JSON_LIMIT)
    # Only individual component changes are delegated to event staff.
    if not staff.CURRENT.get().admin and body.get("action") not in ("add", "edit", "remove"):
        return JSONResponse({"error": "This catalog action requires an administrator."}, 403)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        data = proposal_components.catalog(con)
        old = proposal_components.revision(data)
        if body.get("revision") != old:
            return JSONResponse({"error": "Catalog changed. Reopen Flowers/Supplies and review again."}, 409)
        try:
            preview = proposal_components.change(data, body)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        if preview is not None:
            return preview
        new = proposal_components.revision(data)
        if old != new:
            con.execute(proposal_components.CATALOG)
            con.execute("INSERT INTO proposal_components VALUES (1,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                        (proposal_components.encode(data),))
            target = data["components"][-1]["id"] if body["action"] == "add" else body.get("id") or 1
            audit(con, "proposal_components", target, body["action"], old, new)
        return {"ok": True, "revision": new}


@app.get("/api/proposal-templates")
async def api_proposal_templates(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_db()) as con:
        return {"templates": proposal_contracts.templates(con), "layouts": proposal_contracts.LAYOUTS}


@app.post("/api/proposal-templates")
async def api_save_proposal_template(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    try:
        template = proposal_contracts.validate_template(body)
        existing_key = body.get("type")
        key = existing_key or proposal_contracts.template_key(template["name"])
        if not isinstance(key, str):
            raise ValueError("Choose an event type.")
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        old = proposal_contracts.templates(con).get(key)
        if existing_key and old is None:
            return JSONResponse({"error": "Event type not found."}, 404)
        if not existing_key and old is not None:
            return JSONResponse({"error": "An event type with that name already exists."}, 409)
        proposal_contracts.save_template(con, key, template)
        audit(con, "proposal_templates", key, "template", jdump(old), jdump(template))
    return {"ok": True, "type": key}


@app.post("/api/proposals")
async def api_create_proposal(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    if branch_id() is None:
        return JSONResponse({"error": "Select a location."}, 400)
    p = proposal_contracts
    with closing(get_rw()) as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            event_type = body.get("type")
            template = p.templates(con).get(event_type) if isinstance(event_type, str) else None
            if template is None:
                raise ValueError("Choose an event type.")
            title = p.text(body.get("title"), "Proposal title", 160, required=True)
            venue = p.text(body.get("location_name"), "Event venue", 240)
            details = p.text(body.get("instructions"), "Event details", 4000)
            notes = p.text(body.get("notes"), "Notes", 4000)
            venue_details = p.venue_details(body.get("venue", {}))
            customer_role = p.text(body.get("customer_role"), "Customer role", 80)
            if body.get("empty_sections", False) not in (True, False):
                raise ValueError("Invalid category preference.")
            date = p.date_value(body.get("event_date"))
            terms = p.contract_terms(body, template)
            if "deposit" in body:
                terms["deposit"] = p.deposit_terms(body["deposit"])
            settings = read_settings(con, location=branch_id())
            rate = order_pricing.rate(settings.get("tax_rate", CHECKOUT_SETTINGS["tax_rate"][0]), "Proposal tax rate")
            customer_id, new_customer = body.get("customer_id"), body.get("new_customer")
            if bool(customer_id) == bool(new_customer):
                raise ValueError("Select an existing customer or enter a new one.")
            if customer_id:
                try:
                    cid = int(customer_id)
                except (TypeError, ValueError):
                    raise ValueError("Select an existing customer.") from None
                cid = customer_accounts.links(con).get(cid, cid)
                profile = con.execute("SELECT * FROM customers WHERE customer_id=?", (cid,)).fetchone()
                if not profile:
                    return JSONResponse({"error": "Customer profile not found."}, 404)
                profile = dict(profile)
                if "customer_details" in body:
                    detail = body["customer_details"]
                    keys = ("name", "email", "phone", "street", "address2", "city", "state", "zip", "company", "country", "notes")
                    if not isinstance(detail, dict) or set(detail) - set(keys):
                        raise ValueError("Enter valid customer contact details.")
                    fields = {key: p.text(detail.get(key), key.replace("_", " ").title(), 254, required=key == "name")
                              for key in keys}
                    if fields["email"]:
                        smtp_relay.validate_address(fields["email"], "Customer email address")
                    fields["street"] = "\n".join(part for part in (fields["street"], fields.pop("address2")) if part)
                    profile = {**profile, **fields, "billing_raw": None}
            else:
                if not isinstance(new_customer, dict):
                    raise ValueError("Enter the new customer's contact details.")
                profile = {key: p.text(new_customer.get(key), key.replace("_", " ").title(), 254, required=key == "name")
                           for key in ("name", "email", "phone", "street", "city", "state", "zip", "company", "country", "address2", "notes")}
                if profile["address2"]:
                    profile["street"] = "\n".join(part for part in (profile["street"], profile["address2"]) if part)
                if profile["email"]:
                    smtp_relay.validate_address(profile["email"], "Customer email address")
                cid = create_customer_record(con, profile)
            name = (profile.get("name") or "").split(maxsplit=1)
        except (ValueError, DecimalException) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        con.execute(p.SCHEMA.read_text())
        pid = con.execute("SELECT MIN(0,COALESCE(MIN(entity_id),0))-1 FROM proposals").fetchone()[0]
        con.execute("""INSERT INTO proposals (entity_id,type,status,payment_status,title,instructions,notes,tax_percentage,
                       labor,floral_markup,supply_markup,subtotal,tax_amount,grand_total,total_paid_amount,
                       base_currency_code,primary_customer_id,location_name,event_date,person_firstname,person_lastname,
                       source,captured_at,location_id) VALUES (?,?,0,0,?,?,?,?,0,1,1,0,0,0,0,'USD',?,?,?,?,?,'clone',?,?)""",
                    (pid, event_type, title, details, notes, float(rate), cid, venue, date, name[0] if name else "",
                     name[1] if len(name) > 1 else "", now_iso(), branch_id()))
        p.save_contract(con, pid, {**template, **terms, "customer": {**proposal_customer(profile), "role": customer_role, "notes": profile.get("notes", "")}, "venue": venue_details})
        db_schema.ensure_proposal_items(con)
        sections = (["Bridal Flowers", "Bridal Party", "Boutonnieres", "Corsages", "Ceremony", "Reception", "Other", "Delivery/Setup"]
                    if event_type == "wedding" else ([] if body.get("empty_sections") else [template["section"]]))
        for index, section in enumerate(sections, 1):
            con.execute("INSERT INTO proposal_sections(proposal_id,name,sort,source,created_at) VALUES (?,?,?,'clone',?)",
                        (pid, section, index, now_iso()))
        audit(con, "proposals", pid, "create", None, title)
        audit(con, "customers", cid, "proposal", None, pid)
        con.commit()
    return {"ok": True, "entity_id": pid}


@app.get("/api/proposal/{pid}")
async def api_proposal_detail(pid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        con.execute("BEGIN")
        if not proposal_contracts.table_exists(con, "proposals"):
            return JSONResponse({"error": "Proposal not found."}, 404)
        r = con.execute("SELECT * FROM proposals WHERE entity_id=?", (pid,)).fetchone()
        if r is None:
            return JSONResponse({"error": "not found"}, 404)
        out = dict(r)
        out["contract"] = proposal_contract(con, r)
        if editor := proposal_contracts.fee_editor(r, out["contract"]):
            out["fee_editor"] = editor
        if staff.CURRENT.get().admin:
            review = proposal_contracts.pricing_review(con, r, out["contract"])
            if review:
                out["pricing_review"] = review
        out["images"] = proposal_images.list_images(con, pid)
    finally:
        con.close()
    out["status_name"] = PROPOSAL_STATUS_NAMES.get(r["status"], f"status {r['status']}")
    out["status_names"] = PROPOSAL_STATUS_NAMES
    return out


proposal_images.bind_routes(app, sys.modules[__name__])


@app.get("/print/proposal/{pid}/{variant}")
async def print_proposal_contract(pid: int, variant: str, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    if variant not in proposal_contracts.PRINT_FORMATS:
        return JSONResponse({"error": "Proposal print format not found."}, 404)
    with closing(get_db()) as con:
        con.execute("BEGIN")
        if not proposal_contracts.table_exists(con, "proposals"):
            return JSONResponse({"error": "Proposal not found."}, 404)
        row = con.execute("SELECT * FROM proposals WHERE entity_id=?", (pid,)).fetchone()
        if row is None:
            return JSONResponse({"error": "Proposal not found."}, 404)
        sections, items = read_proposal_items(con, pid)
        proposal = dict(row)
        contract = proposal_contract(con, row)
        settings = read_settings(con, branding=True, location=row["location_id"] or 1)
        images = (proposal_images.list_images(con, pid, client=variant == "contract")
                  if variant in {"contract", "worksheet"} else ())
        html = (proposal_contracts.render(proposal, contract, sections, items, settings, images=images)
                if variant == "contract" else
                proposal_contracts.render_staff_copy(proposal, contract, sections, items, settings, variant, images=images))
        download = variant == "contract" and request.query_params.get("format") == "pdf"
        if download:
            html = print_documents.proposal_pdf_source(con, pid, html)
    if download:
        return await run_in_threadpool(customer_document_response, html, f"proposal-{pid}.pdf", True)
    return HTMLResponse(html, headers={"Cache-Control": "private, no-store"})


# --- live-reference lookups (delivery charges, POS users, shortcuts, campaigns) ---
@app.get("/api/delivery-charges/lookup")
async def delivery_charge_lookup(request: Request, zip: str = ""):
    redir = await guard(request)
    if redir:
        return redir
    zc = (zip or "").strip()
    if not re.match(r"^\d{5}$", zc):
        return JSONResponse({"error": "zip=XXXXX required"}, 400)
    con = get_db()
    try:
        r = con.execute("SELECT dest_zip, price, cost, tax_rate FROM delivery_charge_zip "
                        "WHERE dest_zip = ? AND status = '1'", (zc,)).fetchone()
    finally:
        con.close()
    if r is None:
        return {"found": False, "zip": zc}
    return {"found": True, "zip": r["dest_zip"], "price": money(r["price"]),
            "cost": money(r["cost"]), "tax_rate": r["tax_rate"]}


@app.get("/api/pos-users")
async def pos_users_list(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT entity_id, name, email, telephone, is_driver_only, status, source "
            "FROM pos_users ORDER BY name COLLATE NOCASE")]
    finally:
        con.close()
    return {"total": len(rows), "rows": rows}


@app.get("/api/payment-types")
async def payment_type_choices(request: Request):
    if denied := await guard(request):
        return denied
    with closing(get_db()) as db:
        choices = payment_types.choices(db)
    # Other screens can still record external payments. Scope this to Take Order.
    if cardpointe_pos_sandbox_enabled():
        choices["order_card_mode"] = "sandbox"
        choices['order_card_allow_external'] = True
    elif cardpointe_pos_production_enabled() or cardpointe_production_enabled():
        choices["order_card_mode"] = "production"
        choices['order_card_allow_external'] = (cardpointe_pos_production_enabled()
            or cardpointe_activation_status()['allow_external'])
    return choices


def admin_payment_types(db):
    result = payment_types.choices(db, include_inactive=True)
    existing = {row["code"] for row in result["rows"]}
    historical, _ = payment_type_report.historical_types(db, None)
    result["suggested"] = sorted({name for code, name in historical
                                  if code.startswith("custom-") and code not in existing
                                  and not payment_type_report.is_archived_adjustment(name)}, key=str.casefold)
    return result


@app.get("/api/settings/payment-types")
async def list_payment_types(request: Request):
    if denied := await guard(request):
        return denied
    with closing(get_db()) as db:
        return admin_payment_types(db)


@app.post("/api/settings/payment-types")
async def add_payment_type(request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 2048)
    try:
        with closing(get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            code, name = payment_types.add(db, body.get("name"))
            audit(db, "payment_types", code, "name", None, name)
            return admin_payment_types(db)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)


@app.put("/api/settings/payment-types/{code}")
async def update_payment_type(code: str, request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 2048)
    try:
        with closing(get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            active = body.get("active")
            previous = payment_types.set_active(db, code, active)
            if previous != active:
                audit(db, "payment_types", code, "active", previous, active)
            return admin_payment_types(db)
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, 404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)


@app.get("/api/order-designers")
async def order_designer_choices(request: Request):
    if denied := await guard(request):
        return denied
    with closing(get_db()) as con:
        return order_designers.list_choices(con)


@app.get("/api/order-taker")
async def order_taker(request: Request):
    if denied := await guard(request):
        return denied
    user = staff.CURRENT.get()
    if user.location is None:
        return JSONResponse({"error": "Select a selling location."}, 400)
    with closing(get_db()) as con:
        return order_intake.taker_choices(con, user)


@app.get("/api/settings/terminal-printers")
async def terminal_printer_list(request: Request):
    if denied := await guard(request):
        return denied
    with closing(get_rw()) as con, con:
        return terminal_print_profiles.list_profiles(con)


@app.post("/api/settings/terminal-printers")
async def terminal_printer_create(request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 2048)
    try:
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            profile = terminal_print_profiles.create(con, body.get("name"))
            audit(con, "terminal_print_profiles", profile["terminal_id"], "create", None, profile["name"])
            return profile
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)


@app.put("/api/settings/terminal-printers/{terminal_id}")
async def terminal_printer_update(terminal_id: str, request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 8192)
    if set(body) - {"name", "mode", "printers"}:
        return JSONResponse({"error": "Unsupported terminal setting."}, 400)
    try:
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            previous = terminal_print_profiles.get(con, terminal_id)
            if previous is None:
                return JSONResponse({"error": "Terminal not found."}, 404)
            if "name" in body:
                terminal_print_profiles.rename(con, terminal_id, body["name"])
            current = terminal_print_profiles.update(con, terminal_id,
                mode=body.get("mode", previous["mode"]), printers=body.get("printers", previous["printers"]))
            if current["mode"] == "standard":
                terminal_print_queue.cancel(con, terminal_id)
            for field in ("name", "mode", "printers"):
                if current[field] != previous[field]:
                    audit(con, "terminal_print_profiles", terminal_id, field,
                          json.dumps(previous[field]), json.dumps(current[field]))
            return current
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)


@app.post("/api/settings/order-designers")
async def add_order_designer(request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 2048)
    try:
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            designer_id, name = order_designers.save(con, body.get("name"))
            audit(con, "order_designers", designer_id, "name", None, name)
            return order_designers.list_choices(con)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)


@app.put("/api/settings/order-designers/default")
async def set_default_order_designer(request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 2048)
    if "designer_id" not in body:
        return JSONResponse({"error": "Choose a designer or No default."}, 400)
    designer_id = body["designer_id"]
    try:
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            previous = order_designers.set_default(con, designer_id)
            if previous != designer_id:
                audit(con, "order_designers", "default", "designer_id", previous, designer_id)
            return order_designers.list_choices(con)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)


@app.put("/api/settings/order-designers/{designer_id}")
async def rename_order_designer(designer_id: int, request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 2048)
    try:
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            existing = order_designers.get(con, designer_id)
            if existing is None:
                return JSONResponse({"error": "Designer not found."}, 404)
            _, name = order_designers.save(con, body.get("name"), designer_id)
            if existing["name"] != name:
                audit(con, "order_designers", designer_id, "name", existing["name"], name)
            return order_designers.list_choices(con)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)


@app.delete("/api/settings/order-designers/{designer_id}")
async def remove_order_designer(designer_id: int, request: Request):
    if denied := await guard(request):
        return denied
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        existing = order_designers.get(con, designer_id)
        if existing is None:
            return JSONResponse({"error": "Designer not found."}, 404)
        con.execute("DELETE FROM order_designers WHERE id=?", (designer_id,))
        audit(con, "order_designers", designer_id, "name", existing["name"], None)
        if existing["is_default"]:
            audit(con, "order_designers", "default", "designer_id", designer_id, None)
        return order_designers.list_choices(con)


@app.get("/api/shortcuts")
async def shortcuts_all(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        messages = [dict(r) for r in con.execute(
            "SELECT entity_id, message FROM shortcut_messages WHERE status = 1 ORDER BY message COLLATE NOCASE"
        )] if "shortcut_messages" in tables else []
        products = [dict(r) for r in con.execute(
            "SELECT entity_id, description, product_category FROM shortcut_products WHERE status = 1 ORDER BY description COLLATE NOCASE"
        )] if "shortcut_products" in tables else []
        addresses = address_shortcuts.list_active(con)
    finally:
        con.close()
    occasions = list(order_intake.OCCASION_CHOICES)
    return {"messages": messages, "products": products, "addresses": addresses, "occasions": occasions}


@app.post("/api/settings/address-shortcuts")
async def create_address_shortcut(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    try:
        body = await json_object(request, STANDARD_JSON_LIMIT)
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            shortcut = address_shortcuts.add(con, body)
            audit(con, "shortcut_addresses", shortcut["entity_id"], "create", None, jdump(shortcut))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    return {"ok": True, "shortcut": shortcut}


@app.put("/api/settings/address-shortcuts/{shortcut_id}")
async def edit_address_shortcut(shortcut_id: int, request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, 4096)
    try:
        with closing(get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            before = address_shortcuts.get(con, shortcut_id)
            if before is None:
                return JSONResponse({"error": "Address shortcut not found."}, 404)
            after = address_shortcuts.update(con, shortcut_id, body)
            audit(con, "shortcut_addresses", shortcut_id, "update", jdump(dict(before)), jdump(after))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    return {"ok": True, "shortcut": after}


@app.delete("/api/settings/address-shortcuts/{shortcut_id}")
async def remove_address_shortcut(shortcut_id: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        shortcut = address_shortcuts.remove(con, shortcut_id)
        if shortcut is None:
            return JSONResponse({"error": "Address shortcut not found."}, 404)
        audit(con, "shortcut_addresses", shortcut_id, "remove", jdump(shortcut), None)
    return {"ok": True}


@app.get("/api/email-campaigns")
async def email_campaigns_list(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT entity_id, name, status, subject, emails_sent, captured_at "
            "FROM email_campaigns ORDER BY entity_id")]
    finally:
        con.close()
    return {"total": len(rows), "rows": rows}


@app.get("/api/delivery-charges")
async def delivery_charges_list(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        zc = [dict(r) for r in con.execute(
            "SELECT dest_zip, price, cost, tax_rate, condition_name, condition_value, zone "
            "FROM delivery_charge_zip WHERE status = '1' ORDER BY CAST(dest_zip AS INTEGER)")]
        dist = [dict(r) for r in con.execute(
            "SELECT dest_country_id, dest_region_id, charge_type FROM delivery_charge_distance")]
    finally:
        con.close()
    return {"zip": zc, "distance": dist}


# ===============================================
# Standing Orders — recurring-order scheduler (clone-side)
# ===============================================
if __package__:
    from . import standing
else:
    import standing


def standing_orders_present(con):
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='standing_orders'").fetchone()


def standing_board(db, *, alerts_only=False):
    loc = branch_id()
    shops = {r[0]: r[1] for r in db.execute("SELECT id,name FROM locations")}
    days, settings, rows, upcoming = {}, {}, [], []
    if standing_orders_present(db):
        for raw in db.execute("""SELECT * FROM standing_orders WHERE status != 'deleted'
            AND (? IS NULL OR coalesce(location_id,1)=?) ORDER BY next_date,id""", (loc, loc)):
            r = standing.unpack(raw)
            store = r.get("location_id") or 1
            if store not in days:
                days[store] = standing.today(db, store)
            today = days[store]
            r["store"] = shops.get(store, "")
            r["today"] = str(today)
            r["display_status"] = standing.state(r, today)
            try:
                entries = standing.calendar_rows(r, today, today + timedelta(days=1 if alerts_only else 31))
            except (ValueError, OverflowError):
                r["display_status"] = "needs review"
                entries = []
            if not alerts_only:
                if store not in settings:
                    settings[store] = read_settings(db, location=store)
                try:
                    r["estimate"] = str(checkout_price(standing.draft(r), settings[store], db).total)
                except ValueError:
                    r["estimate"] = None
            for entry in entries:
                entry["store"] = r["store"]
                if entry["order"]:
                    entry["total"] = r["activity"][entry["date"]].get("total")
                upcoming.append(entry)
            rows.append(r)
    upcoming.sort(key=lambda item: (item["date"], item["customer_name"] or ""))
    alerts = [e for e in upcoming if e["phase"] and not e["acknowledged"]]
    if alerts_only:
        return {"rows": [e for e in upcoming if e["actionable"]], "alerts": alerts}
    refs = standing.references(db, loc) if staff.authorized(staff.CURRENT.get(), "orders") else []
    successors = {(src["kind"], src["id"]): r["id"] for r in rows if (src := r.get("restart_source"))}
    for r in rows:
        r["restarted_as"] = successors.get(("schedule", r["id"]))
    for ref in refs:
        ref["restarted_as"] = successors.get(("ticket", ref["entity_id"]))
        ref["today"] = str(standing.today(db, ref["location_id"]))
        ref["store"] = shops.get(ref["location_id"], "")
    return dict(rows=rows, total=len(rows), upcoming=upcoming, alerts=alerts, references=refs)


@app.get("/api/standing-orders")
async def standing_orders_list(request: Request):
    if denied := await guard(request):
        return denied
    with closing(get_db()) as db:
        return JSONResponse(standing_board(db), headers={"Cache-Control": "private, no-store"})


@app.get("/api/standing-orders/due")
async def standing_orders_due(request: Request):
    if denied := await guard(request):
        return denied
    with closing(get_db()) as db:
        data = standing_board(db, alerts_only=True)
        return JSONResponse(dict(data, total=len(data["rows"])), headers={"Cache-Control": "private, no-store"})


def standing_values(db, body, old=None):
    values = standing.clean(body, old)
    cid = values["customer_id"]
    if cid is not None and (type(cid) is not int or not db.execute(
            "SELECT 1 FROM customers WHERE customer_id=?", (cid,)).fetchone()):
        raise ValueError("Choose an existing customer.")
    return values


def standing_restart_values(db, body):
    # The caller holds the write lock through insertion so two terminals cannot
    # restart the same historical record independently.
    if not staff.CURRENT.get().admin:
        return JSONResponse({"error": "Only administrators can restart standing orders."}, 403)
    source = body["restart"]
    if not isinstance(source, dict) or type(source.get("id")) is not int:
        raise ValueError("Choose an ended standing order.")
    kind, sid = source.get("kind"), source["id"]
    loc = branch_id()
    today = standing.today(db, loc)
    start = standing.day(body.get("next_date"))
    if start < today:
        raise ValueError("Choose today or a later restart date.")
    old = None
    if kind == "schedule":
        old = standing_record(db, sid)
        if not old:
            return JSONResponse({"error": "Standing order not found."}, 404)
        if standing.state(old, today) != "ended" or source.get("revision") != old["revision"]:
            return JSONResponse({"error": "Refresh and choose an ended schedule."}, 409)
        if any(key >= str(start) and event.get("result") for key, event in old["activity"].items()):
            raise ValueError("Start after the last processed or skipped occurrence.")
        old = dict(old, anchor_day=None)
    elif kind == "ticket":
        if not staff.authorized(staff.CURRENT.get(), "orders"):
            return JSONResponse({"error": "Order access required."}, 403)
        ref = next((r for r in standing.references(db, loc) if r["entity_id"] == sid), None)
        if not ref:
            return JSONResponse({"error": "Historical standing order not found."}, 404)
        body = dict(body, original=ref["increment_id"], frequency=body.get("frequency"))
    else:
        raise ValueError("Choose an ended standing order.")
    link = dict(kind=kind, id=sid)
    for row in db.execute("""SELECT schedule_config FROM standing_orders
            WHERE status!='deleted' AND coalesce(location_id,1)=?""", (loc,)):
        if json.loads(row[0] or "{}").get("restart_source") == link:
            return JSONResponse({"error": "Already restarted. Refresh and use the newer schedule."}, 409)
    values = standing_values(db, dict(body, status="active", end_date=body.get("end_date")), old)
    config = json.loads(values["schedule_config"])
    config["restart_source"] = link
    values["schedule_config"] = json.dumps(config)
    return values


@app.post("/api/standing-orders")
async def standing_orders_create(request: Request):
    if denied := await guard(request):
        return denied
    if branch_id() is None:
        return JSONResponse({"error": "Select a location."}, 400)
    body = await json_object(request, STANDARD_JSON_LIMIT)
    with closing(get_rw()) as db, db:
        try:
            if "restart" in body:
                db.execute("BEGIN IMMEDIATE")
                values = standing_restart_values(db, body)
                if isinstance(values, JSONResponse):
                    return values
            else:
                values = standing_values(db, body)
        except (ValueError, DecimalException, OverflowError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        values.update(source="clone", created_at=now_iso(), location_id=branch_id())
        columns = ",".join(values)
        params = ",".join("?" for _ in values)
        sid = db.execute(f"INSERT INTO standing_orders({columns}) VALUES ({params})", tuple(values.values())).lastrowid
        audit(db, "standing_orders", sid, "restart" if "restart" in body else "schedule", None, json.dumps(values))
        return {"ok": True, "id": sid}


def standing_record(db, sid):
    loc = branch_id()
    row = db.execute("""SELECT * FROM standing_orders WHERE id=? AND status!='deleted'
                        AND (? IS NULL OR coalesce(location_id,1)=?)""", (sid, loc, loc)).fetchone()
    return standing.unpack(row) if row else None


def acknowledge_standing(db, r, body):
    today = standing.today(db, r.get("location_id") or 1)
    key, phase = body.get("date"), body.get("phase")
    entries = standing.calendar_rows(r, today, today + timedelta(days=1))
    if phase not in ("today", "tomorrow") or not any(e["date"] == key and e["phase"] == phase for e in entries):
        return JSONResponse({"error": "That reminder has changed. Refresh the list."}, 409)
    event = r["activity"].setdefault(key, {})
    if not event.get(phase):
        event[phase] = {"by": staff.CURRENT.get().name, "at": now_iso()}
        db.execute("UPDATE standing_orders SET schedule_activity=? WHERE id=?", (json.dumps(r["activity"]), r["id"]))
        audit(db, "standing_orders", r["id"], "acknowledge", None, f"{key} {phase}")
    return {"ok": True}


@app.post("/api/standing-orders/{sid}")
async def standing_orders_update(sid: int, request: Request):
    if denied := await guard(request):
        return denied
    body = await json_object(request, STANDARD_JSON_LIMIT)
    with closing(get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        r = standing_record(db, sid)
        if not r:
            return JSONResponse({"error": "Standing order not found."}, 404)
        if (body.get("expected_date", r["next_date"]) != r["next_date"]
                or body.get("revision", r["revision"]) != r["revision"]):
            return JSONResponse({"error": "Schedule changed. Refresh before editing."}, 409)
        try:
            if body.get("action") == "acknowledge":
                return acknowledge_standing(db, r, body)
            if standing.state(r, standing.today(db, r.get("location_id") or 1)) == "ended":
                return JSONResponse({"error": "An administrator can use Restart to create a new schedule."},
                                    409 if staff.CURRENT.get().admin else 403)
            values = standing_values(db, body, r)
        except (ValueError, DecimalException, OverflowError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        sets = ",".join(f"{k}=?" for k in values)
        db.execute(f"UPDATE standing_orders SET {sets} WHERE id=?", (*values.values(), sid))
        audit(db, "standing_orders", sid, "update", json.dumps({k:r.get(k) for k in values}), json.dumps(values))
        return {"ok": True}


@app.post("/api/standing-orders/{sid}/delete")
async def standing_orders_delete(sid: int, request: Request):
    if denied := await guard(request):
        return denied
    # Older clients can still end a series. Keep it visible for reference.
    with closing(get_rw()) as db, db:
        db.execute("UPDATE standing_orders SET status='ended' WHERE id=? AND status!='deleted'", (sid,))
        audit(db, "standing_orders", sid, "status", None, "ended")
    return {"ok": True}


@app.post("/api/standing-orders/{sid}/generate")
async def standing_orders_generate(sid: int, request: Request):
    if denied := await guard(request):
        return denied
    if branch_id() is None:
        return JSONResponse({"error": "Select a location."}, 400)
    body = await json_object(request, allow_empty=True)
    with closing(get_rw()) as db:
        db.execute("BEGIN IMMEDIATE")
        r = standing_record(db, sid)
        if not r or standing.state(r, standing.today(db, branch_id())) != "active":
            return JSONResponse({"error": "This standing order is unavailable or has ended."}, 409)
        key = r["next_date"]
        if (body.get("next_date") != key or r["activity"].get(key, {}).get("result")
                or body.get("revision", r["revision"]) != r["revision"]):
            return JSONResponse({"error": "Refresh the schedule before processing this date."}, 409)
        skip = body.get("skip") is True
        try:
            d = standing.day(key)
            following = str(standing.next_day(r, d))
        except (ValueError, OverflowError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        order = None
        event = r["activity"].setdefault(key, {})
        if not skip:
            template = r
            if "details" in body:
                if not isinstance(body["details"], dict):
                    return JSONResponse({"error": "Enter valid ticket details."}, 400)
                details = {k: v for k, v in body["details"].items() if k in (
                    *standing.CONTACT, "customer_id", "customer_name", "items", "delivery_charge", "fulfillment", "notes")}
                try:
                    template = standing.unpack(standing_values(db, details, r))
                except (ValueError, DecimalException, OverflowError) as exc:
                    return JSONResponse({"error": str(exc)}, 400)
            order = insert_order(db, standing.draft(template), require_payment_type=False, require_contacts=False)
            if isinstance(order, Response):
                return order
            eid = order["entity_id"]
            event.update(order=eid, ticket=order["increment_id"], total=order["grand_total"])
            db.execute("UPDATE orders SET is_draft=1 WHERE entity_id=?", (eid,))
            note = f"Standing order #{sid} · {key}"
            if template.get("original"):
                note += " · Original ticket " + template["original"]
            if template.get("notes"):
                note += "\n" + template["notes"]
            db.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES (?,?,?,?,?,?)",
                       (eid, now_iso()[:19], "Note", note, staff.actor(), "clone"))
            audit(db, "orders", eid, "is_draft", 0, 1)
            save_version(db, eid, staff.actor(), "draft")
        event.update(result="skipped" if skip else "draft", at=now_iso(), by=staff.CURRENT.get().name)
        db.execute("""UPDATE standing_orders SET next_date=?,anchor_day=?,frequency=?,schedule_activity=?
                      WHERE id=?""", (following, r.get("anchor_day") or d.day, r["frequency"], json.dumps(r["activity"]), sid))
        audit(db, "standing_orders", sid, "skip" if skip else "next_date", key, following)
        db.commit()
        return {"ok": True, "order": order, "next_date": following}


# --- categories: distinct catalog categories with product counts ---
@app.get("/api/categories")
async def categories_list(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_db()
    try:
        rows = [dict(r) for r in con.execute(
            """SELECT COALESCE(NULLIF(category, ''), '(none)') AS category, COUNT(*) AS products,
                      ROUND(SUM(price), 2) AS catalog_value
               FROM catalog WHERE COALESCE(disabled,0)=0 GROUP BY 1 ORDER BY products DESC""")]
    finally:
        con.close()
    return {"total": len(rows), "rows": rows}


@app.get("/api/catalog/by-category")
async def catalog_by_category(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    cat = (request.query_params.get("category") or "").strip()
    if not cat:
        return JSONResponse({"error": "category required"}, 400)
    con = get_db()
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT fn_id, sku, name, price, category FROM catalog "
            "WHERE COALESCE(disabled,0)=0 AND COALESCE(NULLIF(category, ''), '(none)') = ? ORDER BY name LIMIT 250", (cat,))]
    finally:
        con.close()
    return {"total": len(rows), "rows": rows}


# --- gift cards (issue / redeem / list) ---
@app.get("/api/gift-cards")
async def gift_cards_list(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_db()) as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM gift_cards WHERE status != 'deleted' ORDER BY created_at DESC, id DESC")]
    return {"total": len(rows), "rows": rows}


@app.post("/api/gift-cards")
async def gift_cards_create(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    cents = financials.cents(body.get("amount"))
    if not cents or not 0 < cents <= 2**52:
        return JSONResponse({"error": "Enter a valid gift card amount."}, 400)
    amount = cents / 100
    code = body.get("code")
    if code is not None and not isinstance(code, str):
        return JSONResponse({"error": "Enter a valid gift card code."}, 400)
    code = (code or "").strip()
    key = body.get("request_key")
    if key is not None and (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key)):
        return JSONResponse({"error": "Use a valid gift card issuance reference."}, 400)
    if any(body.get(field) is not None and not isinstance(body[field], str)
           for field in ("recipient", "purchaser", "notes")):
        return JSONResponse({"error": "Enter valid gift card details."}, 400)
    recipient = (body.get("recipient") or "").strip() or None
    purchaser = (body.get("purchaser") or "").strip() or None
    notes = body.get("notes")
    payload_hash = hashlib.sha256(json.dumps([code, cents, recipient, purchaser, notes]).encode()).hexdigest()
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if key:
            previous = con.execute("""SELECT card.id,card.code,card.amount,issue.payload_hash
                FROM gift_card_issues issue JOIN gift_cards card ON card.id=issue.gift_card_id
                WHERE issue.request_key=?""", (key,)).fetchone()
            if previous:
                if previous["payload_hash"] != payload_hash:
                    return JSONResponse({"error": "This gift card issuance reference is already in use."}, 409)
                return {"ok": True, "id": previous["id"], "code": previous["code"],
                        "amount": previous["amount"], "balance": previous["amount"]}
        code = code or ("GC-" + secrets.token_hex(4).upper())
        cur = con.execute(
            "INSERT INTO gift_cards(code, amount, balance, recipient, purchaser, notes, status, source, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(code) DO NOTHING",
            (code, amount, amount, recipient, purchaser, notes, "active", "clone", now_iso()))
        if not cur.rowcount:
            return JSONResponse({"error": "This gift card code is already in use."}, 409)
        if key:
            con.execute("INSERT INTO gift_card_issues(request_key,gift_card_id,payload_hash) VALUES (?,?,?)",
                        (key, cur.lastrowid, payload_hash))
        audit(con, "gift_cards", cur.lastrowid, "issued", None, f"{code} / {amount}")
        return {"ok": True, "id": cur.lastrowid, "code": code, "amount": amount, "balance": amount}


@app.post("/api/gift-cards/{gid}/redeem")
async def gift_cards_redeem(gid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    cents = financials.cents(body.get("amount"))
    if not cents or not 0 < cents <= 2**52:
        return JSONResponse({"error": "Enter a valid redemption amount."}, 400)
    key = body.get("request_key")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key):
        return JSONResponse({"error": "A unique gift card redemption reference is required."}, 400)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        previous = con.execute("""SELECT gift_card_id,amount_cents,balance_cents
            FROM gift_card_redemptions WHERE request_key=?""", (key,)).fetchone()
        if previous:
            if (previous["gift_card_id"], previous["amount_cents"]) != (gid, cents):
                return JSONResponse({"error": "This redemption reference is already in use."}, 409)
            return {"ok": True, "balance": previous["balance_cents"] / 100}
        gc = con.execute("SELECT balance FROM gift_cards WHERE id = ? AND status = 'active'", (gid,)).fetchone()
        if gc is None:
            return JSONResponse({"error": "not found"}, 404)
        balance = financials.cents(gc["balance"]) or 0
        if cents > balance:
            return JSONResponse({"error": f"Insufficient balance ({balance / 100:.2f})."}, 400)
        remaining = balance - cents
        con.execute("UPDATE gift_cards SET balance=? WHERE id=?", (remaining / 100, gid))
        con.execute("""INSERT INTO gift_card_redemptions(request_key,gift_card_id,amount_cents,balance_cents)
            VALUES (?,?,?,?)""", (key, gid, cents, remaining))
        audit(con, "gift_cards", gid, "redeem", gc["balance"], remaining / 100)
        return {"ok": True, "balance": remaining / 100}


# --- customer feedback / reviews ---
@app.get("/api/feedback")
async def feedback_list(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_rw()
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS feedback_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_name TEXT, customer_email TEXT, message TEXT,
            status TEXT DEFAULT 'new', source TEXT DEFAULT 'clone', created_at TEXT)""")
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM feedback_messages ORDER BY created_at DESC, id DESC")]
    finally:
        con.close()
    return {"total": len(rows), "rows": rows}


@app.post("/api/feedback")
async def feedback_create(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    msg = (body.get("message") or "").strip()
    if not msg:
        return JSONResponse({"error": "message required"}, 400)
    con = get_rw()
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS feedback_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_name TEXT, customer_email TEXT, message TEXT,
            status TEXT DEFAULT 'new', source TEXT DEFAULT 'clone', created_at TEXT)""")
        cur = con.execute(
            "INSERT INTO feedback_messages(customer_name, customer_email, message, status, source, created_at) "
            "VALUES (?,?,?,?,?,?)",
            ((body.get("customer_name") or "").strip() or None, (body.get("customer_email") or "").strip() or None,
             msg, body.get("status") or "new", "clone", now_iso()))
        con.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,?,?,?,?,?)",
                    (now_iso(), staff.actor(), "feedback_messages", str(cur.lastrowid), "message",
                     None, msg[:120]))
        con.commit()
        return {"ok": True, "id": cur.lastrowid}
    finally:
        con.close()


# --- galleries ---
@app.get("/api/galleries")
async def galleries_list(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_rw()
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS galleries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE, description TEXT,
            status TEXT DEFAULT 'active', source TEXT DEFAULT 'clone', created_at TEXT)""")
        rows = [dict(r) for r in con.execute("SELECT * FROM galleries WHERE status != 'deleted' ORDER BY name")]
    finally:
        con.close()
    return {"total": len(rows), "rows": rows}


@app.post("/api/galleries")
async def galleries_create(request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    name = (body.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name required"}, 400)
    con = get_rw()
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS galleries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE, description TEXT,
            status TEXT DEFAULT 'active', source TEXT DEFAULT 'clone', created_at TEXT)""")
        cur = con.execute("INSERT INTO galleries(name, description, status, source, created_at) VALUES (?,?,?,?,?)",
                          (name, body.get("description"), "active", "clone", now_iso()))
        con.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,?,?,?,?,?)",
                    (now_iso(), staff.actor(), "galleries", str(cur.lastrowid), "name", None, name))
        con.commit()
        return {"ok": True, "id": cur.lastrowid}
    finally:
        con.close()


# --- proposals editor (write-flow, audit-logged) ---
PROPOSAL_EDITABLE = {"title", "notes", "instructions", "status", "payment_status",
                     "event_date", "location_name", "person_firstname", "person_lastname",
                     "tax_percentage", "labor", "floral_markup", "supply_markup",
                     "subtotal", "tax_amount", "grand_total", "total_paid_amount"}


@app.get("/api/proposal/{pid}/payments")
async def proposal_payments_list(pid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_db()) as con:
        rows = [{**row, "method_label": payment_types.label(con, row["method"])} for row in con.execute(
            "SELECT id, amount, method, paid_on, notes, kind, applied_to_total, check_number, cash_received_cents, cash_tender_cents, cash_change_cents, "
            "coalesce((SELECT cents FROM store_credit_entries WHERE source_key='proposal:'||proposal_payments.id),0)/100.0 AS store_credit_issued FROM proposal_payments "
            "WHERE proposal_id = ? ORDER BY id", (pid,))]
    return {"total": len(rows), "rows": rows}


@app.post("/api/proposal/{pid}/payments")
async def proposal_payments_add(pid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    try:
        body = await json_object(request, STANDARD_JSON_LIMIT)
        amount = float(order_pricing.amount(body.get("amount"), "Payment amount"))
        if amount <= 0:
            raise ValueError("Enter a positive payment amount.")
        kind = body.get("kind", "payment")
        if kind not in ("payment", *proposal_contracts.DEPOSIT_LABELS):
            raise ValueError("Choose a valid payment type.")
        expected_credit = body.get("expected_credit")
        if expected_credit is not None and type(expected_credit) is not bool:
            raise ValueError("Choose whether to apply the payment toward the proposal total.")
        method = payment_types.tender_code(body.get("method"), default="recorded")
        if method == store_credit.METHOD:
            raise ValueError("Apply store credit from House accounts due using Apply payment on the customer account.")
        check_number = payment_types.check_number(body.get("check_number"), method)
        cash = cash_tender.quote(method, financials.cents(amount), body.get('cash_received'))
        notes = proposal_contracts.text(body.get("notes"), "Payment notes", 4000) or None
        paid_on = proposal_contracts.text(body.get("paid_on"), "Payment date", 40)
        request_id = proposal_contracts.text(body.get("request_id"), "Payment request reference", 80) or None
    except (ValueError, DecimalException) as exc:
        return JSONResponse({"error": str(exc)}, 400)
    with closing(get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM proposals WHERE entity_id = ?", (pid,)).fetchone()
        if row is None:
            return JSONResponse({"error": "Proposal not found."}, 404)
        existing = con.execute(
            "SELECT id, amount, method, paid_on, notes, kind, check_number FROM proposal_payments WHERE proposal_id=? AND request_id=?",
            (pid, request_id)).fetchone() if request_id else None
        if existing:
            issued = con.execute("SELECT coalesce(sum(cents),0) FROM store_credit_entries WHERE source_key=?", (f"proposal:{existing['id']}",)).fetchone()[0]
            try:
                store_credit.confirmed(body, issued)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 409)
            saved_cash, same_cash = cash_tender.replay(con, 'proposal_payments', existing['id'], method, financials.cents(amount), body.get('cash_received'))
            if not same_cash or tuple(existing)[1:] != ((financials.cents(amount) - issued) / 100, method, paid_on or existing["paid_on"], notes, kind, check_number):
                return JSONResponse({"error": "This payment reference has already been used."}, 409)
            return {"ok": True, "id": existing["id"], "total_paid_amount": row["total_paid_amount"], **saved_cash}
        try:
            payment_types.validate_tender(con, method)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        applies = True
        if kind != "payment":
            deposit = proposal_contract(con, row).get("deposit")
            if not deposit or deposit["kind"] != kind:
                return JSONResponse({"error": "Save this retainer or deposit on the proposal before recording it."}, 409)
            applies = bool(deposit.get("apply_to_total"))
            if expected_credit is not None and expected_credit != applies:
                return JSONResponse({"error": "The retainer or deposit terms changed. Reopen the proposal and review them."}, 409)
        due = None
        if applies and (financials.cents(row["grand_total"]) or 0) > 0:
            due = max(financials.cents(row["grand_total"]) - (financials.cents(row["total_paid_amount"]) or 0), 0)
        elif kind != "payment" and not applies:
            already = con.execute("SELECT coalesce(sum(amount),0) FROM proposal_payments WHERE proposal_id=? AND kind=?", (pid,kind)).fetchone()[0]
            due = max(deposit["amount_cents"] - financials.cents(already), 0)
        if con.execute("SELECT 1 FROM payment_requests WHERE target=? AND pending IS NOT NULL", (f"proposal:{pid}",)).fetchone():
            return JSONResponse({"error":"Verify the pending online payment before collecting more."},409)
        if 'split_due' in body and (not request_id or due is None or due!=body['split_due']
                or method not in ('credit_card','check','cash') or financials.cents(amount)>due
                or method=='check' and not check_number or method=='credit_card' and body.get('external_card_confirmed') is not True):
            return JSONResponse({"error":"Review the proposal balance, check number or external card approval."},409)
        excess = max(financials.cents(amount) - due, 0) if due is not None else 0
        try:
            store_credit.confirmed(body, excess)
            if excess and branch_id() is None:
                raise ValueError("Select a collecting location before issuing store credit.")
            if excess and not con.execute("SELECT 1 FROM customers WHERE customer_id=?", (row["primary_customer_id"],)).fetchone():
                raise ValueError("Link a registered customer before issuing store credit.")
        except ValueError as exc:
            return JSONResponse({"error": str(exc),"store_credit_cents":excess}, 400)
        amount = (financials.cents(amount) - excess) / 100
        posted_at = now_iso()
        cur = con.execute(
            """INSERT INTO proposal_payments(proposal_id,amount,method,paid_on,notes,source,created_at,kind,
                                             applied_to_total,request_id,check_number)
               VALUES (?,?,?,?,?,'clone',?,?,?,?,?)""",
            (pid, amount, method, paid_on or financials.date_text(posted_at, utc=True), notes,
             posted_at, kind, applies, request_id, check_number))
        cash_tender.save(con, 'proposal_payments', cur.lastrowid, cash)
        if excess:
            store_credit.post(sys.modules[__name__], con, row["primary_customer_id"], excess,
                source_key=f"proposal:{cur.lastrowid}", reference=f"Proposal {pid}", method=method, check_number=check_number)
        audit(con, "proposal_payments", cur.lastrowid, "payment", None,
              jdump({"amount": amount, "method": method, "kind": kind, "applied_to_total": applies, "check_number": check_number}))
        total_paid = row["total_paid_amount"]
        if applies:
            total_paid = ((financials.cents(total_paid) or 0) + financials.cents(amount)) / 100
            con.execute("UPDATE proposals SET total_paid_amount = ? WHERE entity_id = ?", (total_paid, pid))
        payment_receipts.queue(sys.modules[__name__], con, event=f"proposal:{pid}:{cur.lastrowid}",
            location=row["location_id"] or 1, method=method, cents=financials.cents(amount) + excess,
            reference=f"Proposal #{pid} · {kind.capitalize()}", customer_id=row["primary_customer_id"],
            proposal=row, paid_on=paid_on, credit=excess, group_key=request_id)
    return {"ok": True, "id": cur.lastrowid, "total_paid_amount": total_paid, **cash}


@app.post("/api/proposal/{pid}/pricing")
async def review_proposal_pricing(pid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    with closing(get_rw()) as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM proposals WHERE entity_id=?", (pid,)).fetchone()
        if row is None:
            return JSONResponse({"error": "Proposal not found."}, 404)
        user = staff.CURRENT.get()
        if not user.admin or user.location not in (None, row["location_id"] or 1):
            return JSONResponse({"error": "Access denied for this role or location."}, 403)
        contract = proposal_contract(con, row)
        review = proposal_contracts.pricing_review(con, row, contract)
        if not review or body.get("revision") != review["revision"]:
            return JSONResponse({"error": "Reopen this proposal and review its current items and pricing."}, 409)
        try:
            pricing = proposal_contracts.validate_pricing(row, review, body)
        except (ValueError, DecimalException) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        old = contract.get("reviewed_pricing") or {
            "subtotal_cents": financials.cents(row["subtotal"]), "tax_cents": financials.cents(row["tax_amount"]),
            "total_cents": financials.cents(row["grand_total"])}
        proposal_contracts.save_pricing(con, pid, contract, pricing)
        audit(con, "proposals", pid, "reviewed_pricing", jdump(old), jdump(pricing))
        con.commit()
        return {"ok": True}


@app.put("/api/proposal/{pid}")
async def proposal_update(pid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        if not proposal_contracts.table_exists(con, "proposals"):
            return JSONResponse({"error": "Proposal not found."}, 404)
        row = con.execute("SELECT * FROM proposals WHERE entity_id = ?", (pid,)).fetchone()
        if row is None:
            return JSONResponse({"error": "not found"}, 404)
        if body.keys() & {"service_fees", "fee_revision"}:
            contract = proposal_contract(con, row)
            editor = proposal_contracts.fee_editor(row, contract)
            if not editor or body.get("fee_revision") != editor["revision"]:
                return JSONResponse({"error":"Reopen the proposal to review the latest fees, total and payments."}, 409)
            try:
                result = proposal_contracts.update_fees(con, row, contract, editor, body)
            except (ValueError, DecimalException) as exc:
                return JSONResponse({"error": str(exc)}, 400)
            old = {"charges": editor["charges"], "total_cents": financials.cents(row["grand_total"])}
            audit(con, "proposals", pid, "service_fees", jdump(old), jdump(result))
            con.commit()
            return {"ok": True, **result}
        clone = row["source"] == "clone"
        if body.keys() & {"subtotal", "tax_amount", "grand_total", "total_paid_amount", "tax_percentage", "labor"}:
            if (proposal_contracts.saved_contract(con, pid) or {}).get("reviewed_pricing"):
                return JSONResponse({"error": "Use the pricing review to correct this proposal’s amounts."}, 409)
        updates, audit_rows = {}, []
        try:
            for f in PROPOSAL_EDITABLE & body.keys():
                v = body[f]
                if f == "status":
                    try:
                        v = int(v)
                    except (ValueError, TypeError):
                        raise ValueError("Choose a valid proposal status.") from None
                    if v not in PROPOSAL_STATUS_NAMES:
                        raise ValueError("Choose a valid proposal status.")
                if clone and f in {"subtotal", "tax_amount", "grand_total", "total_paid_amount", "floral_markup", "supply_markup"}:
                    continue
                if clone and f == "tax_percentage":
                    v = float(order_pricing.rate(v, "Proposal tax rate"))
                elif clone and f == "labor":
                    v = float(order_pricing.amount(v, "Labor"))
                elif f in ("tax_percentage", "labor", "floral_markup", "supply_markup",
                           "subtotal", "tax_amount", "grand_total", "total_paid_amount"):
                    v = money(v)
                elif f == "event_date":
                    v = proposal_contracts.date_value(v)
                elif f == "title":
                    v = proposal_contracts.text(v, "Proposal title", 160, required=True)
                elif f in {"notes", "instructions"}:
                    v = proposal_contracts.text(v, "Event details" if f == "instructions" else "Notes", 4000)
                old = row[f]
                if str(old) != str(v):
                    updates[f] = v
                    audit_rows.append((f, old, v))
            if proposal_contracts.CONTRACT_FIELDS & body.keys():
                contract = proposal_contract(con, row)
                terms = proposal_contracts.contract_terms(body, contract)
                if "deposit" in body:
                    terms["deposit"] = proposal_contracts.deposit_terms(body["deposit"])
                if "venue" in body:
                    terms["venue"] = proposal_contracts.venue_details(body["venue"])
                if "shopping_list" in body:
                    terms["shopping_list"] = proposal_contracts.text(body["shopping_list"], "Shopping list", 8000)
                changed = {key: value for key, value in terms.items() if value != contract.get(key)}
                if changed:
                    proposal_contracts.save_contract(con, pid, {**contract, **changed})
                    audit_rows.extend((key, contract.get(key), value) for key, value in changed.items())
            if updates:
                sets = ", ".join(f"{f} = ?" for f in updates)
                con.execute(f"UPDATE proposals SET {sets} WHERE entity_id = ?", (*updates.values(), pid))
                if clone and updates.keys() & {"tax_percentage", "labor"}:
                    db_schema.ensure_proposal_items(con)
                    proposal_contracts.recalculate(con, pid)
        except (ValueError, DecimalException) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        for f, old, new in audit_rows:
            audit(con, "proposals", pid, f, old, new)
        con.commit()
        return {"ok": True, "updated": [field for field, _, _ in audit_rows]}
    finally:
        con.close()


# --- gallery images (upload to the gallery media directory) ---
GALLERY_FILES = os.environ.get("POS_GALLERIES", str(Path(DB).resolve().parent / "galleries"))


def _gallery_slug(name):
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


@app.get("/api/galleries/{gid}/images")
async def gallery_images_list(gid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_rw()
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT id, gallery_id, name, path, sort FROM gallery_images "
            "WHERE gallery_id = ? ORDER BY sort, id", (gid,))]
    finally:
        con.close()
    return {"total": len(rows), "rows": rows}


@app.post("/api/galleries/{gid}/images")
async def gallery_images_upload(gid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    cleaned = []
    async with bounded_multipart(request, GALLERY_UPLOAD_LIMIT, max_files=GALLERY_MAX_FILES) as form:
        uploads = form.getlist("file")
        if not uploads:
            return JSONResponse({"error": "file required"}, 400)
        for up in uploads:
            if not hasattr(up, "read"):
                return JSONResponse({"error": "Choose valid image files."}, 400)
            data = await up.read(proposal_images.MAX_IMAGE_BYTES + 1)
            try:
                mime, image = await run_in_threadpool(proposal_images.clean_image, base64.b64encode(data).decode("ascii"))
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
            cleaned.append((up.filename or "image", mime, image))
    con = get_rw()
    try:
        g = con.execute("SELECT name FROM galleries WHERE id = ?", (gid,)).fetchone()
        if g is None:
            return JSONResponse({"error": "gallery not found"}, 404)
        slug = _gallery_slug(g["name"]) or f"gallery-{gid}"
        dest_dir = os.path.join(GALLERY_FILES, slug)
        os.makedirs(dest_dir, exist_ok=True)
        saved = []
        for original, mime, image in cleaned:
            fname = os.path.basename(original)
            ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}[mime]
            dest = os.path.join(dest_dir, f"{secrets.token_hex(6)}{ext}")
            with open(dest, "wb") as f:
                f.write(image)
            cur = con.execute(
                "INSERT INTO gallery_images(gallery_id, name, path, source, created_at) "
                "VALUES (?,?,?,?,?)", (gid, fname, dest, "clone", now_iso()))
            saved.append({"id": cur.lastrowid, "name": fname, "path": dest})
        con.commit()
        return {"ok": True, "saved": saved}
    finally:
        con.close()


@app.get("/api/gallery-image/{iid}")
async def gallery_image_file(iid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_rw()
    try:
        r = con.execute("SELECT path, backup_data FROM gallery_images WHERE id = ?", (iid,)).fetchone()
    finally:
        con.close()
    if r is None:
        return JSONResponse({"error": "not found"}, 404)
    try:
        data = r["backup_data"]
        if data is None:
            with open(r["path"], "rb") as source:
                data = source.read(proposal_images.MAX_IMAGE_BYTES + 1)
        mime, image = await run_in_threadpool(proposal_images.clean_image, base64.b64encode(data).decode("ascii"))
    except (OSError, ValueError):
        return JSONResponse({"error": "Invalid gallery image."}, 404)
    return Response(image, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})


@app.delete("/api/galleries/{gid}/images/{iid}")
async def gallery_image_delete(gid: int, iid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_rw()
    try:
        r = con.execute("SELECT path FROM gallery_images WHERE id = ? AND gallery_id = ?", (iid, gid)).fetchone()
        if r is None:
            return JSONResponse({"error": "not found"}, 404)
        path = r["path"]
        if os.path.exists(path):
            os.remove(path)  # removes the file from the gallery media directory
        con.execute("DELETE FROM gallery_images WHERE id = ?", (iid,))
        con.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,?,?,?,?,?)",
                    (now_iso(), staff.actor(), "gallery_images", str(iid), "image", path, None))
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/galleries/{gid}/images/{iid}/sort")
async def gallery_image_sort(gid: int, iid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    direction = body.get("direction")  # "up" | "down"
    if direction not in ("up", "down"):
        return JSONResponse({"error": "direction must be up or down"}, 400)
    con = get_rw()
    try:
        row = con.execute("SELECT sort FROM gallery_images WHERE id = ? AND gallery_id = ?", (iid, gid)).fetchone()
        if row is None:
            return JSONResponse({"error": "not found"}, 404)
        cur_sort = row["sort"] or 0
        if direction == "up":
            new_sort = cur_sort - 1
            con.execute("UPDATE gallery_images SET sort = ? WHERE id = ?", (new_sort, iid))
            con.execute("UPDATE gallery_images SET sort = ? WHERE gallery_id = ? AND sort = ? AND id != ?",
                        (cur_sort, gid, new_sort, iid))
        else:
            new_sort = cur_sort + 1
            con.execute("UPDATE gallery_images SET sort = ? WHERE id = ?", (new_sort, iid))
            con.execute("UPDATE gallery_images SET sort = ? WHERE gallery_id = ? AND sort = ? AND id != ?",
                        (cur_sort, gid, new_sort, iid))
        con.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,?,?,?,?,?)",
                    (now_iso(), staff.actor(), "gallery_images", str(iid), "sort", str(cur_sort), str(new_sort)))
        con.commit()
        return {"ok": True, "sort": new_sort}
    finally:
        con.close()


# --- proposal sections/items builder (the quote's line items, clone-side) ---
def read_proposal_items(con, pid):
    if not proposal_contracts.table_exists(con, "proposal_items"):
        return [], []
    sections = [dict(row) for row in con.execute(
        "SELECT id,name,sort FROM proposal_sections WHERE proposal_id=? ORDER BY sort,id", (pid,))]
    description = "description" if any(row[1] == "description" for row in con.execute(
        "PRAGMA table_info(proposal_items)")) else "NULL AS description"
    items = [dict(row) for row in con.execute(
        f"SELECT id,section_id,name,qty,price,row_total,sort,{description} FROM proposal_items "
        "WHERE proposal_id=? ORDER BY section_id,sort,id", (pid,))]
    proposal_components.attach(con, pid, items)
    return sections, items


@app.get("/api/proposal/{pid}/sections")
async def proposal_sections_list(pid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    with closing(get_db()) as con:
        sections, items = read_proposal_items(con, pid)
    return {"sections": sections, "items": items}


@app.post("/api/proposal/{pid}/sections")
async def proposal_sections_add(pid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    try:
        name = proposal_contracts.text(body.get("name"), "Section name", 80, required=True)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        db_schema.ensure_proposal_items(con)
        if con.execute("SELECT 1 FROM proposals WHERE entity_id = ?", (pid,)).fetchone() is None:
            return JSONResponse({"error": "proposal not found"}, 404)
        sort = con.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM proposal_sections WHERE proposal_id = ?", (pid,)).fetchone()[0]
        cur = con.execute("INSERT INTO proposal_sections(proposal_id, name, sort, source, created_at) VALUES (?,?,?,?,?)",
                          (pid, name, sort, "clone", now_iso()))
        con.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,?,?,?,?,?)",
                    (now_iso(), staff.actor(), "proposal_sections", str(cur.lastrowid), "name", None, name))
        con.commit()
        return {"ok": True, "id": cur.lastrowid, "name": name}
    finally:
        con.close()


def recalculate_item_pricing(con, pid):
    try:
        changed = proposal_contracts.recalculate(con, pid)
    except (ValueError, DecimalException) as exc:
        return JSONResponse({"error": str(exc)}, 400)
    if changed:
        old, new = changed
        audit(con, "proposals", pid, "item_pricing", jdump(old), jdump(new))


@app.post("/api/proposal/{pid}/items")
async def proposal_items_add(pid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    try:
        name = proposal_contracts.text(body.get("name"), "Item name", 240, required=True)
        description = proposal_contracts.text(body.get("description"), "Item description", 4000)
        recipe = proposal_components.recipe(body.get("recipe"))
        qty, price, row_total = proposal_contracts.item_amounts(body.get("qty"), body.get("price"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        db_schema.ensure_proposal_items(con)
        if con.execute("SELECT 1 FROM proposals WHERE entity_id = ?", (pid,)).fetchone() is None:
            return JSONResponse({"error": "proposal not found"}, 404)
        section_id = body.get("section_id")
        if section_id is not None and not con.execute("SELECT 1 FROM proposal_sections WHERE id=? AND proposal_id=?",
                                                     (section_id, pid)).fetchone():
            return JSONResponse({"error": "Choose a section from this proposal."}, 400)
        sort = con.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM proposal_items WHERE proposal_id = ? AND section_id IS ?",
                           (pid, section_id)).fetchone()[0]
        cur = con.execute(
            "INSERT INTO proposal_items(proposal_id, section_id, name, qty, price, row_total, description, sort, source, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (pid, section_id, name, qty, price, row_total, description, sort, "clone", now_iso()))
        con.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,?,?,?,?,?)",
                    (now_iso(), staff.actor(), "proposal_items", str(cur.lastrowid), "item", None,
                     f"{name} / {qty} x {price}"))
        if recipe:
            proposal_components.save_recipe(con, cur.lastrowid, recipe)
        if error := recalculate_item_pricing(con, pid):
            return error
        con.commit()
        return {"ok": True, "id": cur.lastrowid, "row_total": row_total}
    finally:
        con.close()


@app.post("/api/proposal/{pid}/items/{iid}")
async def proposal_items_update(pid: int, iid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        db_schema.ensure_proposal_items(con)
        row = con.execute("SELECT * FROM proposal_items WHERE id = ? AND proposal_id = ?", (iid, pid)).fetchone()
        if row is None:
            return JSONResponse({"error": "not found"}, 404)
        try:
            recipe = proposal_components.recipe(body.get("recipe"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        if "recipe" in body:
            current = [{"id": iid}]
            proposal_components.attach(con, pid, current)
            previous = current[0].get("recipe")
            if previous != body.get("previous_recipe"):
                return JSONResponse({"error": "Recipe has changed. Reopen the item before saving."}, 409)
            if recipe != previous:
                proposal_components.save_recipe(con, iid, recipe)
                audit(con, "proposal_items", iid, "recipe", proposal_components.revision(previous),
                      proposal_components.revision(recipe))
            # A production recipe alone never rewrites a quoted line or its original rounding.
            if not body.keys() & {"section_id", "name", "description", "qty", "price"}:
                con.commit()
                return {"ok": True, "row_total": row["row_total"]}
        try:
            name = proposal_contracts.text(body.get("name", row["name"]), "Item name", 240, required=True)
            description = proposal_contracts.text(body.get("description", row["description"]), "Item description", 4000)
            qty, price, total = proposal_contracts.item_amounts(body.get("qty", row["qty"]), body.get("price", row["price"]))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        section = body.get("section_id", row["section_id"])
        if section is not None and not con.execute("SELECT 1 FROM proposal_sections WHERE id=? AND proposal_id=?",
                                                  (section, pid)).fetchone():
            return JSONResponse({"error": "Choose a section from this proposal."}, 400)
        con.execute("UPDATE proposal_items SET name=?,qty=?,price=?,row_total=?,description=?,section_id=? WHERE id=? AND proposal_id=?",
                    (name, qty, price, total, description, section, iid, pid))
        audit(con, "proposal_items", iid, "update", row["row_total"], total)
        if error := recalculate_item_pricing(con, pid):
            return error
        con.commit()
        return {"ok": True, "row_total": total}
    finally:
        con.close()


@app.post("/api/proposal/{pid}/items/{iid}/delete")
async def proposal_items_delete(pid: int, iid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    con = get_rw()
    try:
        con.execute("BEGIN IMMEDIATE")
        db_schema.ensure_proposal_items(con)
        if proposal_components.exists(con, "proposal_item_recipes"):
            con.execute("DELETE FROM proposal_item_recipes WHERE item_id=? AND EXISTS "
                        "(SELECT 1 FROM proposal_items WHERE id=? AND proposal_id=?)", (iid, iid, pid))
        deleted = con.execute("DELETE FROM proposal_items WHERE id = ? AND proposal_id = ?", (iid, pid))
        if not deleted.rowcount:
            return JSONResponse({"error": "Proposal item not found."}, 404)
        con.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,?,?,?,?,?)",
                    (now_iso(), staff.actor(), "proposal_items", str(iid), "delete", None, "deleted"))
        if error := recalculate_item_pricing(con, pid):
            return error
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/galleries/{gid}/images/sort")
async def gallery_images_sort(gid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    order = body.get("order")
    if not order or not isinstance(order, list):
        return JSONResponse({"error": "order (array of image ids) required"}, 400)
    con = get_rw()
    try:
        db_schema.ensure_gallery_images(con)
        n = 0
        for sort, iid in enumerate(order):
            iid = int(iid)
            row = con.execute("SELECT id FROM gallery_images WHERE id = ? AND gallery_id = ?", (iid, gid)).fetchone()
            if row is None:
                return JSONResponse({"error": f"image {iid} not found in gallery {gid}"}, 404)
            con.execute("UPDATE gallery_images SET sort = ? WHERE id = ?", (sort, iid))
            n += 1
        con.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,?,?,?,?,?)",
                    (now_iso(), staff.actor(), "gallery_images", f"{gid}", "sort", None, json.dumps(order)))
        con.commit()
        return {"ok": True, "sorted": n}
    except Exception as e:
        return JSONResponse({"error": str(e)}, 500)
    finally:
        con.close()


# ------------------------------------------------------ financial reporting --
FINANCIAL_REPORTS = pos_reports.REPORTS | {"summary", "daily-sales", "invoices", "by-product", "by-category", "by-item", "by-employee",
                     "house-account", "house-account-activity", "wire-out", "payments", "payment-types", "sales-tax",
                     "reconciliation", "accounts-receivable", "imported-payments", "flagged-for-review", "cancelled-tickets", "shop-write-offs"}


def _financial_report(name, params):
    try:
        start, end = financials.date_bounds(params)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    with CUSTOMER_DIRECTORY.read(DB) as db:
        if name == "flagged-for-review":
            return imported_payments.report(db, start, end, params, flagged_only=True) or {
                "note": "No historical payment activity has been imported."}
        if name == "imported-payments":
            return imported_payments.report(db, start, end, params) or {
                "note": "Import a payment-basis report to see dated payment activity."}
        if name == "accounts-receivable":
            accounts = CUSTOMER_DIRECTORY.directory(db)
            report = CUSTOMER_DIRECTORY.receivables_page(db, params)
            report["statement_email_available"] = statement_email.available(sys.modules[__name__], read_settings(db))
            if params.get("view") not in {"review", "current", "archive", "archive_resolved"}:
                for row in report["rows"]:
                    _, row["statement_email_issue"] = statement_email.recipient(accounts, row["account_key"])
                    row["statement_email_available"] = report["statement_email_available"]
            return report
        balances = None
        if name == "ar-aging":
            balances = CUSTOMER_DIRECTORY.due_report(db)
            ledger = balances.ledger
        elif name == "recorded-activity":
            ledger = None
        elif name in {"pos-summary", "refunds-voids", "daily-sales", "sales-tax", "summary",
                      "invoices", "cancelled-tickets", "shop-write-offs", "by-product", "by-category", "by-item",
                      "by-employee", "wire-out", "house-account"}:
            ledger = CUSTOMER_DIRECTORY.period_ledger(db, start, end)
        else:
            ledger = CUSTOMER_DIRECTORY.company_ledger(db)
        if name in pos_reports.REPORTS:
            try:
                return pos_reports.report(db, ledger, name, params, branch_id(), balances=balances)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
        if name == "payment-types":
            try:
                return payment_type_report.report(db, ledger, params, branch_id())
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
        rows = ledger.selection(start, end)
        if staff.CURRENT.get() and branch_id() is not None:
            rows = [row for row in rows if row["selling_location_id"] == branch_id()]
        if name == "shop-write-offs":
            category = params.get("category")
            if category and category not in payment_types.WRITE_OFF_CATEGORIES:
                return JSONResponse({"error": "Choose a valid write-off category."}, 400)
            category_label = payment_types.WRITE_OFF_CATEGORIES.get(category)
            locations = dict(db.execute("SELECT id,name FROM locations"))
            raw = {order["entity_id"]: order for order in ledger.raw_orders
                   if order["source"] == "clone" and order["payment_method"] == payment_types.WRITE_OFF}
            records = []
            for row in rows:
                if row["entity_id"] not in raw or row.get("order_reversal"):
                    continue
                evidence = db.execute("SELECT text,actor FROM notes WHERE entity_id=? AND kind='Shop write-off' AND source='clone' ORDER BY id LIMIT 1",
                                      (row["entity_id"],)).fetchone()
                reason = evidence["text"] if evidence else "Review: missing reason"
                if category_label and not reason.startswith(category_label + ": "):
                    continue
                records.append({**row, "write_off_reason": reason,
                                "location_name": locations.get(row["selling_location_id"], "Unknown"),
                                "write_off_actor": evidence["actor"] if evidence else None,
                                "write_off_value": (row["invoice_total"] or 0) - (row["tax"] or 0),
                                "write_off_status": "Recorded" if row["kind"] == financials.SHOP_WRITE_OFF else row["kind"]})
            active = [row for row in records if row["kind"] == financials.SHOP_WRITE_OFF and row["included"]]
            columns = [["business_date", "Date", "date"], ["increment_id", "Order", "order"],
                       ["location_name", "Store"], ["customer_name", "Sender"], ["write_off_reason", "Category / reason"],
                       ["write_off_actor", "Authorized by"], ["write_off_value", "Retail value before tax", "money"],
                       ["tax", "Estimated tax", "money"], ["write_off_status", "Status"]]
            if params.get("export") == "csv":
                output = io.StringIO(newline="")
                writer = csv.writer(output)
                writer.writerow([column[1] for column in columns])
                def safe_cell(value):
                    # Protect accounting spreadsheet users from formulas in order notes and names.
                    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
                        return "'" + value
                    return value
                for row in records:
                    public = financials.public_money(row)
                    writer.writerow([safe_cell(public.get(column[0])) for column in columns])
                return Response(output.getvalue(), media_type="text/csv",
                                headers={"Content-Disposition": 'attachment; filename="shop-write-offs.csv"', "Cache-Control": "no-store"})
            return {"standard_pos": True, "title": "Shop write-offs",
                    "basis": "Internal arrangement order values before estimated tax; not payments or proof of a tax deduction. Canceled orders are listed but excluded from the active total.",
                    "metrics": [{"label": "Active write-off value before tax", "value": sum(row["write_off_value"] for row in active)/100, "kind": "money"},
                                {"label": "Active write-off orders", "value": len(active), "kind": "num"}],
                    "columns": columns,
                    **financials.page_rows(records, params)}
        if name == "cancelled-tickets":
            return financials.page_rows([financials.ledger_record(row) for row in rows if row["kind"] == "Cancelled" or row.get('order_reversal')], params)
        if name == "summary":
            yearly = financials.grouped_totals(rows, "year", lambda row: row["business_date"][:4] if row["business_date"] else "Unknown")
            order_types = financials.grouped_totals(rows, "order_type", lambda row: row["order_type"] or "Unassigned")
            return {"totals": financials.public_money(financials.summarize(rows)),
                    "yearly": [financials.public_money(row) for row in yearly],
                    "by_type": [financials.public_money(row) for row in order_types],
                    "statuses": [{"status": status, "orders": count} for status, count in
                                 Counter(row["detail_status"] or "Unknown" for row in rows if row["included"]).most_common()]}
        if name in {"daily-sales", "sales-tax"}:
            rows = financials.grouped_totals(rows, "business_date", lambda row: row["business_date"] or "Date unknown")
            if name == "sales-tax":
                rows = location_api.collection_tax_days(db, rows, start, end, branch_id())
            return financials.page_rows(list(reversed(rows)), params)
        if name in {"by-product", "by-category", "by-item"}:
            return financials.page_rows(financials.item_report(ledger, rows, name), params)
        if name == "invoices":
            return financials.page_rows([row for row in rows if row["included"] and row["kind"] in {"Invoice", "Credit"}], params)
        if name == "by-employee":
            grouped = financials.grouped_totals(rows, "employee", lambda row: row["employee"] or "Unassigned")
            return financials.page_rows(sorted(grouped, key=lambda row: row["net_invoiced"], reverse=True), params)
        if name == "wire-out":
            return financials.page_rows([row for row in rows if row["wire_out"] and row["kind"] != "Cancelled"], params)
        if name in {"house-account", "house-account-activity"}:
            house_rows = [row for row in rows if row["house"] and row["kind"] != "Cancelled"]
            report = financials.page_rows(house_rows, params)
            report["totals"] = financials.public_money(financials.summarize(house_rows))
            if name == "house-account":
                return report
            accounts = customer_accounts.Accounts(db, ledger)
            groups = {}
            for row in house_rows:
                key = accounts.order_accounts.get(row["entity_id"]) or f"order:{row['entity_id']}"
                groups.setdefault(key, []).append(row)
            balances = [{
                "account_key": key if key in accounts.profiles else None,
                "name": accounts.profiles.get(key, {}).get("name") or group[0]["customer_name"] or "Unassigned buyer",
                **financials.summarize(group),
            } for key, group in groups.items()]
            report["accounts"] = [financials.public_money(row) for row in sorted(
                balances, key=lambda row: row["known_due"], reverse=True)]
            return report
        if name == "payments":
            # The historical order report attributes tenders to the original order.
            # Branch Collections presents new payments by the register and date that collected them.
            return financials.page_rows([row for row in rows if row["kind"] != "Cancelled"
                                         and (row["paid"] or row["refund"] or row["tender_paid"])], params)

        issue_index = reconciliation.Issues(db, ledger)
        user = staff.CURRENT.get()
        can_decide = bool(user and staff.authorized(user, "reconcile"))
        state = params.get("issue_status", "pending")
        if state not in {"pending", "open", "needs_evidence", "resolved", "all"}:
            return JSONResponse({"error": "Choose a reconciliation status."}, 400)
        query = (params.get("q") or "").strip().casefold()
        exceptions = []
        counts = Counter()
        checks = Counter()
        for row in rows:
            issues = issue_index.for_order(row)
            matches = query in str(row["increment_id"] or "").casefold() or query in str(row["customer_name"] or "").casefold()
            issues = [issue for issue in issues if matches or query in issue["flag"].casefold()]
            for issue in issues:
                outcome = issue["outcome"]
                counts[outcome] += 1
                if outcome != "resolved":
                    checks[issue["flag"]] += 1
                if state in ("all", outcome) or (state == "pending" and outcome != "resolved"):
                    exceptions.append({**row, **issue, "flags": [issue["flag"]]})
        report = financials.page_rows(exceptions, params)
        report["totals"] = financials.public_money(financials.summarize(rows))
        report["issues"] = dict(checks.most_common())
        report["issue_counts"] = {key: counts[key] for key in ("open", "needs_evidence", "resolved")}
        report["can_decide"] = can_decide
        report["actions"] = {"open_order": bool(user and user.allows("orders")),
                             "verify_balance": bool(user and user.allows("balance_review")),
                             "link_buyer": bool(user and user.admin)}
        report["exports"] = [] if staff.CURRENT.get() and branch_id() is not None else [financials.public_money(check) for check in ledger.export_checks(start, end)]
        report["excluded"] = dict(Counter(row["kind"] for row in rows if not row["included"] or row["kind"] not in {"Invoice", "Credit"}))
        return report


def financial_report(name, params):
    result = _financial_report(name, params)
    if isinstance(result, dict):
        with closing(get_db()) as db:
            settings = read_settings(db, branding=True, location=branch_id())
        result["print_shop"] = {"name": settings.get("shop_name") or "Flower Shop POS",
                                "address": " · ".join(filter(None, (settings.get("shop_addr1"), settings.get("shop_addr2")))),
                                "phone": settings.get("shop_phone") or ""}
    return result


@app.get("/api/reports/{name}")
async def api_financial_report(name: str, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    if name not in FINANCIAL_REPORTS:
        return JSONResponse({"error": "Report not found."}, 404)
    return await run_in_threadpool(financial_report, name, request.query_params)


def receivable_invoice(eid, body=None):
    with closing(get_db() if body is None else get_rw()) as db, db:
        db.execute("BEGIN" if body is None else "BEGIN IMMEDIATE")
        ledger = financials.OrderLedger(db)
        report = receivables.Receivables(db, ledger)
        invoice = report.invoice(eid)
        if invoice is None:
            return JSONResponse({"error": "House-account invoice not found."}, 404)
        if body is None:
            return financials.public_money(invoice)
        if not invoice["account_key"]:
            return JSONResponse({"error": "Link the invoice to a verified buyer account first."}, 409)
        if body.get("revision") != invoice["revision"] or body.get("evidence") != invoice["evidence"]:
            return JSONResponse({"error": "Invoice or account evidence changed. Reload before verifying the balance."}, 409)
        note = body.get("note")
        if not isinstance(note, str) or not 1 <= len(note.strip()) <= 300:
            return JSONResponse({"error": "Enter the source used to verify this balance (up to 300 characters)."}, 400)
        try:
            balance = receivables.verified_amount(body.get("open_balance"), invoice["invoice_total"])
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        applied = invoice["collected"] + invoice["written_off"]
        if balance + applied > invoice["invoice_total"]:
            return JSONResponse({"error": "The verified balance plus recorded collections and adjustments exceeds the invoice total."}, 400)
        receivables.save_review(db, eid, balance + applied, invoice["evidence"], note.strip(), now_iso(), actor=staff.actor())
        return {"ok": True}


@app.get("/api/receivables/{eid}")
async def get_receivable(eid: int, request: Request):
    redir = await guard(request)
    return redir or await run_in_threadpool(receivable_invoice, eid)


@app.post("/api/receivables/{eid}")
async def set_receivable(eid: int, request: Request):
    redir = await guard(request)
    if redir:
        return redir
    body = await json_object(request, STANDARD_JSON_LIMIT)
    return await run_in_threadpool(receivable_invoice, eid, body)


def receivable_statement(key, *, pdf=False):
    with closing(get_db()) as db:
        db.execute("BEGIN")
        receivable = receivables.Receivables(db, financials.OrderLedger(db))
        if not receivable.statement(key):
            return PlainTextResponse("This account has no confirmed open balances.", 404)
        day = datetime.now(financials.SHOP_TIME).date().isoformat()
        source = account_documents.statement_html(sys.modules[__name__], receivable, key, day)
    return customer_document_response(source, "statement-" + key.replace(":", "-") + ".pdf", pdf)


def customer_document_response(source, filename, pdf):
    if pdf:
        try:
            data = print_documents.pdf_bytes(source)
        except ValueError as exc:
            return PlainTextResponse(str(exc), 503)
        return Response(data, media_type="application/pdf", headers={"Cache-Control": "private, no-store",
            "Content-Disposition": 'attachment; filename="' + filename + '"'})
    source = re.sub(r"(<body[^>]*>)", r'\1<div class="print-toolbar"><button type="button" onclick="window.print()">Print / Save as PDF</button></div>', source, count=1)
    return HTMLResponse(source, headers={"Cache-Control": "private, no-store"})


def customer_account_document(key, kind, invoice_id=None, *, pdf=False):
    with closing(get_db()) as db:
        db.execute("BEGIN")
        report = receivables.Receivables(db, financials.OrderLedger(db))
        if key not in report.accounts.profiles or kind not in {"ledger", "paid_invoice"}:
            return PlainTextResponse("Customer document not found.", 404)
        documents = account_documents.AccountDocuments(report, key, {invoice_id} if kind == "paid_invoice" else None)
        if kind == "paid_invoice":
            paid = documents.paid_invoice(invoice_id)
            if not paid:
                return PlainTextResponse("Confirmed paid invoice not found for this customer.", 404)
            source = documents.invoice_html(sys.modules[__name__], invoice_id, paid)
            filename = f"invoice-{invoice_id}.pdf"
        else:
            summary, _ = report.customer_summary(key)
            source = documents.ledger_html(sys.modules[__name__], datetime.now(financials.SHOP_TIME).date().isoformat(), summary)
            filename = "ledger-" + key.replace(":", "-") + ".pdf"
    return customer_document_response(source, filename, pdf)


@app.get("/print/accounts/{key}/document")
async def print_account_document(key: str, request: Request):
    if denied := await guard(request):
        return denied
    value = request.query_params.get("invoice_id", "")
    invoice_id = int(value) if re.fullmatch(r"[0-9]{1,18}", value) else None
    return await run_in_threadpool(customer_account_document, key, request.query_params.get("kind"), invoice_id,
                                   pdf=request.query_params.get("format") == "pdf")

@app.get("/print/accounts/{key}/receivables")
async def print_receivable_statement(key: str, request: Request):
    redir = await guard(request)
    return redir or await run_in_threadpool(receivable_statement, key, pdf=request.query_params.get("format") == "pdf")


location_api.install(sys.modules[__name__])
if __package__:
    from . import retail_register
else:
    import retail_register
retail_register.install(sys.modules[__name__])
if __package__:
    from . import quick_ticket
else:
    import quick_ticket
quick_ticket.install(sys.modules[__name__])
vendor_billing.install(sys.modules[__name__])

delivery_log.install(sys.modules[__name__])
timeclock_api.install(sys.modules[__name__])

fsn.install(sys.modules[__name__])
fsn_orders.install(sys.modules[__name__])
fsn_workspace.install(sys.modules[__name__])
fsn_reference.install(sys.modules[__name__])
wire_ledger.install(sys.modules[__name__])
order_editing.install(sys.modules[__name__])
wire_out.install(sys.modules[__name__])
phone_notifications.install(sys.modules[__name__])
order_payment_type.install(sys.modules[__name__])
order_removal.install(sys.modules[__name__])

statement_email.install(sys.modules[__name__])
payment_requests.install(sys.modules[__name__])
customer_duplicates.install(sys.modules[__name__])
reconciliation.install(sys.modules[__name__])
imported_payments.install(sys.modules[__name__])

terminal_print_api.install(sys.modules[__name__])

backup_api.install(sys.modules[__name__])
storefront.install(sys.modules[__name__])
storefront_operator.install(sys.modules[__name__])
payment_repair_api.install(sys.modules[__name__])


# Fixed labels only. Never include order numbers, search text or session data.
TIMED_READS = {"/api/orders": "orders", "/api/filters": "filters", "/api/staff/session": "session"}


async def timed_read(request, call_next, label):
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        LOGGER.error("POS read failed route=%s error=%s elapsed_ms=%.1f", label,
                     type(exc).__name__, (time.perf_counter() - started) * 1000)
        raise
    elapsed = (time.perf_counter() - started) * 1000
    staff_ms = getattr(request.state, "staff_ms", 0)
    if response.status_code >= 500 or elapsed >= 750:
        LOGGER.warning("POS read route=%s status=%d elapsed_ms=%.1f staff_ms=%.1f",
                       label, response.status_code, elapsed, staff_ms)
    if response.status_code == 200:
        response.headers["Server-Timing"] = f"app;dur={elapsed:.1f}, staff;dur={staff_ms:.1f}"
    return response


@app.middleware("http")
async def browser_protections(request: Request, call_next):
    path = request.url.path
    label = TIMED_READS.get(path)
    if not label and re.fullmatch(r"/api/order/-?\d+(/prints)?", path):
        label = "prints" if path.endswith("/prints") else "ticket"
    if label and request.method == "GET":
        response = await timed_read(request, call_next, label)
    else:
        response = await call_next(request)
    headers = response.headers
    # Only the public renderer may opt a response into search, including when / serves POS.
    if not getattr(request.state, "storefront_indexable", False):
        headers["X-Robots-Tag"] = "noindex, nofollow"
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", "same-origin")
    if headers.get("content-type", "").startswith("text/html"):
        policy = "frame-ancestors 'self'; base-uri 'none'; object-src 'none'; form-action 'self'"
        if request.url.path in {"/", "/pos", "/pos/", "/register", "/static/retail-register.html", "/static/", "/static/index.html", delivery_log.ROOT,
                                "/static/delivery-log/", "/static/delivery-log/index.html"}:
            policy += "; script-src 'self'; connect-src 'self'; img-src 'self' data: blob:"
        headers.setdefault("Content-Security-Policy", policy)
    no_frames = "frame-ancestors 'none'" in headers.get("Content-Security-Policy", "")
    headers.setdefault("X-Frame-Options", "DENY" if no_frames else "SAMEORIGIN")
    if not request.url.path.startswith("/static/"):
        headers.setdefault("Cache-Control", "private, no-store")
    return response

late_fees.install(sys.modules[__name__])
storefront.install_public(sys.modules[__name__])




