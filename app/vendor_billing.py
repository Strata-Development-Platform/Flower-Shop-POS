"""Shop vendor invoices and spending, separate from imported service billing."""
from calendar import monthrange
from contextlib import closing
import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import io
import json
import re
import sqlite3

from fastapi import Request
from fastapi.responses import JSONResponse, Response

if __package__:
    from . import financials
else:
    import financials

VENDORS_SCHEMA = """CREATE TABLE IF NOT EXISTS vendors (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
    contact TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"""
INVOICES_SCHEMA = """CREATE TABLE IF NOT EXISTS vendor_invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL REFERENCES vendors(id),
    location_id INTEGER NOT NULL REFERENCES locations(id), number TEXT NOT NULL, number_key TEXT NOT NULL,
    invoice_date TEXT NOT NULL, due_date TEXT, description TEXT NOT NULL DEFAULT '',
    total_cents INTEGER NOT NULL CHECK(total_cents>0), paid_cents INTEGER NOT NULL DEFAULT 0
      CHECK(paid_cents>=0 AND paid_cents<=total_cents), request_key TEXT NOT NULL UNIQUE,
    version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    voided_at TEXT, void_reason TEXT)"""


def migrate(db):
    db.execute(VENDORS_SCHEMA)
    db.execute(INVOICES_SCHEMA)
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS vendor_invoice_reference ON vendor_invoices(vendor_id,number_key) WHERE voided_at IS NULL")
    db.execute("CREATE INDEX IF NOT EXISTS vendor_invoice_period ON vendor_invoices(location_id,invoice_date,vendor_id)")


def text(body, key, limit, *, required=False):
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise ValueError(f"Enter valid {key.replace('_', ' ')} (up to {limit} characters).")
    value = value.strip()
    if required and not value:
        raise ValueError(f"Enter the {key.replace('_', ' ')}.")
    return value


def day(value, label):
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(f"Enter a valid {label}.") from None
    return value


def money(value, label, *, positive=False):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > Decimal("999999999.99") or amount * 100 != (amount * 100).to_integral_value():
            raise ValueError
        cents = int(amount * 100)
        if positive and not cents:
            raise ValueError
        return cents
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        raise ValueError(f"Enter a valid {label} with up to two decimal places.") from None


def vendor_fields(body):
    fields = {key: text(body, key, limit, required=key == "name") for key, limit in
              (("name", 160), ("contact", 160), ("phone", 60), ("email", 254), ("address", 1000), ("notes", 2000))}
    fields["name_key"] = " ".join(fields["name"].casefold().split())
    return fields


def invoice_fields(body):
    if type(body.get("vendor_id")) is not int or not 0 < body["vendor_id"] < 2**63:
        raise ValueError("Choose a vendor.")
    number = text(body, "number", 120, required=True)
    invoice_date = day(body.get("invoice_date"), "invoice date")
    due = day(body["due_date"], "due date") if body.get("due_date") else None
    if due and due < invoice_date:
        raise ValueError("The due date cannot be before the invoice date.")
    total = money(body.get("total_amount"), "invoice total", positive=True)
    paid = money(body.get("paid_amount", "0"), "amount paid")
    if paid > total:
        raise ValueError("The amount paid cannot exceed the invoice total.")
    return {"vendor_id": body["vendor_id"], "number": number, "number_key": number.casefold(),
            "invoice_date": invoice_date, "due_date": due, "description": text(body, "description", 2000),
            "total_cents": total, "paid_cents": paid}


def period_dates(params):
    period = params.get("period", "monthly")
    anchor = date.fromisoformat(day(params.get("date") or datetime.now(financials.SHOP_TIME).date().isoformat(), "report date"))
    if period == "daily":
        start = end = anchor
    elif period == "monthly":
        start, end = anchor.replace(day=1), anchor.replace(day=monthrange(anchor.year, anchor.month)[1])
    elif period == "quarterly":
        month = (anchor.month - 1) // 3 * 3 + 1
        start = anchor.replace(month=month, day=1)
        end = anchor.replace(month=month + 2, day=monthrange(anchor.year, month + 2)[1])
    elif period == "yearly":
        start, end = anchor.replace(month=1, day=1), anchor.replace(month=12, day=31)
    else:
        raise ValueError("Choose Daily, Monthly, Quarterly or Yearly.")
    return start.isoformat(), end.isoformat()


def public_invoice(row):
    result = dict(row)
    result.update(total_amount=row["total_cents"] / 100, paid_amount=row["paid_cents"] / 100,
                  outstanding_amount=(row["total_cents"] - row["paid_cents"]) / 100,
                  status="Voided" if row["voided_at"] else "Paid" if row["paid_cents"] == row["total_cents"] else "Part paid" if row["paid_cents"] else "Unpaid")
    return result


