"""POS terminal pairing, configuration and controlled print dispatch."""
import base64
from contextlib import closing
from html import escape
import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote, urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.routing import Match

if __package__:
    from . import clover_display, clover_usb, order_prints, terminal_print_profiles as profiles, terminal_print_queue as queue
    from .request_payloads import json_object
else:
    import clover_display, clover_usb, order_prints
    import terminal_print_profiles as profiles
    import terminal_print_queue as queue
    from request_payloads import json_object

ROOT = "/api/terminal-print"
ROUTES = {
    "print_view": None, "print_ticket_test": "ticket", "print_receivable_statement": "statement",
    "print_proposal_contract": "proposal", "preview_proposal_template": "proposal",
    "print_imported_payment": "receipt", "timeclock_request": "report",
}
STYLES = re.compile(r'<link\s+[^>]*href="(/static/[a-z-]+\.css)"[^>]*>', re.I)
IMAGES = re.compile(r'(\bsrc=")(/api/settings/shop-logo|/api/proposal/-?\d+/images/\d+)(")', re.I)
REPORT_CSS = "<style>" + order_prints.STYLE + "</style>"


def require_resolved_payment(db, terminal):
    if clover_usb.unresolved(db, terminal):
        raise HTTPException(409, "Finish or reconcile this terminal’s Clover payment before changing its pairing.")


def browser_settings(db, request):
    paired = queue.browser(db, request.cookies.get(queue.COOKIE))
    profile = profiles.get(db, paired["terminal_id"]) if paired is not None else None
    return paired, profile


def terminal_view(profile, paired):
    return {**profile, "paired": paired is not None and paired["device_hash"] is not None,
            "online": queue.online(paired), "installed": json.loads(paired["printers"]) if paired else []}


def paper(kind):
    if kind == "ticket":
        return "legal"
    if kind == "receipt":
        return "driver"
    return "letter"


def document(pos, request, data):
    path = data.get("path")
    if not isinstance(path, str) or len(path) > 500 or not path.startswith(("/print/", "/api/timeclock/print?")) or "\\" in path:
        raise HTTPException(400, "Choose a POS print document.")
    try:
        url = urlsplit(path)
    except ValueError:
        raise HTTPException(400, "Invalid print document.") from None
    scope = {**request.scope, "method": "GET", "path": unquote(url.path), "query_string": url.query.encode()}
    query = parse_qs(url.query)
    timesheet = url.path == "/api/timeclock/print"
    if not timesheet and (not set(query) <= {"format"} or query.get("format") not in (None, ["current"])):
        raise HTTPException(400, "Open archived originals in the browser.")
    for route in pos.app.router.routes:
        if getattr(route, "name", None) not in ROUTES or (route.name == "timeclock_request" and not timesheet):
            continue
        match, child = route.matches(scope)
        if match == Match.FULL:
            values = child["path_params"].copy()
            try:
                for name in ("eid", "pid"):
                    if name in values:
                        values[name] = int(values[name])
                        if not -(2 ** 63) <= values[name] < 2 ** 63:
                            raise ValueError
            except ValueError:
                break
            child["path_params"] = values
            kind = ROUTES[route.name] or values["view"]
            if kind not in {"ticket", "workorder", "invoice", "receipt", "statement", "proposal", "report"}:
                break
            if kind == "ticket" and route.name == "print_view":
                scope["query_string"] = b"format=current"
            return route, Request({**scope, **child}), values, kind
    raise HTTPException(400, "Choose a supported POS print document.")


