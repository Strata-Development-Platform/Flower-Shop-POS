"""Administrator previews and targeted metadata repairs with local safety backups."""
import base64
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import payment_details as details, payment_types, staff
    from .request_payloads import json_object
else:
    import payment_details as details
    import payment_types
    import staff
    from request_payloads import json_object


ROOT = "/api/admin/payment-repairs"
MAX_REQUEST = 128 * 1024
TOKEN_SECONDS = 600
KEY = re.compile(r"[a-f0-9]{64}")
BACKUP_ID = re.compile(r"[a-f0-9]{32}")
# This registry describes host-local files, like printer devices and sessions.
# Business ZIPs retain repairs/audits; they do not copy these SQLite files or
# restore host-local download references onto a different server.
BACKUPS = """CREATE TABLE IF NOT EXISTS payment_repair_backups (
    id TEXT PRIMARY KEY, repair_key TEXT NOT NULL, action TEXT NOT NULL,
    sha256 TEXT NOT NULL, created_at TEXT NOT NULL, created_by TEXT NOT NULL
)"""


def failure(message, status):
    return JSONResponse({"error": message}, status)


def backup_root(pos):
    return Path(os.environ.get("POS_PAYMENT_REPAIR_BACKUPS", str(Path(pos.DB).resolve().parent / "payment-repair-backups")))


def create_backup(db, pos):
    root = backup_root(pos)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise OSError("Invalid safety backup directory")
    os.chmod(root, 0o700)
    identifier = secrets.token_hex(16)
    path = root / (identifier + ".sqlite")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    try:
        deadline = time.monotonic() + 20

        def progress(*_):
            if time.monotonic() > deadline:
                raise OSError("Safety backup timed out")

        with closing(sqlite3.connect(path)) as copy:
            db.backup(copy, pages=256, progress=progress, sleep=0.1)
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or copy.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("The safety backup failed validation. No repair was applied.")
        with path.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        return identifier, path, checksum
    except Exception:
        path.unlink(missing_ok=True)
        raise


def sign(pos, request, action, fingerprint):
    user = staff.CURRENT.get()
    payload = details.canonical({"action": action, "fingerprint": fingerprint, "staff": user.id,
        "session": hashlib.sha256(request.cookies.get(pos.COOKIE, "").encode()).hexdigest(),
        "expires": int(time.time()) + TOKEN_SECONDS, "nonce": secrets.token_hex(16)}).encode()
    encoded = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    signature = hmac.new(pos.SECRET, b"payment-repair-preview:" + payload, "sha256").hexdigest()
    return encoded + "." + signature


def verify(pos, request, token, action, fingerprint):
    try:
        if not isinstance(token, str) or len(token) > 2048:
            raise ValueError
        encoded, signature = token.split(".")
        payload = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        expected = hmac.new(pos.SECRET, b"payment-repair-preview:" + payload, "sha256").hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        record = json.loads(payload)
        if (record["action"] != action or record["fingerprint"] != fingerprint
                or record["staff"] != staff.CURRENT.get().id or record["expires"] < time.time()
                or record["session"] != hashlib.sha256(request.cookies.get(pos.COOKIE, "").encode()).hexdigest()):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(409, "Preview expired or changed. Preview and review the details again.") from None


def packet_plan(packet):
    if (not isinstance(packet, dict) or not isinstance(packet.get("plan"), dict)
            or packet.get("reviewed_sha256") != details.digest(packet["plan"])):
        raise ValueError("Choose the reviewed payment repair JSON file containing its plan and checksum.")
    if not isinstance(packet["plan"].get("evidence"),dict) or not isinstance(packet["plan"].get("review"),dict):
        raise ValueError("The repair file is incomplete. Choose the reviewed payment repair JSON file.")
    return packet["plan"]


def validate_plan(db, packet):
    plan = packet_plan(packet)
    current = details.prepare(db, plan.get("evidence", {}), plan.get("review", {}))
    if current != plan:
        raise ValueError("The payment changed since this file was reviewed. Obtain a fresh source comparison; do not edit the file to force it through.")
    if details.exists(db,"payment_detail_repairs") and db.execute(
            "SELECT 1 FROM payment_detail_repairs WHERE payment_id=? AND active_slot=1 AND repair_key<>?",
            (plan["payment_id"],details.digest(plan))).fetchone():
        raise ValueError("This payment already has verified details. Review its history and reversal before applying a different repair.")
    return plan