def report(db, params, location, *, export=False):
    start, end = period_dates(params)
    vendor = params.get("vendor_id")
    if vendor:
        if not str(vendor).isdigit() or not 0 < int(vendor) < 2**63:
            raise ValueError("Choose a vendor.")
        vendor = int(vendor)
        if not db.execute("SELECT 1 FROM vendors WHERE id=?", (vendor,)).fetchone():
            raise ValueError("Vendor not found.")
    query = str(params.get("q") or "").strip()
    if len(query) > 200:
        raise ValueError("Search with up to 200 characters.")
    rows = [public_invoice(row) for row in db.execute("""SELECT i.*,v.name AS vendor_name,l.name AS location_name
        FROM vendor_invoices i JOIN vendors v ON v.id=i.vendor_id JOIN locations l ON l.id=i.location_id
        WHERE i.invoice_date BETWEEN ? AND ? AND (? IS NULL OR i.location_id=?)
        AND (? IS NULL OR i.vendor_id=?) AND (? OR i.voided_at IS NULL)
        AND (?='' OR instr(lower(v.name || ' ' || i.number || ' ' || i.description),lower(?))>0)
        ORDER BY i.invoice_date DESC,i.id DESC""",
        (start, end, location, location, vendor or None, vendor or None, params.get("include_voided") == "1", query, query))]
    groups = {}
    totals = {"total_cents": 0, "paid_cents": 0, "outstanding_cents": 0, "invoice_count": 0}
    for row in rows:
        if row["voided_at"]:
            continue
        group = groups.setdefault(row["vendor_id"], {"vendor_id": row["vendor_id"], "vendor_name": row["vendor_name"], **dict.fromkeys(totals, 0)})
        values = {"total_cents": row["total_cents"], "paid_cents": row["paid_cents"],
                  "outstanding_cents": row["total_cents"] - row["paid_cents"], "invoice_count": 1}
        for key, value in values.items():
            totals[key] += value
            group[key] += value
    return {"from": start, "to": end, "period": params.get("period", "monthly"), "location_id": location,
            "basis": "Spending uses invoice date and includes the full entered invoice total, including tax and shipping. Paid and outstanding amounts describe those invoices, not payments made during the period. Voided invoices are excluded from totals.",
            "totals": totals, "by_vendor": sorted(groups.values(), key=lambda r: (-r["total_cents"], r["vendor_name"].casefold())),
            **({"rows": rows, "total": len(rows)} if export else financials.page_rows(rows, params))}


