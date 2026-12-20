"""Poll for FSN orders and persist staff decisions and delivery confirmations."""
import asyncio
from contextlib import closing
from datetime import date, datetime, timezone
import json
import re
import secrets
import sqlite3
import time
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import customer_email, demo_customers, financials, fsn, fsn_reference, order_notifications, order_numbers, staff
    from .request_payloads import json_object
else:
    import customer_email, demo_customers, financials, fsn, fsn_reference, order_notifications, order_numbers, staff
    from request_payloads import json_object

POLL_SECONDS = 30
TICK_SECONDS = 5
LEASE_SECONDS = 120
GET_ORDER = "RelayOrder.apiGetOrder"
ACCEPT = "RelayOrder.apiAcceptOrder"
REJECT = "RelayOrder.apiRefuseOrder"
DELIVER = "RelayOrder.apiConfirmDelivery"
DELIVERED = {"taken/delivered", "delivered", "completed"}
ID_PATTERN = re.compile(r"[0-9]{1,24}")
ORDER_SCHEMA = """CREATE TABLE IF NOT EXISTS fsn_orders (
    environment TEXT NOT NULL CHECK(environment IN ('development','production')),
    order_id TEXT NOT NULL, details TEXT NOT NULL, received_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK(state IN ('pending','accepting','rejecting','accepted','rejected','unavailable','review')),
    revision INTEGER NOT NULL DEFAULT 1, acknowledged_at TEXT, in_inbox INTEGER NOT NULL DEFAULT 1,
    decision_name TEXT, decision_actor TEXT, location_id INTEGER REFERENCES locations(id), reason TEXT,
    entity_id INTEGER UNIQUE REFERENCES orders(entity_id) ON DELETE SET NULL,
    attempts INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0, error TEXT,
    delivered_day TEXT, delivered_time TEXT, confirmed_at TEXT,
    PRIMARY KEY(environment,order_id)
)"""
RECEIPT_SCHEMA = """CREATE TABLE IF NOT EXISTS fsn_settlements (
    request_key TEXT PRIMARY KEY, environment TEXT NOT NULL, order_id TEXT NOT NULL,
    cents INTEGER NOT NULL CHECK(cents>0), received_on TEXT NOT NULL,
    reference TEXT NOT NULL, recorded_by INTEGER NOT NULL REFERENCES staff_accounts(id),
    recorded_at TEXT NOT NULL,
    FOREIGN KEY(environment,order_id) REFERENCES fsn_orders(environment,order_id)
)"""


