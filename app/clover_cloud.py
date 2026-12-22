"""Clover Cloud Pay Display for card-present register sales."""
import http.client
import json
import os
import re
import ssl
from typing import NamedTuple
import uuid
from contextlib import closing
from pathlib import Path

if __package__:
    from . import card_display, inventory_reservations, clover_usb
else:
    import card_display, inventory_reservations, clover_usb


class StockUnavailable(ValueError):
    pass


HOSTS = {"sandbox": "apisandbox.dev.clover.com", "production": "api.clover.com"}


class Terminal(NamedTuple):
    environment: str
    merchant: str
    device: str
    token_file: str
    host: str
    ca_file: str
    usb_terminal: str = ""
    raid: str = ""
    idle_display: bool = False


def terminal(location, register, database):
    path = os.environ.get("POS_CLOVER_CONFIG")
    if not path:
        return None
    return configured_terminal(json.loads(Path(path).read_text()), location, register, database)


def configured_terminal(config, location, register, database):
    device = config["registers"].get(f"{location}/{register}")
    if device is None:
        return None
    if Path(config["database"]).resolve() != Path(database).resolve():
        raise ValueError("The Clover configuration belongs to another database.")
    lan = config.get("local_network", {}).get(device, {})
    environment = config["environment"]
    if environment not in HOSTS or not all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", v)
            for v in (device, config["merchant_id"])):
        raise ValueError("Invalid Clover configuration.")
    if lan and (not re.fullmatch(r"[A-Za-z0-9.-]{1,253}",lan["host"]) or not lan["ca_file"]):
        raise ValueError("Invalid local Clover host or certificate.")
    usb = config.get("usb", {}).get(device)
    if usb is not None:
        if lan or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", usb["remote_app_id"]):
            raise ValueError("Invalid Clover USB assignment.")
        profile = str(uuid.UUID(usb["connector_id"]))
        return Terminal(environment,config["merchant_id"],device,"","usb:"+profile,"",profile,usb["remote_app_id"])
    enabled = config.get("idle_displays", [])
    idle = (isinstance(enabled, list) and device in enabled
            and list(config["registers"].values()).count(device) == 1)
    return Terminal(environment, config["merchant_id"], device, config["token_file"],
                    lan.get("host",""), lan.get("ca_file",""), idle_display=idle)


def installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='clover_sales'").fetchone() is not None


def schema(db):
    db.execute(card_display.CLOVER_SCHEMA)
    db.execute("""CREATE TABLE IF NOT EXISTS clover_sales (
        checkout_key TEXT PRIMARY KEY, external_id TEXT NOT NULL UNIQUE, actor INTEGER NOT NULL,
        location INTEGER NOT NULL, register INTEGER NOT NULL, environment TEXT NOT NULL,
        merchant TEXT NOT NULL, device TEXT NOT NULL, host TEXT NOT NULL, digest TEXT NOT NULL, cents INTEGER NOT NULL,
        draft TEXT NOT NULL, state TEXT NOT NULL, provider_id TEXT, payment_id INTEGER UNIQUE,
        UNIQUE(environment,merchant,provider_id))""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS clover_open_device ON clover_sales(device)
        WHERE state IN ('pending','approved')""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS clover_open_register ON clover_sales(location,register)
        WHERE state IN ('pending','approved')""")


def pending(db, user):
    if installed(db):
        row = db.execute("""SELECT actor,draft FROM clover_sales WHERE location=? AND register=?
            AND state IN ('approved','pending')""", (user.location, user.register)).fetchone()
        if row:
            return json.loads(row[1]) if row[0] == user.id else {"other_cashier": True}


def reserve(db, user, config, quote, draft):
    schema(db)
    key = quote["checkout_key"]
    fields = (user.id, user.location, user.register, *config[:3], config.host, quote["context_hash"], quote["amount_cents"])
    row = db.execute("SELECT * FROM clover_sales WHERE checkout_key=?", (key,)).fetchone()
    if row:
        if tuple(row[k] for k in ("actor","location","register","environment","merchant","device","host","digest","cents")) != fields:
            raise ValueError("This reference belongs to another Clover sale or terminal.")
        return dict(row), False
    if not 1 <= quote["amount_cents"] <= 999999999:
        raise ValueError("Amount is outside Clover's supported range.")
    if db.execute("SELECT 1 FROM clover_sales WHERE environment<>? OR merchant<>?",config[:2]).fetchone():
        raise ValueError("Use a separate POS database for each Clover environment and merchant.")
    if db.execute("SELECT 1 FROM checkout_requests WHERE request_key=?", (key,)).fetchone():
        raise ValueError("Checkout already saved.")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='gateway_checkout_resolutions'").fetchone() and db.execute(
            "SELECT 1 FROM gateway_checkout_resolutions WHERE checkout_key=?", (key,)).fetchone():
        raise ValueError("This payment reference has been closed.")
    if db.execute("SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=?", (key,)).fetchone():
        raise ValueError("Checkout already has a payment attempt.")
    db.execute("""INSERT INTO clover_sales(checkout_key,external_id,actor,location,register,environment,
        merchant,device,host,digest,cents,draft,state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'pending')""",
        (key, uuid.uuid4().hex, *fields, json.dumps(draft)))
    return dict(db.execute("SELECT * FROM clover_sales WHERE checkout_key=?", (key,)).fetchone()), True


def device_headers(config, location, register):
    token = Path(config.token_file).read_text().strip()
    return {"Authorization": "Bearer " + token, "User-Agent": "FlowerShopPOS/1 Clover",
            "X-Clover-Device-Id": config.device, "X-POS-Id": f"POS-{location}-{register}",
            "Accept": "application/json"}


