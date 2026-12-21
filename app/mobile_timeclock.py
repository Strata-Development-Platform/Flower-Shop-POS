"""Short-lived, one-punch authorizations for the standalone Timeclock app."""

from contextlib import closing
import logging
import secrets
import sqlite3
from time import time

from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import staff, timeclock as tc, timeclock_api as clock, timeclock_location
    from .request_payloads import json_object
else:
    import staff
    import timeclock as tc
    import timeclock_api as clock
    import timeclock_location
    from request_payloads import json_object

ROOT = "/timeclock"
COOKIE = "__Secure-timeclock"
DENIED = "Check your username or email and password. If you have a separate Timeclock password, use it here."


def account(db, username):
    person = staff.login_account(db, username)
    return clock.mobile_account(db, person["id"]) if person else None


def verify(pos, data, client, host, setup_host):
    username = tc.plain(data.get("username"), "username or email", staff.LOGIN_MAX_LENGTH)
    password = data.get("password", "")
    now = int(time())
    with clock.transaction(pos) as db:
        worker = account(db, username)
        scope = "mobile:" + (str(worker["id"]) if worker else staff.digest(username.lower()))
        attempts = clock.credentials_attempt(db, scope, now)
        ip_attempts = clock.credentials_attempt(db, "ip:" + client, now)
        if worker and not clock.worker_locations(db, worker["id"]):
            worker = None
    if attempts > clock.MAX_ATTEMPTS or ip_attempts > 80:
        raise tc.TimeError("Too many attempts. Try again in five minutes.", 429)
    if not worker or not isinstance(password, str) or len(password) > 256:
        raise tc.TimeError(DENIED, 401)
    if getattr(pos, "LIVE_DEMO", False) and not worker["app_configured"]:
        raise tc.TimeError(DENIED, 401)
    creating = worker["password_hash"] is None
    if creating:
        if password:
            raise tc.TimeError("Finish changing your temporary password in the POS or ask your manager for a Timeclock password.", 401)
        if "new_password" not in data:
            # Bind the create-password form to this browser and this worker only.
            with clock.transaction(pos) as db:
                locations = clock.worker_locations(db, worker["id"])
                if not locations or account(db, username) != worker:
                    raise tc.TimeError(DENIED, 401)
                nonce = secrets.token_urlsafe(32)
                db.execute("DELETE FROM time_challenges WHERE expires+300<=?", (now,))
                db.execute("""INSERT INTO time_challenges(digest,host,worker,location,credential,expires)
                    VALUES(?,?,?,?,?,?)""", (staff.digest(nonce), "setup:" + host, worker["id"],
                                              locations[0]["id"], "setup", now + 300))
            return {"setup": True, "nonce": nonce}
        nonce = tc.plain(data.get("nonce"), "setup request", 64)
        setup = (staff.digest(nonce), "setup:" + setup_host, worker["id"])
        with closing(pos.get_db()) as db:
            if not db.execute("""SELECT 1 FROM time_challenges WHERE digest=? AND host=? AND worker=?
                                  AND expires>?""", (*setup, now)).fetchone():
                raise tc.TimeError("Start password setup again.", 403)
        new = data["new_password"]
        if not isinstance(new, str) or not 8 <= len(new) <= 256 or not new.strip():
            raise tc.TimeError("Use 8–256 characters for the Timeclock password.")
        if new != data.get("confirm_password"):
            raise tc.TimeError("The two passwords must match.")
        credential = staff.PASSWORDS.hash(new)
    else:
        if "new_password" in data or not password:
            raise tc.TimeError(DENIED, 401)
        try:
            staff.PASSWORDS.verify(worker["password_hash"], password)
        except (VerificationError, InvalidHashError):
            raise tc.TimeError(DENIED, 401) from None
        credential = worker["password_hash"]

    with clock.transaction(pos) as db:
        now = int(time())
        if account(db, username) != worker:
            raise tc.TimeError("Timeclock access changed. Sign in again.", 409)
        uid = worker["id"]
        locations = clock.worker_locations(db, uid)
        shift = clock.open_card(db, uid)
        if shift:
            locations = [loc for loc in locations if loc["id"] == shift["location"]]
        if not locations:
            raise tc.TimeError("Ask your manager to check your timeclock locations.", 403)
        location = locations[0]["id"]
        person = clock.worker_at(db, uid, location, mobile=True)
        if creating:
            if not db.execute("""DELETE FROM time_challenges WHERE digest=? AND host=? AND worker=?
                                  AND expires>?""", (*setup, now)).rowcount:
                raise tc.TimeError("Start password setup again.", 403)
            db.execute("DELETE FROM time_challenges WHERE worker=? AND host LIKE 'setup:%'", (uid,))
            db.execute("INSERT INTO time_app_credentials(worker,password_hash) VALUES(?,?)", (uid, credential))
            tc.history(db, uid, "clock_app_password_created", now)
        db.execute("DELETE FROM time_attempts WHERE scope=?", (scope,))
        db.execute("UPDATE time_attempts SET attempts=attempts-1 WHERE scope=? AND attempts>0", ("ip:" + client,))
        nonce = secrets.token_urlsafe(32)
        db.execute("DELETE FROM time_challenges WHERE expires+300<=?", (now,))
        db.execute("""INSERT INTO time_challenges(digest,host,worker,location,credential,expires)
            VALUES(?,?,?,?,?,?)""", (staff.digest(nonce), host, uid, location,
                                      staff.digest(credential), now + clock.AUTH_SECONDS))
        schedule = tc.get_schedule(db, person["schedule"])
        sample = getattr(pos, "DEMO_MODE", False) or getattr(pos, "LIVE_DEMO", False)
        return {"nonce": nonce, "expires_in": clock.AUTH_SECONDS, "worker": person["name"],
                "sample": sample, "lookup": not sample and bool(timeclock_location.provider_key()),
                "locations": locations, "relationship": person["relationship"],
                **clock.status(db, uid, location), "last_punch": clock.punch_receipt(db, uid),
                **clock.terminal_week(db, person, schedule, now, compact=True),
                "jobs": [row[0] for row in db.execute(
                    "SELECT name FROM time_jobs WHERE worker=? AND active ORDER BY name", (uid,))]}