def export_csv(data):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Vendor", "Invoice", "Invoice date", "Due date", "Location", "Total", "Paid", "Outstanding", "Status", "Description"])
    for row in data["rows"]:
        values = [row[key] for key in ("vendor_name", "number", "invoice_date", "due_date", "location_name", "total_amount", "paid_amount", "outstanding_amount", "status", "description")]
        writer.writerow(["'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else value for value in values])
    return output.getvalue()


def install(pos):
    def error(message, status=400):
        return JSONResponse({"error": message}, status)

    def find_invoice(db, invoice_id):
        if type(invoice_id) is not int or not 0 < invoice_id < 2**63:
            raise LookupError("Vendor invoice not found at this location.")
        row = db.execute("""SELECT i.*,v.name AS vendor_name,l.name AS location_name FROM vendor_invoices i
            JOIN vendors v ON v.id=i.vendor_id JOIN locations l ON l.id=i.location_id
            WHERE i.id=? AND (? IS NULL OR i.location_id=?)""", (invoice_id, pos.branch_id(), pos.branch_id())).fetchone()
        if row is None:
            raise LookupError("Vendor invoice not found at this location.")
        return row

    @pos.app.get("/api/vendor-billing/vendors")
    async def vendor_list(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM vendors ORDER BY name COLLATE NOCASE,id")]

    @pos.app.post("/api/vendor-billing/vendors")
    @pos.app.put("/api/vendor-billing/vendors/{vendor_id}")
    async def vendor_save(request: Request, vendor_id: int = None):
        if denied := await pos.guard(request):
            return denied
        if vendor_id is not None and not 0 < vendor_id < 2**63:
            return error("Vendor not found.", 404)
        try:
            body = await pos.json_object(request, 8192)
            fields = vendor_fields(body)
            with closing(pos.get_rw()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT * FROM vendors WHERE id=?", (vendor_id,)).fetchone() if vendor_id else None
                if vendor_id and old is None:
                    return error("Vendor not found.", 404)
                if old and (type(body.get("version")) is not int or body["version"] != old["version"]):
                    return error("This vendor changed. Reopen it before saving.", 409)
                stamp = pos.now_iso()
                if old:
                    db.execute("UPDATE vendors SET " + ",".join(f"{key}=?" for key in fields) + ",updated_at=?,version=version+1 WHERE id=?", (*fields.values(), stamp, vendor_id))
                else:
                    vendor_id = db.execute("INSERT INTO vendors(" + ",".join(fields) + ",created_at,updated_at) VALUES(" + ",".join("?" for _ in range(len(fields) + 2)) + ")", (*fields.values(), stamp, stamp)).lastrowid
                pos.audit(db, "vendors", vendor_id, "edit" if old else "create", json.dumps(dict(old)) if old else None, json.dumps(fields))
                return dict(db.execute("SELECT * FROM vendors WHERE id=?", (vendor_id,)).fetchone())
        except (ValueError, sqlite3.IntegrityError) as exc:
            return error("A vendor with that name already exists." if isinstance(exc, sqlite3.IntegrityError) else str(exc), 409 if isinstance(exc, sqlite3.IntegrityError) else 400)

    @pos.app.get("/api/vendor-billing/invoices")
    @pos.app.get("/api/vendor-billing/export")
    async def vendor_report(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            exporting = request.url.path.endswith("/export")
            with closing(pos.get_db()) as db:
                db.execute("BEGIN")
                result = report(db, request.query_params, pos.branch_id(), export=exporting)
            if exporting:
                return Response(export_csv(result), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="vendor-invoices-{result["from"]}-{result["to"]}.csv"'})
            return result
        except ValueError as exc:
            return error(str(exc))

    @pos.app.get("/api/vendor-billing/invoices/{invoice_id}")
    async def vendor_invoice_detail(invoice_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            with closing(pos.get_db()) as db:
                return public_invoice(find_invoice(db, invoice_id))
        except LookupError as exc:
            return error(str(exc), 404)

    @pos.app.post("/api/vendor-billing/invoices")
    @pos.app.put("/api/vendor-billing/invoices/{invoice_id}")
    async def vendor_invoice_save(request: Request, invoice_id: int = None):
        if denied := await pos.guard(request):
            return denied
        try:
            if pos.branch_id() is None:
                raise ValueError("Select the invoice's shop location before recording or editing it.")
            body = await pos.json_object(request, 8192)
            fields = invoice_fields(body)
            with closing(pos.get_rw()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM vendors WHERE id=?", (fields["vendor_id"],)).fetchone():
                    raise ValueError("Choose an existing vendor.")
                old = find_invoice(db, invoice_id) if invoice_id is not None else None
                if old and (old["voided_at"] or type(body.get("version")) is not int or body["version"] != old["version"]):
                    return error("This invoice changed or was voided. Reopen it before saving.", 409)
                stamp = pos.now_iso()
                if old:
                    db.execute("UPDATE vendor_invoices SET " + ",".join(f"{key}=?" for key in fields) + ",updated_at=?,version=version+1 WHERE id=?", (*fields.values(), stamp, invoice_id))
                else:
                    key = body.get("request_key")
                    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key):
                        raise ValueError("A unique invoice request reference is required.")
                    previous = db.execute("SELECT * FROM vendor_invoices WHERE request_key=?", (key,)).fetchone()
                    if previous:
                        if previous["location_id"] != pos.branch_id() or previous["voided_at"] or any(previous[k] != v for k, v in fields.items()):
                            return error("This invoice request was already used. Reopen the invoice before changing it.", 409)
                        return public_invoice(find_invoice(db, previous["id"]))
                    values = {**fields, "location_id": pos.branch_id(), "request_key": key, "created_at": stamp, "updated_at": stamp}
                    invoice_id = db.execute("INSERT INTO vendor_invoices(" + ",".join(values) + ") VALUES(" + ",".join("?" for _ in values) + ")", tuple(values.values())).lastrowid
                pos.audit(db, "vendor_invoices", invoice_id, "edit" if old else "create", json.dumps(dict(old)) if old else None, json.dumps(fields))
                return public_invoice(find_invoice(db, invoice_id))
        except LookupError as exc:
            return error(str(exc), 404)
        except sqlite3.IntegrityError:
            return error("That vendor already has an active invoice with this number.", 409)
        except ValueError as exc:
            return error(str(exc))

    @pos.app.post("/api/vendor-billing/invoices/{invoice_id}/void")
    async def vendor_invoice_void(invoice_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await pos.json_object(request, 8192)
            reason = text(body, "reason", 1000, required=True)
            if pos.branch_id() is None:
                raise ValueError("Select the invoice's shop location first.")
            with closing(pos.get_rw()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                old = find_invoice(db, invoice_id)
                if type(body.get("version")) is not int or body["version"] != old["version"] or old["voided_at"]:
                    return error("This invoice changed or was already voided. Reopen it first.", 409)
                stamp = pos.now_iso()
                db.execute("UPDATE vendor_invoices SET voided_at=?,void_reason=?,updated_at=?,version=version+1 WHERE id=?", (stamp, reason, stamp, invoice_id))
                pos.audit(db, "vendor_invoices", invoice_id, "void", json.dumps(dict(old)), reason)
                return {"ok": True}
        except LookupError as exc:
            return error(str(exc), 404)
        except ValueError as exc:
            return error(str(exc))