def connection(config, timeout):
    if config.usb_terminal:
        raise ValueError("USB operations require the paired connector.")
    if config.host:
        tls = ssl.create_default_context(cafile=config.ca_file)
        return http.client.HTTPSConnection(config.host, 12346, context=tls, timeout=timeout)
    return http.client.HTTPSConnection(HOSTS[config.environment], timeout=timeout)


def exchange(config, sale, new):
    external = sale["external_id"]
    headers = device_headers(config, sale["location"], sale["register"])
    path = "/connect/v1/payments"
    body = None
    if new:
        headers.update({"Content-Type":"application/json", "Idempotency-Key":external})
        body = json.dumps({"externalPaymentId":external,"final":True,"amount":sale["cents"]})
    else:
        path += "/external/" + external
    with closing(connection(config, 150)) as conn:
        conn.request("POST" if new else "GET", path, body, headers)
        response = conn.getresponse()
        if new and response.status in (400,401,415,501):
            return "rejected", None, None, None
        if new and response.status == 209:
            return "declined", None, None, None
        if response.status != 200:
            return "pending", None, None, None
        data = json.loads(response.read(512 * 1024))
    state, reference = outcome(data, sale)
    card = data["payment"].get("cardTransaction") if state == "approved" else None
    if not isinstance(card, dict):
        return state, reference, None, None
    return state, reference, card.get("last4"), card_display.brand(card.get("cardType"))


def outcome(data, sale):
    payment = data.get("payment") if isinstance(data, dict) else None
    if not isinstance(payment, dict) or payment.get("externalPaymentId") != sale["external_id"]:
        return "pending", None
    if payment.get("result") == "FAIL" and data.get("queryStatus","FOUND") == "FOUND":
        return "declined", None
    if (payment.get("result") == "SUCCESS" and type(payment.get("amount")) is int
            and payment["amount"] == sale["cents"] and payment.get("tipAmount",0) == 0
            and not payment.get("voided") and not payment.get("voids")
            and data.get("queryStatus","FOUND") == "FOUND" and not payment.get("offline") and not data.get("issues")
            and re.fullmatch(r"[A-Za-z0-9]{13}", str(payment.get("id","")))):
        return "approved", payment["id"]
    return "pending", None


def transact(get_rw, user, config, quote, raw, device_hash=None):
    with closing(get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if "split_order_id" in raw:
            if __package__:
                from . import split_payments
            else:
                import split_payments
            split_payments.check_reservation(db, raw)
        sale, new = reserve(db, user, config, quote, raw)
        if new and "split_order_id" not in raw:
            try:
                inventory_reservations.reserve_pos_checkout(db, sale["checkout_key"], raw["items"])
            except ValueError as exc:
                raise StockUnavailable(str(exc)) from exc
        if config.usb_terminal:
            if new:
                if not device_hash or not db.execute(
                        "SELECT 1 FROM terminal_print_devices WHERE terminal_id=? AND device_hash=?",
                        (config.usb_terminal, device_hash)).fetchone():
                    raise ValueError("Pair the register connector before taking USB payments.")
                clover_usb.enqueue(db,sale,config.usb_terminal,config.raid,device_hash)
            if sale["state"] == "pending" and clover_usb.expire(db,sale):
                return "rejected"
            return sale["state"]
    if sale["state"] == "pending":
        state, reference, last, network = exchange(config, sale, new)
        with closing(get_rw()) as db, db:
            update = db.execute("UPDATE clover_sales SET state=?, provider_id=? WHERE checkout_key=? AND state='pending'",
                       (state, reference, sale["checkout_key"]))
            if update.rowcount and state == "approved":
                card_display.save_clover(db, sale, last, network)
            if update.rowcount and state in ("declined","rejected"):
                key = sale["checkout_key"]
                hold = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?",("card:"+key,)).fetchone()
                if hold and hold[0] == "reserved":
                    inventory_reservations.settle(db,"card:"+key,"release")
                db.execute("UPDATE clover_sales SET draft='{}' WHERE checkout_key=?",(key,))
            return db.execute("SELECT state FROM clover_sales WHERE checkout_key=?", (sale["checkout_key"],)).fetchone()[0]
    return sale["state"]


def validate(db, quote, user):
    row = db.execute("""SELECT state,digest,cents,actor,location,register FROM clover_sales
        WHERE checkout_key=?""",(quote["checkout_key"],)).fetchone()
    return row and tuple(row) == ("approved",quote["context_hash"],quote["amount_cents"],user.id,user.location,user.register)


def link(db, key, entity, *, payment_id=None):
    row = db.execute("""SELECT p.id,c.external_id FROM payments p JOIN clover_sales c
        ON c.checkout_key=? AND c.location=p.collection_location_id AND c.register=p.register_id
        WHERE p.entity_id=? AND p.method='credit_card' AND round(p.amount*100)=c.cents
        AND c.state='approved' AND (? IS NULL OR p.id=?)""",(key,entity,payment_id,payment_id)).fetchall()
    if len(row) != 1:
        raise ValueError("Clover approval does not match the recorded payment.")
    db.execute("UPDATE clover_card_display SET payment_id=? WHERE external_id=? AND payment_id IS NULL",
               (row[0][0], row[0][1]))
    db.execute("UPDATE clover_sales SET state='posted',payment_id=?,draft='{}' WHERE checkout_key=?", (row[0][0],key))
