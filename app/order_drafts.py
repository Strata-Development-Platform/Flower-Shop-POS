"""Unfinished counter orders; never create a ticket or payment until checkout."""
import json
import re
import uuid

SCHEMA = """CREATE TABLE IF NOT EXISTS order_intake_drafts (
    draft_id TEXT PRIMARY KEY, staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    revision INTEGER NOT NULL CHECK(revision>0), payload TEXT NOT NULL,
    updated_at TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0,1))
)"""
FIELDS = {
    "f-request", "f-fulfillment", "f-ddate", "f-pickup-time", "f-fsn", "f-suffix",
    "intake-designer", "intake-employee", "f-sender", "f-sender-phone", "f-sender-attention", "f-sender-email",
    "f-phone-home", "f-phone-cell", "f-recipient", "f-recipient-phone", "f-recipient-email",
    "f-address-type", "f-occasion", "f-instructions", "f-card", "f-ack",
    "f-delivery", "f-wireoutfee", "f-tip", "f-tax-exempt-id", "f-order-discount",
    "f-order-discount-mode", "write-off-category", "write-off-reason",
} | {prefix + "-" + key for prefix in ("f-address", "f-sender-address")
     for key in ("company", "street", "unit", "city", "state", "postal", "country")}
ITEM_FIELDS = {"name", "qty", "price", "discount", "sku", "product_id", "category", "variant", "recipe"}

def validate_key(key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("Invalid draft reference.")

def validate(payload):
    if not isinstance(payload, dict) or set(payload) != {"fields", "items", "customer_id",
            "tax_exempt", "tax_edited", "ack_edited", "delivery_fee_override"}:
        raise ValueError("Invalid order draft.")
    fields, items = payload["fields"], payload["items"]
    if not isinstance(fields, dict) or set(fields) - FIELDS or any(
            not isinstance(v, str) or len(v)>12000 for v in fields.values()):
        raise ValueError("Invalid draft fields.")
    if not isinstance(items,list) or len(items)>250 or any(not isinstance(i,dict) or
            set(i)-ITEM_FIELDS or any(type(v) not in (str,int,float,type(None)) or
            isinstance(v,str) and len(v)>12000 for v in i.values()) for i in items):
        raise ValueError("Invalid draft items.")
    for key in ("tax_exempt", "tax_edited", "ack_edited", "delivery_fee_override"):
        if type(payload[key]) is not bool:
            raise ValueError("Invalid draft flag.")
    cid=payload["customer_id"]
    if cid is not None and (type(cid) is not int or cid<1):
        raise ValueError("Invalid customer reference.")
    raw=json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False)
    if len(raw.encode())>128*1024:
        raise ValueError("Draft is too large.")
    return raw

def scope(row,user):
    return row and (row["staff_id"],row["location_id"])==(user.id,user.location)

def posted(db,key):
    return db.execute("SELECT 1 FROM checkout_requests WHERE request_key=?",(key,)).fetchone() is not None

def payment_pending(db,key):
    return db.execute("""SELECT 1 FROM gateway_payment_attempts g WHERE checkout_key=? AND status<>'declined'
        AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x WHERE x.attempt_id=g.id)""",(key,)).fetchone() is not None

def read(db,key,user):
    validate_key(key)
    row=db.execute("SELECT * FROM order_intake_drafts WHERE draft_id=?",(key,)).fetchone()
    if not scope(row,user) or row["deleted"] or posted(db,key):
        raise LookupError("Draft not found.")
    if payment_pending(db,key):
        raise ValueError("A payment is pending for this draft. Use Recover previous card checkout before continuing.")
    return {"draft_id":key,"revision":row["revision"],"updated_at":row["updated_at"],"payload":json.loads(row["payload"])}