def submit(pos, operation, data, host):
    digest = staff.digest(tc.plain(data.get("nonce"), "authorization", 64))
    with clock.transaction(pos, read_only=operation == "week") as db:
        args = (digest, host)
        if operation == "cancel":
            db.execute("DELETE FROM time_challenges WHERE digest=? AND host=? AND result IS NULL", args)
            return {"ok": True}
        auth = tc.row(db, "SELECT * FROM time_challenges WHERE digest=? AND host=?", args)
        if not auth:
            raise tc.TimeError("Sign in to Timeclock again.", 403)
        if operation == "week":
            return clock.authorized_week(db, auth, data, int(time()), mobile=True)
        sample = getattr(pos, "DEMO_MODE", False) or getattr(pos, "LIVE_DEMO", False)
        if sample:
            data.pop("gps", None)
        now = int(time())
        result = clock.redeem_punch(db, auth, data, now, {"source": "timeclock-app", "sample": sample}, mobile=True)
    # The punch is committed. An unavailable address service must never lose a shift.
    if result["action"] in ("in", "out"):
        try:
            timeclock_location.resolve(pos, result["card"], result["action"], now)
            with closing(pos.get_db()) as db:
                stamp = timeclock_location.stamps(db, result["card"]).get(result["action"])
                if stamp:
                    result["address"] = stamp["address"]
        except (sqlite3.Error, ValueError, OSError):
            logging.getLogger(__name__).warning("Punch saved. Address lookup pending.")
    return result


def install(pos):
    assets = pos.APP / "static" / "timeclock"

    @pos.app.get(ROOT, include_in_schema=False)
    async def timeclock_page(request: Request):
        page = (assets / "index.html").read_text(encoding="utf-8")
        if getattr(pos, "LIVE_DEMO", False):
            user = await run_in_threadpool(pos.current_staff, request.cookies.get(pos.COOKIE))
            page = pos.demo.clock_page(page, user.id if user else None)
        return HTMLResponse(pos.with_credits(page), headers={
            "Content-Security-Policy": "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
            "Referrer-Policy": "no-referrer",
            "Permissions-Policy": "geolocation=()" if getattr(pos, "DEMO_MODE", False) else "geolocation=(self)",
        })

    @pos.app.get(ROOT + "/manifest.webmanifest", include_in_schema=False)
    async def timeclock_manifest():
        return FileResponse(assets / "manifest.webmanifest", media_type="application/manifest+json")

    @pos.app.get(ROOT + "/worker.js", include_in_schema=False)
    async def timeclock_worker():
        return FileResponse(assets / "worker.js", media_type="text/javascript",
                            headers={"Service-Worker-Allowed": ROOT})

    @pos.app.post(ROOT + "/api/{operation}")
    async def mobile_clock(operation: str, request: Request):
        data = await json_object(request, 8192)
        client = request.client.host if request.client else "unknown"
        host = "mobile:" + staff.digest(request.cookies.get(COOKIE, ""))
        try:
            if operation == "verify":
                token = secrets.token_urlsafe(32)
                result = await run_in_threadpool(verify, pos, data, client, "mobile:" + staff.digest(token), host)
                response = JSONResponse(result)
                if "nonce" in result:
                    response.set_cookie(COOKIE, token, max_age=clock.AUTH_SECONDS + 300, path=ROOT,
                                        httponly=True, secure=True, samesite="strict")
                return response
            if operation not in ("punch", "cancel", "week"):
                raise tc.TimeError("Timeclock operation not found.", 404)
            return await run_in_threadpool(submit, pos, operation, data, host)
        except tc.TimeError as exc:
            return JSONResponse({"error": str(exc)}, exc.status)