def view(db, plan=None, *, repair=None):
    if repair is not None:
        entity_id,payment_id=repair["entity_id"],repair["payment_id"]
        key=repair["repair_key"]
        verified={k:repair[k] for k in ("business_date","method","check_number")}
        note=""
    else:
        entity_id,payment_id=plan["entity_id"],plan["payment_id"]
        key=details.digest(plan)
        event=plan["evidence"]["payments"][0]
        verified={"business_date":event["paid_on"],"method":event["method"],"check_number":event.get("check_number")}
        note=plan["review"]["note"]
    order = db.execute("SELECT increment_id,customer_name FROM orders WHERE entity_id=?", (entity_id,)).fetchone()
    payment = db.execute("SELECT amount,method,paid_at,check_number FROM payments WHERE id=?", (payment_id,)).fetchone()
    return {"repair_key": key, "entity_id": entity_id,
            "invoice": order["increment_id"], "customer": order["customer_name"],
            "amount": payment["amount"], "original": {**dict(payment),"method_label":payment_types.label(db,payment["method"])},
            "verified": verified, "review_note":note}


def repair_row(db, key):
    if not isinstance(key, str) or not KEY.fullmatch(key) or not details.exists(db, "payment_detail_repairs"):
        raise ValueError("Payment detail repair was not found.")
    row = db.execute("SELECT * FROM payment_detail_repairs WHERE repair_key=?", (key,)).fetchone()
    if not row:
        raise ValueError("Payment detail repair was not found.")
    return dict(row)


def backup_link(db, key, pos):
    if not details.exists(db, "payment_repair_backups"):
        return None
    for row in db.execute("SELECT id FROM payment_repair_backups WHERE repair_key=? ORDER BY created_at DESC,rowid DESC", (key,)):
        if BACKUP_ID.fullmatch(row[0]):
            path = backup_root(pos) / (row[0] + ".sqlite")
            try:
                if path.is_file() and not path.is_symlink():
                    return ROOT + "/backups/" + row[0]
            except OSError:
                continue
    return None


def change(pos, request, body, action):
    actor = staff.actor()
    with closing(pos.get_rw()) as db:
        db.execute("PRAGMA busy_timeout=1000")
        if action == "apply":
            plan = packet_plan(body.get("packet"))
            key = details.digest(plan)
            verify(pos, request, body.get("preview_token"), action, key)
            previous = db.execute("SELECT active_slot FROM payment_detail_repairs WHERE repair_key=?", (key,)).fetchone() if details.exists(db, "payment_detail_repairs") else None
            if previous:
                return {"status": "already_applied" if previous[0] else "already_reversed", "backup_url": backup_link(db,key,pos)}
            validate_plan(db, body["packet"])
        else:
            key = body.get("repair_key")
            row = repair_row(db,key)
            verify(pos, request, body.get("preview_token"), action, body.get("state_sha256"))
            if not row["active_slot"]:
                return {"status": "already_reversed", "backup_url": backup_link(db,key,pos)}
            if details.digest(row) != body.get("state_sha256"):
                raise ValueError("The repair changed since preview. Review the reversal again.")

        identifier, path, checksum = create_backup(db, pos)
        finished = False
        try:
            def authorize(locked):
                current = staff.session(locked, request.cookies.get(pos.COOKIE))
                if (not current or not current.admin or current.must_change_password
                        or current.id != staff.CURRENT.get().id):
                    raise HTTPException(403, "Sign in as an administrator again before changing payment details.")
                if action == "reverse" and details.digest(repair_row(locked,key)) != body.get("state_sha256"):
                    raise ValueError("The repair changed since preview. Review the reversal again.")

            def register(locked, repair_key, stamp):
                locked.execute(BACKUPS)
                locked.execute("INSERT INTO payment_repair_backups VALUES(?,?,?,?,?,?)",
                               (identifier,repair_key,action,checksum,stamp,actor))

            if action == "apply":
                result = details.apply(db, plan, key, actor, authorize=authorize, before_commit=register)
            else:
                result = details.reverse(db, key, actor, authorize=authorize, before_commit=register)
            finished = result["status"] in {"applied", "reversed"}
            result["backup_url"] = backup_link(db,key,pos)
            return result
        finally:
            if not finished:
                path.unlink(missing_ok=True)