def save(db,key,user,revision,payload,stamp):
    validate_key(key)
    if type(revision) is not int or revision<0:
        raise ValueError("Invalid draft revision.")
    data=validate(payload)
    row=db.execute("SELECT * FROM order_intake_drafts WHERE draft_id=?",(key,)).fetchone()
    if posted(db,key) or payment_pending(db,key):
        raise ValueError("Checkout has started for this draft. Review the existing payment before editing.")
    if row:
        if not scope(row,user) or row["deleted"]:
            raise LookupError("Draft not found.")
        if row["revision"]!=revision:
            # A lost response can safely be retried with the identical payload.
            if row["revision"]==revision+1 and row["payload"]==data:
                return {"draft_id":key,"revision":row["revision"],"updated_at":row["updated_at"]}
            raise ValueError("This draft changed in another window. Reopen it from Draft Orders.")
        declined=db.execute("SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=? AND status='declined'",(key,)).fetchone()
        rejected=db.execute("SELECT 1 FROM gateway_checkout_history WHERE checkout_key=? AND rejected_at IS NOT NULL",(key,)).fetchone()
        if declined or rejected or db.execute("SELECT 1 FROM gateway_checkout_resolutions WHERE checkout_key=?", (key,)).fetchone():
            # Both a confirmed decline and a fenced, unsent checkout require a fresh key.
            new_key=uuid.uuid4().hex
            db.execute("UPDATE order_intake_drafts SET deleted=1,payload='{}',revision=revision+1 WHERE draft_id=?",(key,))
            db.execute("INSERT INTO order_intake_drafts VALUES (?,?,?,?,?,?,0)",
                       (new_key,user.id,user.location,1,data,stamp))
            return {"draft_id":new_key,"revision":1,"updated_at":stamp}
        if row["payload"]==data:
            return {"draft_id":key,"revision":row["revision"],"updated_at":row["updated_at"]}
        db.execute("UPDATE order_intake_drafts SET revision=?,payload=?,updated_at=? WHERE draft_id=?",
                   (revision+1,data,stamp,key))
    else:
        if revision!=0:
            raise LookupError("Draft not found.")
        db.execute("INSERT INTO order_intake_drafts VALUES (?,?,?,?,?,?,0)",
                   (key,user.id,user.location,1,data,stamp))
    return {"draft_id":key,"revision":revision+1,"updated_at":stamp}

def list_for(db,user):
    rows=db.execute("""SELECT d.*,l.name location_name,s.name employee_name FROM order_intake_drafts d
        JOIN locations l ON l.id=d.location_id JOIN staff_accounts s ON s.id=d.staff_id
        WHERE d.staff_id=? AND d.location_id=? AND NOT d.deleted
          AND NOT EXISTS (SELECT 1 FROM checkout_requests q WHERE q.request_key=d.draft_id)
        ORDER BY d.updated_at DESC,d.draft_id""",(user.id,user.location))
    out=[]
    for row in rows:
        payload=json.loads(row["payload"])
        fields=payload["fields"]
        out.append({"draft_id":row["draft_id"],"revision":row["revision"],"updated_at":row["updated_at"],
            "location_name":row["location_name"],"employee_name":row["employee_name"],
            "customer_name":fields.get("f-sender",""),"fulfillment":fields.get("f-fulfillment",""),
            "fulfillment_date":fields.get("f-ddate",""),"item_count":len(payload["items"]),
            "payment_pending":payment_pending(db,row["draft_id"])})
    return out

def delete(db,key,user,revision):
    data=read(db,key,user)
    if type(revision) is not int or data["revision"]!=revision:
        raise ValueError("This draft changed. Reload Draft Orders.")
    # Preserve the key as a tombstone; a stale browser must not recreate or complete it.
    db.execute("UPDATE order_intake_drafts SET deleted=1,payload='{}',revision=revision+1 WHERE draft_id=?",(key,))

def checkout(db,key,revision,user):
    row=db.execute("SELECT * FROM order_intake_drafts WHERE draft_id=?",(key,)).fetchone() if key else None
    if row is None:
        if revision is not None:
            raise ValueError("Draft not found. Reopen Draft Orders.")
        return
    if not scope(row,user) or row["deleted"] or type(revision) is not int or revision!=row["revision"]:
        raise ValueError("This draft changed or was removed. Reopen Draft Orders before checkout.")