def migrate(db):
    db.execute(ORDER_SCHEMA)
    if "phone_cancelled_at" not in {row[1] for row in db.execute("PRAGMA table_info(fsn_orders)")}:
        db.execute("ALTER TABLE fsn_orders ADD COLUMN phone_cancelled_at TEXT")
    db.execute(RECEIPT_SCHEMA)
    db.execute("""CREATE TABLE IF NOT EXISTS fsn_worker (
        environment TEXT PRIMARY KEY, lease TEXT, expires INTEGER NOT NULL DEFAULT 0,
        next_poll INTEGER NOT NULL DEFAULT 0, last_check TEXT, error TEXT
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS fsn_settlements_order ON fsn_settlements(environment,order_id)")
    db.execute("CREATE INDEX IF NOT EXISTS fsn_rejected_entity ON fsn_orders(entity_id) WHERE state='rejected'")
    restore_order_amounts(db)


def order_amounts(details):
    """Copy vendor amounts; orderValue is authoritative, never the provider payout."""
    prices = [item.get("price_cents") for item in details.get("items", [])]
    taxes = [tax.get("cents") for tax in details.get("taxes", [])]
    values = {"grand_total": details.get("fill_cents"), "base_grand_total": details.get("fill_cents"),
              "subtotal": sum(prices) if prices and None not in prices else None,
              "delivery_charge": details.get("delivery_cents"),
              "tax": sum(taxes) if taxes and None not in taxes else None,
              "pos_discount": -abs(details["discount_cents"]) if details.get("discount_cents") is not None else None}
    return {key: value / 100 if value is not None else None for key, value in values.items()}


def restore_order_amounts(db):
    """Repair accepted POS copies from their saved FSN snapshot without network calls."""
    for row in db.execute("""SELECT o.*,f.details FROM fsn_orders f JOIN orders o USING(entity_id)
            WHERE f.state='accepted' AND o.source='clone' AND o.payment_method='fsn-provider'""").fetchall():
        try:
            details = json.loads(row["details"])
            amounts = order_amounts(details)
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        known_total = row["grand_total"] if row["grand_total"] is not None else row["base_grand_total"]
        if known_total is not None:
            amounts.update(grand_total=known_total, base_grand_total=known_total)
        changes = {key: value for key, value in amounts.items() if row[key] is None and value is not None}
        if changes:
            db.execute("UPDATE orders SET " + ",".join(key + "=?" for key in changes) + " WHERE entity_id=?",
                       (*changes.values(), row["entity_id"]))
            db.execute("""INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new)
                VALUES(?,'migration','orders',?,'fsn_amounts_restored',NULL,?)""",
                       (datetime.now(timezone.utc).isoformat(), str(row["entity_id"]), json.dumps(changes)))
        for line, item in enumerate(details.get("items", []), 1):
            amount = item.get("price_cents")
            if amount is not None:
                db.execute("""UPDATE order_items SET price=coalesce(price,?),subtotal=coalesce(subtotal,price,?),
                    row_total=coalesce(row_total,subtotal,price,?) WHERE entity_id=? AND line_no=? AND qty=1
                    AND (price IS NULL OR subtotal IS NULL OR row_total IS NULL)""",
                           (amount / 100, amount / 100, amount / 100, row["entity_id"], line))


def rejected_order(alias="orders"):
    """Match confirmed refusals to existing inbound POS tickets, including imported ones."""
    channel = f"lower(coalesce(nullif(trim({alias}.channel_suffix),''),''))"
    reference = f"lower(coalesce({alias}.increment_id,''))"
    development = f"({channel}='fsn-test' OR {reference} LIKE '%-fsn-test')"
    inbound = f"({development} OR {channel} IN ('fsn-in','fsn-web') OR {reference} LIKE '%-fsn-in' OR {reference} LIKE '%-fsn-web')"
    return f"""(EXISTS (SELECT 1 FROM fsn_orders f WHERE f.state='rejected' AND f.entity_id={alias}.entity_id)
        OR (({inbound} OR {alias}.payment_method IS 'fsn-provider')
            AND EXISTS (SELECT 1 FROM fsn_orders f WHERE f.state='rejected'
                AND f.environment=CASE WHEN {development} THEN 'development' ELSE 'production' END
                AND f.order_id IN (trim({alias}.fsn_number),trim({alias}.fsn_id)))))"""


def error(message, status=400):
    return JSONResponse({"error": message}, status)


def plain(value, limit=500):
    return value.strip()[:limit] if isinstance(value, str) else ""


def day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def api_id(value):
    return str(value) if type(value) in (str, int) and ID_PATTERN.fullmatch(str(value)) else None


def cents(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value):
        return None
    return financials.cents(value)


def contact(value):
    value = value if isinstance(value, dict) else {}
    name = " ".join(filter(None, (plain(value.get("firstName"), 100), plain(value.get("lastName"), 100))))
    return {
        "name": plain(value.get("name"), 200) or name, "attention": plain(value.get("attention"), 200),
        "address": plain(value.get("address")), "city": plain(value.get("city"), 100),
        "state": plain(value.get("state"), 50), "zip": plain(value.get("zip"), 25),
        "phone": plain(value.get("phone") or value.get("phoneNumber"), 50),
        "alternate_phone": plain(value.get("dayPhone"), 50),
        "email": customer_email.without_placeholder(plain(value.get("email"), 254)) or "",
    }


def selected_option(item):
    """Keep an explicitly named FSN website option; never infer it from price."""
    description = plain(item.get("description"), 4000)
    return description if description.casefold() in {"standard", "premium", "deluxe"} else ""


def ticket_product(item, *, website=False):
    product = item.get("product") or {}
    name = item.get("name") or product.get("name") or ("Website item" if website else item.get("description")) or "Item"
    variant = selected_option(item) if website else (item.get("description") if item.get("name") else "")
    return {"name": name, "variant": variant or "", "recipe": plain(product.get("recipe"), 12000)}


def ticket_items(items, reference):
    """Present older unchanged FSN-Web lines without their copied sales text."""
    if not reference or reference.get("type") != "W":
        return items
    products = reference.get("products", [])
    for item in items:
        line = item.get("line_no")
        if type(line) is not int or not 1 <= line <= len(products):
            continue
        saved = products[line - 1]
        original_name = saved.get("name") or saved.get("description")
        compact = ticket_product(saved, website=True)
        if item.get("name") not in {original_name, compact["name"]}:
            continue
        if item.get("variant") == (saved.get("description") if saved.get("name") else None):
            item.update(name=compact["name"], variant=compact["variant"])
        if not item.get("recipe"):
            item["recipe"] = compact["recipe"]
    return items


def order_details(order):
    """Keep documented values used by the POS. FSN may include raw card data."""
    products = order.get("products")
    items = []
    if isinstance(products, list):
        for item in products[:100]:
            if not isinstance(item, dict):
                continue
            name = plain(item.get("name"), 150)
            description = plain(item.get("description"), 4000)
            if name or description:
                items.append({"name": name, "description": description, "variant": selected_option(item),
                              "price_cents": cents(item.get("price"))})
                if product := fsn_reference.product_data(item.get("fsnProductData")):
                    items[-1]["product"] = product
    currency = plain(order.get("currency"), 3).upper()
    tax_list = order.get("taxes")
    taxes = [{"label": plain(tax.get("label"), 80), "cents": cents(tax.get("amount"))}
             for tax in tax_list[:20] if isinstance(tax, dict)] if isinstance(tax_list, list) else []
    discount = order.get("discount")
    card = order.get("cardMessage")
    return {
        "type": plain(order.get("type"), 1), "status": plain(order.get("status"), 25),
        "sender": contact(order.get("consumer") or order.get("sender")), "recipient": contact(order.get("recipient")),
        "delivery_date": day(order.get("dateDelivery")), "placed_on": day(order.get("datePlaced")),
        "occasion": plain(order.get("occasion"), 100), "card": card[:4000] if isinstance(card, str) else "",
        "instructions": plain(order.get("addInfo"), 4000), "resend": plain(order.get("resendMessage"), 1000),
        "contact_message": plain(order.get("contactMessage"), 1000),
        "fill_cents": cents(order.get("orderValue")), "payout_cents": cents(order.get("payOut")),
        "delivery_cents": cents(order.get("deliveryCharge")), "taxes": taxes,
        "discount_cents": cents(discount.get("amount")) if isinstance(discount, dict) else None,
        "completed_on": day(order.get("dateCompleted")), "charge_cents": cents(order.get("charge")),
        "split_percent": fsn_reference.split_percent(order.get("orderSplit")),
        "filler": {"contact": plain(order.get("filler", {}).get("contact"), 200),
                   "phone": plain(order.get("filler", {}).get("local"), 50)} if isinstance(order.get("filler"), dict) else None,
        "currency": currency if re.fullmatch(r"[A-Z]{3}", currency) else None,
        "items": items, "requires_external_payment": isinstance(order.get("creditCard"), dict),
    }


def blockers(details):
    if details["requires_external_payment"]:
        return "Handle the payment and acceptance in FSN for this order."
    if not details["recipient"]["address"] or not details["recipient"]["name"] or not details["delivery_date"]:
        return "This order needs a recipient, delivery address, and delivery date before it can be accepted in the POS."
    if not details["items"]:
        return "This order needs at least one product before it can be accepted in the POS."
    return None


def read_inbox(client):
    result = client.request(fsn.INCOMING_ORDERS)
    orders = result.get("orders") if isinstance(result, dict) else None
    if not isinstance(orders, list):
        raise fsn.ResponseError("FSN did not return an incoming order list.")
    incoming = {}
    for order in orders:
        key = api_id(order.get("id")) if isinstance(order, dict) else None
        if key:
            incoming[key] = json.dumps(order_details(order), sort_keys=True)
    return incoming, len(incoming) == len(orders)


def reopen(db, environment, key, details, stamp):
    db.execute("""UPDATE fsn_orders SET state='pending', details=?, received_at=?, revision=revision+1,
        acknowledged_at=NULL, in_inbox=1, decision_name=NULL, decision_actor=NULL, location_id=NULL, reason=NULL,
        attempts=0,retry_at=0,error=NULL WHERE environment=? AND order_id=?""",
               (details, stamp, environment, key))


def sync_inbox(pos, client, lease):
    incoming, complete = read_inbox(client)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not owns(db, client.environment, lease):
            return
        for key, details in incoming.items():
            saved = db.execute("SELECT state,details,attempts,in_inbox,phone_cancelled_at FROM fsn_orders WHERE environment=? AND order_id=?",
                               (client.environment, key)).fetchone()
            if not saved:
                db.execute("INSERT INTO fsn_orders(environment,order_id,details,received_at) VALUES (?,?,?,?)",
                           (client.environment, key, details, pos.now_iso()))
                pos.phone_notifications.new_fsn(db, client.environment, key)
            elif saved["phone_cancelled_at"]:
                continue
            elif (saved["state"] == "unavailable" or saved["state"] == "review"
                  and (not saved["in_inbox"] or saved["details"] != details)
                  or saved["state"] in ("pending", "accepting", "rejecting") and not saved["attempts"]
                  and saved["details"] != details):
                reopen(db, client.environment, key, details, pos.now_iso())
                pos.phone_notifications.new_fsn(db, client.environment, key)
        if complete:
            db.execute("""UPDATE fsn_orders SET in_inbox=0 WHERE environment=? AND in_inbox=1
                AND order_id NOT IN (SELECT value FROM json_each(?))""",
                       (client.environment, json.dumps(list(incoming))))
            db.execute("""UPDATE fsn_orders SET state='unavailable',error='FSN removed this order from its inbox.'
                WHERE environment=? AND order_id NOT IN (SELECT value FROM json_each(?))
                AND (state='pending' OR (state IN ('accepting','rejecting') AND attempts=0))""",
                       (client.environment, json.dumps(list(incoming))))
        db.execute("UPDATE fsn_worker SET next_poll=?, last_check=?, error=? WHERE environment=?",
                   (int(time.time()) + POLL_SECONDS, pos.now_iso(),
                    None if complete else "FSN returned an order without a usable reference.",
                    client.environment))


def full_address(person):
    locality = " ".join(filter(None, (", ".join(filter(None, (person["city"], person["state"]))), person["zip"])))
    return "\n".join(filter(None, (person["address"], locality)))


def person_text(person):
    return "\n".join(filter(None, (person["name"], person["attention"], full_address(person), person["phone"])))


def create_pos_order(pos, db, row):
    details = json.loads(row["details"])
    sender, recipient = details["sender"], details["recipient"]
    numbers = order_numbers.advance_sequences(db)
    eid = numbers["entity_id"]
    testing = row["environment"] == "development"
    suffix = "FSN-Test" if testing else ("FSN-Web" if details["type"] == "W" else "FSN-In")
    reference = f"{numbers['increment_id']}-{suffix}"
    now = pos.now_iso()
    email = sender["email"] or None
    values = {
        "entity_id": eid, "increment_id": reference, "channel_suffix": suffix,
        "status": "processing", "detail_status": "Order Received",
        "created_at": now, "updated_at": now, "order_date_disp": details["placed_on"],
        "delivery_date": details["delivery_date"], "delivery_date_disp": details["delivery_date"],
        "order_type": "FSN Test / Delivery" if testing else "FSN / Delivery", "currency": details["currency"] or "USD",
        "customer_name": sender["name"] or None, "customer_email": email, "guest_email_key": pos.norm_email(email),
        "billing_name": sender["name"], "billing_addr_raw": full_address(sender),
        "shipping_name": recipient["name"], "shipping_addr_raw": full_address(recipient),
        "sender_text": person_text(sender), "sender_email": email,
        "recipient_text": person_text(recipient), "recipient_email": recipient["email"] or None,
        "occasion": details["occasion"], "card_message": details["card"], "delivery_instructions": details["instructions"],
        "payment_method": "fsn-provider", "payment_method_print": "FSN settlement",
        "fsn_type": details["type"], "fsn_id": row["order_id"], "fsn_number": row["order_id"], "fsn_status": "Accepted",
        "source": "clone", "employee": row["decision_name"], "ticket_printed": "No", "printed_on": "No",
        "selling_location_id": row["location_id"], "fulfillment_location_id": row["location_id"],
    }
    if testing and getattr(pos, "LIVE_DEMO", False):
        values.update(demo_customers.order_fields(db, email, values["billing_addr_raw"], values["shipping_addr_raw"]))
        if values["customer_id"]:
            values["guest_email_key"] = None
    values.update(order_amounts(details))
    db.execute(pos.INSERT_ORDER_SQL, [values.get(key) for key in pos.ORDER_COLS])
    for index, item in enumerate(details["items"], start=1):
        product = ticket_product(item, website=details["type"] == "W")
        amount = item["price_cents"] / 100 if item.get("price_cents") is not None else None
        db.execute("""INSERT INTO order_items(entity_id,line_no,name,variant,recipe,price,subtotal,row_total,qty,source)
            VALUES (?,?,?,?,?,?,?,?,1,'clone')""",
            (eid, index, product["name"], product["variant"], product["recipe"], amount, amount, amount))
    fsn_reference.retain_inbox_photos(db, row["environment"], row["order_id"], eid, details)
    pos.audit(db, "orders", eid, "fsn_id", None, row["order_id"], actor=row["decision_actor"])
    pos.save_version(db, eid, row["decision_actor"], "fsn-accept")
    db.execute("UPDATE seq SET next=next+1 WHERE name IN ('entity_id','increment_id')")
    return eid


def remote_status(client, key):
    result = client.request(GET_ORDER, {"orderId": key})
    order = result.get("order") if isinstance(result, dict) else None
    if not isinstance(order, dict) or api_id(order.get("id")) != key:
        raise fsn.ResponseError("FSN did not confirm the order reference.")
    return order.get("status")


def owns(db, environment, lease):
    return db.execute("SELECT 1 FROM fsn_worker WHERE environment=? AND lease=?",
                      (environment, lease)).fetchone() is not None


def retry_order(pos, client, row, lease, message, *, review=False):
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not owns(db, client.environment, lease):
            return
        db.execute("""UPDATE fsn_orders SET error=?, retry_at=?, state=CASE WHEN ? THEN 'review' ELSE state END,
            in_inbox=CASE WHEN ? THEN 0 ELSE in_inbox END
            WHERE environment=? AND order_id=?""",
                   (message, int(time.time()) + min(300, 15 * row["attempts"]), int(review), int(review),
                    client.environment, row["order_id"]))


def still_delivered(db, eid):
    order = db.execute("""SELECT status,detail_status,
        (EXISTS (SELECT 1 FROM delivery_log_paper WHERE entity_id=o.entity_id)
         OR EXISTS (SELECT 1 FROM delivery_log_proof WHERE entity_id=o.entity_id)
         OR EXISTS (SELECT 1 FROM delivery_assignments WHERE entity_id=o.entity_id AND outcome='delivered')) AS proof
        FROM orders o WHERE entity_id=? AND NOT is_draft
        AND NOT EXISTS (SELECT 1 FROM refunded_order_removals WHERE entity_id=o.entity_id)""", (eid,)).fetchone()
    return order and not financials.is_cancelled(order["status"], order["detail_status"]) and (
        order["proof"] or (order["detail_status"] or "").strip().casefold() in DELIVERED)


def send_decision(pos, client, row, lease):
    """Recheck the live offer, including when a prior response may have been lost."""
    key = row["order_id"]
    incoming, complete = read_inbox(client)
    offer = incoming.get(key)
    if not offer:
        if not complete:
            raise fsn.ResponseError("FSN returned an incomplete inbox.")
        if row["attempts"] > 1 and row["state"] == "accepting" and remote_status(client, key) in ("Processing", "Complete"):
            return True
        retry_order(pos, client, row, lease, "This offer is no longer in the inbox. Verify the decision in FSN.", review=True)
        return False
    if offer != row["details"]:
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if owns(db, client.environment, lease):
                reopen(db, client.environment, key, offer, pos.now_iso())
        return False
    if row["state"] == "accepting":
        result = client.request(ACCEPT, {"orderId": key, "acceptName": row["decision_name"]})
    else:
        result = client.request(REJECT, {"orderId": key, "refuseName": row["decision_name"], "refuseReason": row["reason"]})
    if not isinstance(result, dict) or api_id(result.get("orderId")) != key:
        raise fsn.ResponseError("FSN did not confirm the order decision.")
    return True


def process_order(pos, client, lease):
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not owns(db, client.environment, lease):
            return
        job = db.execute("""SELECT * FROM fsn_orders WHERE environment=? AND retry_at<=?
            AND (state IN ('accepting','rejecting') OR
                (state='accepted' AND delivered_day IS NOT NULL AND confirmed_at IS NULL))
            ORDER BY retry_at, received_at LIMIT 1""", (client.environment, int(time.time()))).fetchone()
        if not job:
            return
        row = dict(job)
        if row["state"] == "accepted" and not still_delivered(db, row["entity_id"]):
            db.execute("""UPDATE fsn_orders SET delivered_day=NULL,delivered_time=NULL,error=NULL,attempts=0,retry_at=0
                WHERE environment=? AND order_id=?""", (client.environment, row["order_id"]))
            return
        row["attempts"] += 1
        db.execute("UPDATE fsn_orders SET attempts=? WHERE environment=? AND order_id=?",
                   (row["attempts"], client.environment, row["order_id"]))
    key = row["order_id"]
    status = row["state"]
    try:
        if status == "accepted":
            remote = remote_status(client, key) if row["attempts"] > 1 else None
            if remote != "Complete":
                params = {"orderId": key, "send_email": "0", "deliveryDate": row["delivered_day"].replace("-", "")}
                if row["delivered_time"]:
                    params["startTime"] = row["delivered_time"].replace(":", "")
                if client.request(DELIVER, params) != ["Deliver Confirmed"]:
                    raise fsn.ResponseError("FSN did not confirm delivery.")
        elif not send_decision(pos, client, row, lease):
            return
    except (fsn.ConfigurationError, fsn.ResponseError):
        retry_order(pos, client, row, lease, "FSN did not confirm the update. The POS will retry.")
        return

    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not owns(db, client.environment, lease):
            return
        current = db.execute("""SELECT state, revision, attempts FROM fsn_orders
            WHERE environment=? AND order_id=?""", (client.environment, key)).fetchone()
        if not current or tuple(current) != (status, row["revision"], row["attempts"]):
            return
        if status == "accepted":
            db.execute("""UPDATE fsn_orders SET confirmed_at=?,error=NULL WHERE environment=? AND order_id=?""",
                       (pos.now_iso(), client.environment, key))
            db.execute("UPDATE orders SET fsn_status='Delivered' WHERE entity_id=?", (row["entity_id"],))
            pos.audit(db, "fsn_orders", key, "delivery_confirmed", None, client.environment, actor="fsn")
        else:
            finish_decision(pos, db, row, status)


def finish_decision(pos, db, row, status):
    eid = create_pos_order(pos, db, row) if status == "accepting" else None
    db.execute("""UPDATE fsn_orders SET state=?,entity_id=?,in_inbox=0,error=NULL,attempts=0,retry_at=0
        WHERE environment=? AND order_id=?""",
               ("accepted" if eid else "rejected", eid, row["environment"], row["order_id"]))
    pos.audit(db, "fsn_orders", row["order_id"], "decision_confirmed", None, f"{row['environment']}:{status}",
              actor=row["decision_actor"])


def tick(pos):
    if pos.DEMO_MODE:
        return
    try:
        if not fsn.enabled(pos.get_db):
            return
        client = fsn.Client.from_environment(pos.get_db)
    except (fsn.ConfigurationError, sqlite3.OperationalError):
        return
    environment = client.environment
    now = int(time.time())
    lease = secrets.token_hex(16)
    with closing(pos.get_db()) as db:
        migrated = db.execute("SELECT 1 FROM sqlite_master WHERE name='fsn_worker'").fetchone()
    if not migrated:
        with pos._migration_lock:
            pos.initialize_locations(pos.DB)
    with closing(pos.get_db()) as db:
        state = db.execute("SELECT expires,next_poll FROM fsn_worker WHERE environment=?", (environment,)).fetchone()
        if state and state["expires"] > now:
            return
        poll = not state or state["next_poll"] <= now
        if not poll and not db.execute("""SELECT 1 FROM fsn_orders WHERE environment=? AND retry_at<=?
            AND (state IN ('accepting','rejecting') OR
                (state='accepted' AND delivered_day IS NOT NULL AND confirmed_at IS NULL)) LIMIT 1""", (environment, now)).fetchone():
            return
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        acquired = db.execute("""INSERT INTO fsn_worker(environment,lease,expires) VALUES (?,?,?)
            ON CONFLICT(environment) DO UPDATE SET lease=excluded.lease, expires=excluded.expires
            WHERE expires<=? RETURNING next_poll""", (environment, lease, now + LEASE_SECONDS, now)).fetchone()
        if not acquired:
            return
    try:
        if acquired["next_poll"] <= now:
            try:
                sync_inbox(pos, client, lease)
            except (fsn.ResponseError, fsn.ConfigurationError):
                with closing(pos.get_rw()) as db, db:
                    db.execute("""UPDATE fsn_worker SET next_poll=?,error='The POS could not check the FSN inbox.'
                        WHERE environment=? AND lease=?""", (now + POLL_SECONDS, environment, lease))
        process_order(pos, client, lease)
    finally:
        with closing(pos.get_rw()) as db, db:
            db.execute("UPDATE fsn_worker SET lease=NULL,expires=0 WHERE environment=? AND lease=?", (environment, lease))


async def run(pos):
    while True:
        try:
            await run_in_threadpool(tick, pos)
        except (sqlite3.Error, OSError, ValueError):
            pos.LOGGER.exception("The FSN background check could not finish.")
        await asyncio.sleep(TICK_SECONDS)


def queue_delivery(db, eid, stamp=None, *, delivery_day=None, delivery_time=None):
    if not db.execute("SELECT 1 FROM fsn_orders WHERE entity_id=? AND state='accepted' AND confirmed_at IS NULL",
                      (eid,)).fetchone():
        return
    if stamp is not None:
        location = db.execute("SELECT coalesce(fulfillment_location_id,selling_location_id,1) FROM orders WHERE entity_id=?", (eid,)).fetchone()[0]
        local = datetime.fromisoformat(stamp)
        if local.tzinfo is None:
            local = local.replace(tzinfo=timezone.utc)
        local = local.astimezone(ZoneInfo(staff.location_time_zone(db, location)))
        delivery_day, delivery_time = local.date().isoformat(), local.strftime("%H:%M")
    db.execute("""UPDATE fsn_orders SET delivered_day=?, delivered_time=?, retry_at=0
        WHERE entity_id=? AND state='accepted' AND confirmed_at IS NULL AND attempts=0""",
               (delivery_day, delivery_time, eid))


def connection(pos):
    if getattr(pos, "LIVE_DEMO", False):
        return "development", True
    try:
        return fsn.active_environment(pos.get_db), fsn.enabled(pos.get_db) and not pos.DEMO_MODE
    except fsn.ConfigurationError:
        return None, False


def install(pos):
    @pos.app.get("/api/fsn/inbox")
    async def fsn_inbox(request: Request, alerts: bool = False, review_order: str | None = None):
        if denied := await pos.guard(request):
            return denied
        if review_order is not None and not api_id(review_order):
            return error("Choose a valid FSN order.")
        environment, enabled = connection(pos)
        response = {"environment": environment, "enabled": enabled, "alerts": [], "rows": []}
        with closing(pos.get_db()) as db:
            response.update(order_notifications.preferences(db))
            if not enabled:
                return response
            summary = db.execute("SELECT last_check,error FROM fsn_worker WHERE environment=?", (environment,)).fetchone()
            response["last_check"] = summary["last_check"] if summary else None
            response["error"] = summary["error"] if summary else None
            if getattr(pos, "LIVE_DEMO", False):
                response["demo"] = True
            else:
                try:
                    fsn.token_for_environment(environment, pos.get_db)
                except fsn.ConfigurationError as exc:
                    response["error"] = str(exc)
            response["alerts"] = [dict(row) for row in db.execute("""SELECT order_id,revision FROM fsn_orders
                WHERE environment=? AND state='pending' AND acknowledged_at IS NULL ORDER BY received_at LIMIT 100""",
                (environment,))]
            user = staff.CURRENT.get()
            if review_order is not None:
                selected = db.execute("""SELECT order_id,state,revision,entity_id FROM fsn_orders
                    WHERE environment=? AND order_id=?
                    AND (location_id IS NULL OR ? IS NULL OR location_id=?)""",
                    (environment, review_order, user.location, user.location)).fetchone()
                response["review_order"] = dict(selected) if selected else None
            if not alerts:
                rows = db.execute("""SELECT f.*,o.increment_id AS reference FROM fsn_orders f
                    LEFT JOIN orders o USING(entity_id) WHERE environment=?
                    AND f.state<>'rejected' AND f.phone_cancelled_at IS NULL
                    AND (location_id IS NULL OR ? IS NULL OR location_id=?)
                    ORDER BY state NOT IN ('pending','accepting','rejecting','review'), received_at DESC LIMIT 150""",
                                  (environment, user.location, user.location))
                for row in rows:
                    details = json.loads(row["details"])
                    response["rows"].append({
                        **{key: row[key] for key in ("order_id", "state", "revision", "received_at", "acknowledged_at",
                                                     "entity_id", "reference", "error", "delivered_day", "confirmed_at")},
                        "details": details, "accept_blocked": blockers(details),
                    })
        return response

    @pos.app.post("/api/fsn/acknowledge")
    async def fsn_acknowledge(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, 16384)
        environment, enabled = connection(pos)
        if not enabled or body.get("environment") != environment:
            return error("The FSN connection changed. Reload the inbox.", 409)
        alerts = body.get("alerts")
        if not isinstance(alerts, list) or not 1 <= len(alerts) <= 100 or any(
                not isinstance(item, dict) or not api_id(item.get("order_id")) or type(item.get("revision")) is not int
                or not 1 <= item["revision"] <= 2**63 - 1 for item in alerts):
            return error("Choose valid FSN alerts.")
        with closing(pos.get_rw()) as db, db:
            db.executemany("""UPDATE fsn_orders SET acknowledged_at=? WHERE environment=? AND order_id=?
                AND revision=? AND state='pending' AND acknowledged_at IS NULL""",
                           ((pos.now_iso(), environment, item["order_id"], item["revision"]) for item in alerts))
        return {"ok": True}

    @pos.app.post("/api/fsn/inbox/{order_id}/phone-cancel")
    async def phone_cancel(order_id: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        user = staff.CURRENT.get()
        if not user.admin:
            return error("Only administrators can remove cancelled FSN orders.", 403)
        body = await json_object(request)
        environment, enabled = connection(pos)
        if not enabled or body.get("environment") != environment:
            return error("The FSN connection changed. Reload the inbox.", 409)
        if not api_id(order_id) or type(body.get("revision")) is not int or body.get("confirmed") is not True:
            return error("Confirm that FSN has already cancelled this order.")
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            key = (environment, order_id)
            row = db.execute("SELECT * FROM fsn_orders WHERE environment=? AND order_id=?", key).fetchone()
            if not row or (row["location_id"] is not None and user.location != row["location_id"]):
                return error("Order unavailable at this location.", 404)
            if row["phone_cancelled_at"]:
                return {"ok": True}
            if row["revision"] != body["revision"] or row["state"] not in ("pending", "review", "accepted", "unavailable"):
                return error("The order changed or has a decision in progress. Refresh the inbox.", 409)
            if row["delivered_day"] and not row["confirmed_at"]:
                return error("Resolve the pending FSN delivery confirmation first.", 409)
            if db.execute("SELECT 1 FROM fsn_settlements WHERE environment=? AND order_id=?", key).fetchone():
                return error("Review the recorded FSN settlement in Accounting first.", 409)
            now = pos.now_iso()
            if row["entity_id"]:
                eid = row["entity_id"]
                order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
                if not pos.order_refunds.can_cancel(db, order):
                    return error("Resolve recorded payments on the ticket first.", 409)
                pos.inventory_reservations.release_for_order(db, eid)
                db.execute("UPDATE orders SET status='canceled',detail_status='Cancelled',fsn_status='Cancelled',updated_at=? WHERE entity_id=?", (now, eid))
                pos.save_version(db, eid, staff.actor(), "fsn-phone-cancel")
            db.execute("""UPDATE fsn_orders SET state='unavailable', phone_cancelled_at=?, revision=revision+1,
                acknowledged_at=coalesce(acknowledged_at,?), in_inbox=0, error=NULL
                WHERE environment=? AND order_id=?""", (now, now, *key))
            pos.audit(db, "fsn_orders", order_id, "phone_cancellation", row["state"], environment)
        return {"ok": True}

    @pos.app.post("/api/fsn/inbox/{order_id}/decision")
    async def fsn_decision(order_id: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request)
        action, reason, revision = body.get("action"), body.get("reason"), body.get("revision")
        if not api_id(order_id) or action not in ("accept", "reject") or type(revision) is not int:
            return error("Choose Accept or Reject for this order.")
        if action == "reject" and (not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 500):
            return error("Enter a reason up to 500 characters.")
        environment, enabled = connection(pos)
        if not enabled or body.get("environment") != environment:
            return error("The FSN connection changed. Reload the inbox.", 409)
        simulated = getattr(pos, "LIVE_DEMO", False)
        if not simulated:
            try:
                fsn.token_for_environment(environment, pos.get_db)
            except fsn.ConfigurationError as exc:
                return error(str(exc), 409)
        user = staff.CURRENT.get()
        if action == "accept" and user.location is None:
            return error("Select the location that will fill this order.", 409)
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM fsn_orders WHERE environment=? AND order_id=?", (environment, order_id)).fetchone()
            if not row or row["state"] != "pending" or row["revision"] != revision:
                return error("This order changed. Reload the inbox before making a decision.", 409)
            if action == "accept" and (message := blockers(json.loads(row["details"]))):
                return error(message, 409)
            db.execute("""UPDATE fsn_orders SET state=?, acknowledged_at=coalesce(acknowledged_at,?),
                decision_name=?,decision_actor=?,location_id=?,reason=?,retry_at=0,error=NULL
                WHERE environment=? AND order_id=?""",
                       ("accepting" if action == "accept" else "rejecting", pos.now_iso(), user.name, staff.actor(),
                        user.location, reason.strip() if action == "reject" else None, environment, order_id))
            pos.audit(db, "fsn_orders", order_id, "decision", None, f"{environment}:{action}")
            if simulated:
                updated = db.execute("SELECT * FROM fsn_orders WHERE environment=? AND order_id=?",
                                     (environment, order_id)).fetchone()
                finish_decision(pos, db, updated, updated["state"])
        return {"ok": True}