def install(pos):
    async def authorize(request):
        denied = await pos.guard(request)
        if denied is not None:
            return denied
        if pos.DEMO_MODE or not staff.CURRENT.get().admin:
            return failure("Owner or administrator access is required.",403)
        return None

    async def execute(request, operation):
        if (denied := await authorize(request)) is not None:
            return denied
        body = await json_object(request,MAX_REQUEST)
        return await run_in_threadpool(operation,body)

    @pos.app.get(ROOT)
    async def payment_repair_history(request: Request):
        if (denied := await authorize(request)) is not None:
            return denied
        def read():
            with closing(pos.get_db()) as db:
                db.execute("BEGIN")
                if not details.exists(db,"payment_detail_repairs"):
                    return {"rows": [], "max_file_bytes": MAX_REQUEST//2}
                rows=[]
                for row in db.execute("""SELECT r.*,o.increment_id,o.customer_name,p.amount FROM payment_detail_repairs r
                    JOIN orders o USING(entity_id) JOIN payments p ON p.id=r.payment_id
                    ORDER BY r.verified_at DESC,r.rowid DESC LIMIT 100"""):
                    rows.append({"repair_key":row["repair_key"],"invoice":row["increment_id"],"entity_id":row["entity_id"],
                        "amount":row["amount"],"business_date":row["business_date"],"method":row["method"],"check_number":row["check_number"],
                        "verified_at":row["verified_at"],"verified_by":row["verified_by"],"reversed_at":row["reversed_at"],
                        "status":"Reversed" if not row["active_slot"] else "Applied" if details.active(db,payment_id=row["payment_id"]) else "Needs review",
                        "backup_url":backup_link(db,row["repair_key"],pos)})
                return {"rows":rows,"max_file_bytes":MAX_REQUEST//2}
        return await run_in_threadpool(read)

    @pos.app.post(ROOT+"/preview")
    async def payment_repair_preview(request: Request):
        def preview(body):
            with closing(pos.get_db()) as db:
                db.execute("BEGIN")
                plan=validate_plan(db,body.get("packet"))
                result=view(db,plan)
                previous=db.execute("SELECT active_slot FROM payment_detail_repairs WHERE repair_key=?",(details.digest(plan),)).fetchone() if details.exists(db,"payment_detail_repairs") else None
                if previous:
                    return {"status":"already_applied" if previous[0] else "already_reversed", "backup_url":backup_link(db,details.digest(plan),pos)}
                return {**result,"preview_token":sign(pos,request,"apply",details.digest(plan))}
        return await safely(request,preview)

    @pos.app.post(ROOT+"/apply")
    async def payment_repair_apply(request: Request):
        return await safely(request,lambda body:change(pos,request,body,"apply"))

    @pos.app.post(ROOT+"/reverse/preview")
    async def payment_repair_reverse_preview(request: Request):
        def preview(body):
            with closing(pos.get_db()) as db:
                db.execute("BEGIN")
                row=repair_row(db,body.get("repair_key"))
                if not row["active_slot"]:
                    raise ValueError("These details have already been reversed.")
                fingerprint=details.digest(row)
                return {**view(db,repair=row),"state_sha256":fingerprint,
                        "preview_token":sign(pos,request,"reverse",fingerprint)}
        return await safely(request,preview)

    @pos.app.post(ROOT+"/reverse")
    async def payment_repair_reverse(request: Request):
        return await safely(request,lambda body:change(pos,request,body,"reverse"))

    async def safely(request,operation):
        try:
            return await execute(request,operation)
        except HTTPException:
            raise
        except ValueError as exc:
            return failure(str(exc),409)
        except (KeyError,TypeError,RecursionError):
            return failure("The repair file is incomplete or unsupported. Choose the reviewed repair JSON file.",400)
        except sqlite3.IntegrityError:
            return failure("This payment already has verified details or conflicting records. Refresh the history and review it.",409)
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                return failure("The POS is busy. No repair was applied; preview and try again shortly.",409)
            pos.LOGGER.exception("Payment repair database operation failed")
            return failure("The POS could not complete this repair. No financial records were changed.",500)
        except OSError:
            pos.LOGGER.exception("Payment repair safety backup failed")
            return failure("The safety backup could not be saved. No repair was applied. Check available disk space and server permissions.",500)
        except sqlite3.Error:
            pos.LOGGER.exception("Payment repair database validation failed")
            return failure("The POS could not validate this repair. Refresh and review the records before trying again.",500)

    @pos.app.get(ROOT+"/backups/{backup_id}")
    async def payment_repair_backup(request: Request,backup_id:str):
        if (denied := await authorize(request)) is not None:
            return denied
        def find():
            if not BACKUP_ID.fullmatch(backup_id):
                return None
            with closing(pos.get_db()) as db:
                if not details.exists(db,"payment_repair_backups"):
                    return None
                row=db.execute("SELECT sha256,action FROM payment_repair_backups WHERE id=?",(backup_id,)).fetchone()
            path=backup_root(pos)/(backup_id+".sqlite")
            if not row or not path.is_file() or path.is_symlink():
                return None
            with path.open("rb") as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=row["sha256"]:
                    return None
            return path,row["action"]
        try:
            found=await run_in_threadpool(find)
        except OSError:
            found=None
        if not found:
            return failure("The safety backup is unavailable on this server.",404)
        path,action=found
        return FileResponse(path,filename=f"payment-details-before-{action}-{backup_id[:8]}.sqlite",
                            media_type="application/vnd.sqlite3",headers={"Cache-Control":"private, no-store"})
