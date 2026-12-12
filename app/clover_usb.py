"""Authenticated USB work for a paired Windows register. All writes share the caller's transaction."""
import re
import time

if __package__:
    from . import inventory_reservations
else:
    import inventory_reservations


def enqueue(db, sale, terminal, raid, device_hash):
    db.execute("""CREATE TABLE IF NOT EXISTS clover_usb_jobs(
        external_id TEXT PRIMARY KEY REFERENCES clover_sales(external_id), terminal TEXT NOT NULL,
        device_hash TEXT NOT NULL, raid TEXT NOT NULL, created INTEGER NOT NULL,
        claimed INTEGER NOT NULL DEFAULT 0, next_check INTEGER NOT NULL DEFAULT 0)""")
    db.execute("INSERT INTO clover_usb_jobs(external_id,terminal,raid,device_hash,created) VALUES(?,?,?,?,?)",
               (sale["external_id"],terminal,raid,device_hash,int(time.time())))


def unresolved(db, terminal):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='clover_usb_jobs'").fetchone():
        return False
    return db.execute("""SELECT 1 FROM clover_usb_jobs j JOIN clover_sales s USING(external_id)
                         WHERE j.terminal=? AND s.state IN ('pending','approved') LIMIT 1""",
                      (terminal,)).fetchone() is not None


def reject(db, sale, state):
    db.execute("UPDATE clover_sales SET state=?,draft='{}' WHERE external_id=? AND state='pending'",
               (state,sale["external_id"]))
    hold = "card:" + sale["checkout_key"]
    if db.execute("SELECT 1 FROM inventory_reservations WHERE request_key=? AND state='reserved'",(hold,)).fetchone():
        inventory_reservations.settle(db,hold,"release")


def expire(db, sale):
    expired = db.execute("SELECT 1 FROM clover_usb_jobs WHERE external_id=? AND claimed=0 AND created<?",
                         (sale["external_id"],int(time.time())-60)).fetchone()
    if expired:
        reject(db,sale,"rejected")
    return bool(expired)


def claim(db, device):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='clover_usb_jobs'").fetchone():
        return None
    now = int(time.time())
    sale = db.execute("""SELECT s.*,j.claimed,j.raid FROM clover_usb_jobs j JOIN clover_sales s USING(external_id)
        WHERE j.terminal=? AND j.device_hash=? AND s.state='pending' AND j.next_check<=?
        ORDER BY j.created LIMIT 1""",(device["terminal_id"],device["device_hash"],now)).fetchone()
    if not sale or expire(db,sale):
        return None
    db.execute("UPDATE clover_usb_jobs SET claimed=1,next_check=? WHERE external_id=?", (now+150,sale["external_id"]))
    return {"action":"lookup" if sale["claimed"] else "sale","id":sale["external_id"],"amount":sale["cents"],
            "serial":sale["device"],"merchant":sale["merchant"],"raid":sale["raid"],"register":str(sale["register"])}


def complete(db, device, data):
    sale = db.execute("""SELECT s.* FROM clover_sales s JOIN clover_usb_jobs j USING(external_id)
        WHERE j.external_id=? AND j.terminal=? AND j.device_hash=? AND j.claimed=1""",
        (data.get("id"),device["terminal_id"],device["device_hash"])).fetchone()
    if not sale:
        raise ValueError("Unknown USB payment for this connector.")
    if sale["state"] != "pending":
        return
    state = data.get("state")
    if state == "approved":
        if (type(data.get("amount")) is not int or data["amount"] != sale["cents"]
                or re.fullmatch(r"[A-Za-z0-9]{13}",str(data.get("payment",""))) is None):
            raise ValueError("USB payment does not match the reviewed amount.")
        db.execute("UPDATE clover_sales SET state='approved',provider_id=? WHERE external_id=?",
                   (data["payment"],sale["external_id"]))
    elif state in ("rejected","declined"):
        reject(db,sale,state)
    elif state == "pending":
        db.execute("UPDATE clover_usb_jobs SET next_check=? WHERE external_id=?", (int(time.time())+8,sale["external_id"]))
    else:
        raise ValueError("Unknown USB payment state.")