def embed_assets(pos, db, html, proposal_id=None):
    def stylesheet(match):
        path = pos.APP / match[1].lstrip("/")
        if not path.is_file():
            return ""
        css = path.read_text(encoding="utf-8")
        if match[1] == "/static/card-fonts.css":
            # The Windows print view has no network access. Only inline the bundled font.
            font = "/static/fonts/great-vibes.woff2"
            data = (pos.APP / font.lstrip("/")).read_bytes()
            css = css.replace(font, "data:font/woff2;base64," + base64.b64encode(data).decode("ascii"))
        return "<style>" + css + "</style>"

    def image(match):
        src = match[2]
        if src == pos.shop_branding.LOGO_URL:
            logo = pos.shop_branding.read_logo(db)
            row = (logo["mime"], logo["data"]) if logo else None
        else:
            pid, iid = map(int, re.findall(r"-?\d+", src))
            row = db.execute("SELECT content_type,image FROM proposal_images WHERE proposal_id=? AND id=?",
                             (pid, iid)).fetchone() if pid == proposal_id else None
        if row and row[0] in ("image/png", "image/jpeg", "image/webp"):
            return match[1] + f"data:{row[0]};base64," + base64.b64encode(row[1]).decode() + match[3]
        return 'src=""'

    return IMAGES.sub(image, STYLES.sub(stylesheet, html))


def check_receipt_register(db, user, order, *, initial):
    if user.location is None or user.register is None:
        raise HTTPException(400, "Select a register before sending a thermal receipt.")
    if initial:
        original = db.execute("""SELECT coalesce(collection_location_id,1), register_id
                                 FROM payments WHERE entity_id=? ORDER BY id LIMIT 1""",
                              (order["entity_id"],)).fetchone()
        location, register = tuple(original) if original else (order["selling_location_id"] or 1, order["register_id"])
        if user.location != location or (register is not None and user.register != register):
            raise HTTPException(403, "Send the first receipt from the collecting register.")


def raw_receipt(pos, db, user, order, *, initial):
    check_receipt_register(db, user, order, initial=initial)
    settings = pos.read_settings(db, location=user.location, register=user.register)
    printer = pos.receipt_printing.configuration({**settings, "receipt_mode": "disabled"})
    cash = initial and db.execute("""SELECT 1 FROM payments WHERE entity_id=? AND source='clone'
                                     AND method='cash' AND amount>0""", (order["entity_id"],)).fetchone() is not None
    logo = pos.shop_branding.read_logo(db)
    return pos.receipt_printing.format_receipt(printer, settings, order, copy=bool(order and not initial),
                                               cash_drawer=cash, logo=logo["data"] if logo else None)


def install(pos):
    app = pos.app

    def tls(request):
        if request.url.scheme != "https":
            raise HTTPException(403, "Open the POS using its HTTPS address to use direct printing.")

    def find_terminal(db, terminal):
        try:
            profile = profiles.get(db, terminal)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not profile:
            raise HTTPException(404, "Terminal not found.")
        return profile

    def write_db():
        db = pos.get_rw()
        try:
            db.execute("BEGIN IMMEDIATE")
        except BaseException:
            db.close()
            raise
        return closing(db)

    @app.get(ROOT + "/status")
    async def terminal_print_status(request: Request):
        if pos.staff.CURRENT.get() is None:
            raise HTTPException(401, "Sign in again to print.")
        if request.url.scheme != "https":
            return {"mode": "standard"}
        try:
            with closing(pos.get_db()) as db:
                paired, profile = browser_settings(db, request)
                return terminal_view(profile, paired) if profile else {"mode": "standard"}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get(ROOT + "/setup/{terminal}")
    async def terminal_print_setup_status(terminal: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as db:
            profile = find_terminal(db, terminal)
            paired = db.execute("SELECT * FROM terminal_print_devices WHERE terminal_id=?", (profile["terminal_id"],)).fetchone()
            linked = queue.browser(db, request.cookies.get(queue.COOKIE))
            return {**terminal_view(profile, paired), "this_browser": bool(linked and linked["terminal_id"] == profile["terminal_id"])}

    @app.post(ROOT + "/setup/{terminal}")
    async def terminal_print_setup(terminal: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        tls(request)
        data = await json_object(request, 1024)
        with write_db() as db, db:
            profile = find_terminal(db, terminal)
            terminal = profile["terminal_id"]
            action = data.get("action")
            if action == "remove" and not pos.staff.CURRENT.get().admin:
                raise HTTPException(403, "Only an administrator can remove a terminal.")
            if action not in ("pair", "disconnect", "remove"):
                raise HTTPException(400, "Choose pairing, disconnection, or removal.")
            require_resolved_payment(db, terminal)
            if action == "remove":
                queue.sweep(db)
                if db.execute("""SELECT 1 FROM terminal_print_jobs WHERE terminal_id=?
                                 AND state IN ('queued','claimed') LIMIT 1""", (terminal,)).fetchone():
                    raise HTTPException(409, "Wait for the terminal’s print job to finish, then try again.")
                db.execute("DELETE FROM terminal_print_jobs WHERE terminal_id=?", (terminal,))
                db.execute("DELETE FROM terminal_print_devices WHERE terminal_id=?", (terminal,))
                db.execute("DELETE FROM terminal_print_profiles WHERE terminal_id=?", (terminal,))
                pos.audit(db, "terminal_print_profiles", terminal, "remove", profile["name"], None)
                return {"ok": True}
            if action == "disconnect":
                queue.disconnect(db, terminal)
                pos.audit(db, "terminal_print_profiles", terminal, "pairing", "connected", "disconnected")
                return {"ok": True}
            code, cookie = queue.begin_pair(db, terminal)
            pos.audit(db, "terminal_print_profiles", terminal, "pairing", None, "pairing requested")
            response = JSONResponse({"code": code, "expires_in": queue.PAIR_TTL})
            response.set_cookie(queue.COOKIE, cookie, secure=True, httponly=True, samesite="strict",
                                max_age=365 * 86400, path=ROOT)
            return response

    @app.get(ROOT + "/installer")
    async def terminal_print_installer(request: Request):
        if denied := await pos.guard(request):
            return denied
        installer = os.environ.get("POS_PRINT_CONNECTOR_INSTALLER") or str(
            pos.APP / "downloads" / "Flower-Shop-POS-Print-Connector.zip")
        if not Path(installer).is_file():
            raise HTTPException(404, "The Windows connector download has not been installed on the POS server.")
        return FileResponse(installer, filename="Flower-Shop-POS-Print-Connector.zip", media_type="application/zip")

    @app.post(ROOT + "/device/pair")
    async def terminal_print_device_pair(request: Request):
        tls(request)
        data = await json_object(request, 512)
        with write_db() as db, db:
            pending = queue.pairing_request(db, data.get("code"))
            if pending is None:
                raise HTTPException(401, "This pairing code is invalid or expired.")
            # A sale can start after a second browser has requested a pairing code.
            require_resolved_payment(db, pending["terminal_id"])
            return {"token": queue.complete_pair(db, pending)}

    @app.post(ROOT + "/device/poll")
    async def terminal_print_device_poll(request: Request):
        tls(request)
        data = await json_object(request, 160 * 1024)
        with write_db() as db, db:
            device = queue.device(db, request.headers.get("authorization", "").removeprefix("Bearer "))
            if not device:
                raise HTTPException(401, "Pair this print connector again.")
            terminal = device["terminal_id"]
            queue.sweep(db)
            try:
                queue.inventory(db, terminal, data.get("printers"))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            usb = {"clover":clover_usb.claim(db,device)} if data.get("clover_usb") is True else {}
            job = queue.claim(db, terminal) if not usb.get("clover") and profiles.get(db, terminal)["mode"] == "configured" else None
            check_idle = data.get("clover_idle") is True and "clover" in usb and not usb["clover"] and not job
            if check_idle and clover_usb.unresolved(db, terminal):
                usb["payment_pending"] = True
        if check_idle and not usb.get("payment_pending"):
            # Optional branding must never delay an issued sale, lookup or print job.
            usb["idle"] = await run_in_threadpool(clover_display.for_device, pos, device)
        return {**usb, "job": job}

    @app.post(ROOT + "/device/result")
    async def terminal_print_device_result(request: Request):
        tls(request)
        data = await json_object(request, 512)
        if data.get("type") == "clover_usb":
            with write_db() as db, db:
                device=queue.device(db, request.headers.get("authorization","").removeprefix("Bearer "))
                if not device:
                    raise HTTPException(401,"Pair the connector again.")
                try:
                    clover_usb.complete(db,device,data)
                except ValueError as exc:
                    raise HTTPException(400,str(exc)) from exc
                return {"ok":True}
        state = data.get("state")
        if state not in ("sent", "failed", "uncertain"):
            raise HTTPException(400, "Invalid print result.")
        job_id = data.get("id")
        if not isinstance(job_id, str):
            raise HTTPException(400, "Invalid print job.")
        with write_db() as db, db:
            device = queue.device(db, request.headers.get("authorization", "").removeprefix("Bearer "))
            if not device:
                raise HTTPException(401, "Pair this print connector again.")
            queue.sweep(db)
            job = db.execute("SELECT * FROM terminal_print_jobs WHERE id=? AND terminal_id=?",
                             (job_id, device["terminal_id"])).fetchone()
            if not job:
                raise HTTPException(404, "Print job not found.")
            if job["state"] == "claimed":
                queue.finish(db, job, state)
            return {"ok": True}

    @app.get(ROOT + "/jobs/{job_id}")
    async def terminal_print_job_status(job_id: str, request: Request):
        tls(request)
        user = pos.staff.CURRENT.get()
        if not user:
            raise HTTPException(401, "Sign in again to check printing.")
        with write_db() as db, db:
            paired, profile = browser_settings(db, request)
            if not profile:
                raise HTTPException(404, "Print terminal disconnected.")
            queue.sweep(db)
            job = db.execute("SELECT state FROM terminal_print_jobs WHERE id=? AND terminal_id=? AND staff_id=?",
                             (job_id, profile["terminal_id"], user.id)).fetchone()
            if not job:
                raise HTTPException(404, "Print job not found.")
            return {"state": job["state"]}

    @app.post(ROOT + "/jobs")
    async def terminal_print_enqueue(request: Request):
        tls(request)
        user = pos.staff.CURRENT.get()
        if not user:
            raise HTTPException(403, "Sign in with a POS role that can print.")
        data = await json_object(request, 1024 * 1024)
        key = data.get("key")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9-]{16,64}", key):
            raise HTTPException(400, "Invalid print request identifier.")
        copies = data.get("copies", 1)
        if type(copies) is not int or not 1 <= copies <= 5:
            raise HTTPException(400, "Choose one to five copies.")
        with closing(pos.get_db()) as db:
            _, profile = browser_settings(db, request)
            if not profile or profile["mode"] == "standard":
                return {"state": "standard"}
            existing = queue.previous(db, profile["terminal_id"], user.id, key)
            if existing:
                return dict(existing)
        if sum(data.get(field) is not None for field in ("test", "collection", "report", "path")) != 1:
            raise HTTPException(400, "Choose one document to print.")
        initial = data.get("initial") is True
        testing = data.get("test")
        order = None
        e_id = None
        ticket_id = None
        collection_id = data.get("collection")
        if collection_id is not None and (type(collection_id) is not int or collection_id < 1 or
                                          not user.allows("collect") or copies != 1):
            raise HTTPException(403, "Send the payment receipt from the collecting register.")
        if testing is not None:
            if not user.admin or not isinstance(testing, str) or testing not in profiles.DOCUMENT_TYPES:
                raise HTTPException(403, "An administrator can test configured printer assignments.")
            kind = testing
            html = "<!doctype html><title>Printer test</title><h1>Flower Shop POS</h1><p>" + escape(kind.title()) + " printer test</p>"
            if kind == "ticket":
                with closing(pos.get_db()) as db:
                    html = pos.order_ticket.calibration_ticket(pos.read_settings(db, branding=True))
        elif collection_id is not None:
            kind = "receipt"
            html = None
        elif isinstance(data.get("report"), str):
            if not pos.staff.authorized(user, "terminal_documents"):
                raise HTTPException(403, "This POS role cannot print reports.")
            kind = "report"
            html = "<!doctype html><meta charset=utf-8><title>POS report</title>" + REPORT_CSS + data["report"]
        else:
            route, view_request, values, kind = document(pos, request, data)
            response = await route.endpoint(**values, request=view_request)
            if not isinstance(response, Response) or response.status_code != 200 or response.media_type != "text/html":
                return response
            html = response.body.decode("utf-8")
            e_id = values.get("eid") if kind == "receipt" else None
            ticket_id = values.get("eid") if kind == "ticket" else None
            if e_id is not None:
                order = pos.order_detail(e_id)
                if not isinstance(order, dict):
                    return order
            with closing(pos.get_db()) as db:
                html = embed_assets(pos, db, html, values.get("pid"))
        if initial and (e_id is None or copies != 1 or not user.allows("sell", user.location)):
            raise HTTPException(403, "The initial receipt requires the collecting register.")
        if testing is not None:
            with closing(pos.get_db()) as db:
                html = embed_assets(pos, db, html)
        try:
            with write_db() as db, db:
                queue.sweep(db)
                paired, active = browser_settings(db, request)
                if not active or active["terminal_id"] != profile["terminal_id"] or active["mode"] != "configured":
                    return {"state": "standard"}
                terminal = active["terminal_id"]
                existing = queue.previous(db, terminal, user.id, key)
                if existing:
                    return dict(existing)
                selected = data.get("printer", active["printers"].get(kind))
                if not selected:
                    return {"state": "standard"}
                if not queue.online(paired):
                    return {"state": "unavailable", "reason": "The print connector is offline."}
                if selected not in json.loads(paired["printers"]):
                    return {"state": "unavailable", "reason": "The selected printer is no longer installed."}
                thermal = kind == "receipt" and active["printers"].get("receipt_raw") == selected and (
                    order is not None or testing is not None or collection_id is not None)
                if collection_id is not None:
                    row = pos.location_api.collection_receipt_record(db, collection_id, user)
                    if isinstance(row, Response):
                        return row
                    if row["status"] == "sent":
                        return {"state": "sent"}
                    if row["status"] != "pending":
                        return {"state": "uncertain", "reason": "Check the printer before printing again."}
                    order = pos.location_api.collection_receipt_order(db, row)
                    if isinstance(order, Response):
                        return order
                    settings = pos.read_settings(db, location=user.location, register=user.register, branding=True)
                    if thermal:
                        printer = pos.receipt_printing.configuration({**settings, "receipt_mode": "disabled"})
                        raw = pos.receipt_printing.format_receipt(printer, settings, order,
                                                                  cash_drawer=row["method"] == "cash")
                    else:
                        html = embed_assets(pos, db, pos.receipt_printing.browser_receipt(settings, order=order))
                    db.execute("UPDATE collection_receipts SET status='sending' WHERE collection_id=?", (collection_id,))
                payload = {"html": html, "printer": selected, "paper": paper(kind), "copies": copies,
                           "fit_ticket": kind == "ticket" and 'id="print-ticket"' in html}
                if initial:
                    state = pos.receipt_printing.status(db, e_id)
                    if state == "sent":
                        return {"state": "sent"}
                    if state != "pending":
                        return {"state": "uncertain", "reason": "Check the printer before printing a copy."}
                    if not thermal:
                        check_receipt_register(db, user, order, initial=True)
                    db.execute("UPDATE receipt_dispatches SET status='sending' WHERE entity_id=?", (e_id,))
                if thermal:
                    if collection_id is None:
                        raw = raw_receipt(pos, db, user, order, initial=initial)
                    payload = {"raw": base64.b64encode(raw).decode(), "printer": selected, "copies": copies}
                return queue.enqueue(db, terminal, user.id, key, payload, order_receipt=e_id if initial else None,
                                     collection_receipt=collection_id, ticket=ticket_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
