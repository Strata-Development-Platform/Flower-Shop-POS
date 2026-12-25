"""Hidden hosting operator controls for the storefront."""
from contextlib import closing
from hashlib import pbkdf2_hmac
from hmac import compare_digest
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jinja2 import Environment, StrictUndefined
from jwt import InvalidTokenError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

if __package__:
    from . import staff, storefront, storefront_themes, theme_operator, theme_recovery, theme_upload
    from .request_payloads import bounded_body, bounded_multipart
else:
    import staff, storefront, storefront_themes, theme_operator, theme_recovery, theme_upload
    from request_payloads import bounded_body, bounded_multipart

OPERATOR_DIGEST = "d5c9f502376c1396240b64117c5b5381cde2a4e93b3b651cfe4543c86d0482ee"
ROOT = theme_operator.ROOT
PRIVATE_HEADERS = theme_operator.HEADERS
LOCAL_COOKIE = "__Host-strata-shop-operator"
LOCAL_TTL = 15 * 60
LOCAL_PAGE = Environment(autoescape=True, undefined=StrictUndefined).from_string(
    (Path(__file__).parent / "templates" / "theme-operator.html").read_text(encoding="utf-8"))


def authenticate(username, password):
    if not isinstance(username, str) or not isinstance(password, str) or len(password) > 256:
        return False
    digest = pbkdf2_hmac("sha256", password.encode("utf-8"), b"strata-operator-v1", 600000).hex()
    return compare_digest(username.encode("utf-8"), b"strata-admin") and compare_digest(digest, OPERATOR_DIGEST)


def available_themes():
    directory = Path(os.environ.get("POS_STOREFRONT_THEME_DIR") or Path(__file__).resolve().parent.parent / "themes")
    themes = {"garden": "Garden", "atelier": "Atelier"}
    sources = [(directory, not os.environ.get("POS_STOREFRONT_THEME_DIR"))]
    try:
        local = storefront_themes.local_root()
        if local and storefront_themes.local_origin(local):
            sources.append((local, False))
    except (OSError, ValueError):
        pass  # A missing or incompatible local store must not affect the installed designs.
    for folder, bundled_only in sources:
        if not folder.is_dir():
            continue
        for child in sorted(folder.iterdir()):
            if child.is_symlink() or not child.is_dir() or not storefront_themes.ID.fullmatch(child.name):
                continue
            if bundled_only and child.name not in storefront_themes.BUNDLED:
                continue
            try:
                themes[child.name] = storefront_themes.load(child.name).label
            except (ValueError, OSError):
                continue
    return sorted(themes.items())


def manage(pos, action, hosting, design, *, actor=None):
    themes = dict(available_themes())
    with closing(pos.get_rw()) as db, db:
        if action == "save":
            if hosting not in ("0", "1") or design not in themes:
                raise ValueError("Choose an available design and hosting setting.")
            db.execute("BEGIN IMMEDIATE")
            if hosting == "0" or not storefront.hosting_available(db):
                storefront.set_activation(db, False)
            for key, value in (("operator_storefront_hosting", hosting), ("operator_storefront_design", design)):
                old = storefront.operator_setting(db, key, "")
                db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES (?,?)", (key, value))
                pos.audit(db, "storefront", "hosting", key, old, value, **({"actor": actor} if actor else {}))
        return storefront.hosting_available(db), storefront.design_key(db), themes


def local_page(origin, message="", *, state=None, status=200, recovery_warning=False):
    dashboard = None
    if state is not None:
        hosting, design, themes = state
        try:
            _, pinned = theme_upload.local_target()
            warning = ""
            if pinned and storefront_themes._origin_host(origin) != storefront_themes._origin_host(pinned):
                warning = "Open management at the approved storefront address to install a theme."
        except (ValueError, OSError):
            pinned, warning = None, "Check the POS data folder and storefront origin to enable private uploads."
        dashboard = dict(hosting=hosting, design=design, themes=themes, pinned=pinned, warning=warning,
                         recovery_warning=recovery_warning)
    return HTMLResponse(LOCAL_PAGE.render(local=True, root=ROOT, target=ROOT, origin=origin, shop=origin,
        username=theme_operator.USERNAME, message=message, signed_in=dashboard is not None, dashboard=dashboard),
        status_code=status, headers=PRIVATE_HEADERS)


def session_key(pos, request, token):
    # The second cookie is valid only with the same signed-in administrator session on this host.
    return staff.digest(json.dumps([token, request.cookies.get(pos.COOKIE), str(request.base_url), OPERATOR_DIGEST]))


def open_local_session(pos, request):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS storefront_operator_sessions(
            staff_session TEXT PRIMARY KEY REFERENCES staff_sessions(digest) ON DELETE CASCADE,
            digest TEXT NOT NULL, expires INTEGER NOT NULL)""")
        db.execute("DELETE FROM storefront_operator_sessions WHERE expires<=?", (now,))
        db.execute("INSERT OR REPLACE INTO storefront_operator_sessions VALUES(?,?,?)",
                   (staff.digest(request.cookies[pos.COOKIE]), session_key(pos, request, token), now + LOCAL_TTL))
    response = RedirectResponse(ROOT, 303, headers=PRIVATE_HEADERS)
    response.set_cookie(LOCAL_COOKIE, token, secure=True, httponly=True, samesite="strict", max_age=LOCAL_TTL)
    return response


def local_session(pos, request, *, logout=False):
    token = request.cookies.get(LOCAL_COOKIE)
    if not token or len(token) != 43 or not request.cookies.get(pos.COOKIE):
        return False
    with closing(pos.get_rw() if logout else pos.get_db()) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='storefront_operator_sessions'").fetchone():
            return False
        params = (staff.digest(request.cookies[pos.COOKIE]), session_key(pos, request, token), int(time.time()))
        operation = "DELETE" if logout else "SELECT 1"
        result = db.execute(f"{operation} FROM storefront_operator_sessions WHERE staff_session=? AND digest=? AND expires>?", params)
        return result.rowcount == 1 if logout else result.fetchone() is not None


def install_package(pos, account, payload, *, local=None):
    with closing(pos.get_db()) as db:
        current = storefront.design_key(db)
    if local is not None:
        theme_recovery.cipher(pos.SECRET)  # Fail before installing if this host cannot protect uploads.
        key, digest = theme_upload.install_local(payload, current=current, **local)
    else:
        key, digest = theme_upload.install_zip(account, payload, current=current)
    try:
        with closing(pos.get_rw()) as db, db:
            if local is not None:
                theme_recovery.protect(db, pos.SECRET, storefront_themes.local_root(), key)
            pos.audit(db, "storefront", key, "theme_zip_sha256", None, digest, actor=theme_operator.USERNAME)
    except theme_recovery.ERRORS as exc:
        if local is None:
            raise
        pos.THEME_RECOVERY_WARNING = True
        raise ValueError("Theme files installed. Check recovery storage before updating the POS.") from exc
    return key


def execute_command(pos, account, action, body):
    installed = None
    if action == "install":
        installed = install_package(pos, account, body)
    if action == "save":
        selection = json.loads(body)
        if (not isinstance(selection, dict) or set(selection) != {"design", "hosting"}
                or not isinstance(selection["design"], str)):
            raise ValueError("Choose a design and hosting setting.")
        state = manage(pos, "save", selection["hosting"], selection["design"], actor=theme_operator.USERNAME)
    else:
        state = manage(pos, "view", None, None)
    hosting, design, themes = state
    return {"origin": account.origin, "hosting": hosting, "design": design,
            "themes": themes, "approved": sorted(account.approved), "installed": installed}


def install(pos):
    def denied():
        return JSONResponse({"error": "Access denied."}, 403, headers=PRIVATE_HEADERS)

    def unavailable():
        return JSONResponse({"error": "Check the shop's theme enrollment."}, 503, headers=PRIVATE_HEADERS)

    async def enrollment(request):
        if (not theme_operator.enabled() or pos.DEMO_MODE or getattr(pos, "LIVE_DEMO", False)
                or request.url.scheme != "https"):
            return None
        account = await run_in_threadpool(theme_operator.read_enrollment)
        if theme_operator.origin(str(request.base_url)) == account.origin:
            return account

    @pos.app.post(theme_operator.COMMAND, include_in_schema=False)
    async def operator_command(request: Request):
        # No browser cookies or staff passwords authorize this server-to-server endpoint.
        try:
            account = await enrollment(request)
            if not account:
                return denied()
            claims = theme_operator.verify_command(account, request.headers.get("authorization", ""))
        except (InvalidTokenError, ValueError, TypeError, RecursionError, OverflowError):
            return denied()
        except OSError:
            return unavailable()
        action = claims["action"]
        body = bytes(await bounded_body(request, theme_upload.MAX_ZIP if action == "install" else 2048))
        try:
            if not await run_in_threadpool(theme_operator.consume_command, account, claims, body):
                return denied()
            result = await run_in_threadpool(execute_command, pos, account, action, body)
        except (ValueError, RecursionError):
            return JSONResponse({"error": "Check the package or design selection."}, 400, headers=PRIVATE_HEADERS)
        except (OSError, sqlite3.Error):
            return unavailable()
        return JSONResponse(result, headers=PRIVATE_HEADERS)

    def allowed(request):
        user = staff.CURRENT.get()
        return (not pos.DEMO_MODE and not getattr(pos, "LIVE_DEMO", False) and request.url.scheme == "https"
                and user and user.admin and not user.must_change_password)

    def same_site(request):
        return (request.headers.get("origin") == str(request.base_url).rstrip("/")
                and request.headers.get("sec-fetch-site", "same-origin") == "same-origin")

    async def dashboard(request, message="", status=200):
        state = await run_in_threadpool(manage, pos, "view", None, None)
        return local_page(str(request.base_url).rstrip("/"), message, state=state, status=status,
                          recovery_warning=getattr(pos, "THEME_RECOVERY_WARNING", False))

    @pos.app.get(ROOT, include_in_schema=False)
    async def website_operator_page(request: Request):
        if theme_operator.enabled():
            try:
                account = await enrollment(request)
            except (OSError, ValueError, RecursionError):
                return unavailable()
            if not account:
                return denied()
            target = account.issuer + ROOT + "/shops/" + storefront_themes._origin_host(account.origin)
            return RedirectResponse(target, 303, headers=PRIVATE_HEADERS)
        if not allowed(request):
            return denied()
        if await run_in_threadpool(local_session, pos, request):
            return await dashboard(request)
        return local_page(str(request.base_url).rstrip("/"))

    @pos.app.post(ROOT, include_in_schema=False)
    async def website_operator_action(request: Request):
        if theme_operator.enabled() or not allowed(request):
            return denied()
        origin = str(request.base_url).rstrip("/")
        form = await pos.credential_form(request)
        action = form.get("action")
        if action == "view":
            if not await run_in_threadpool(pos.reserve_auth_attempt, request.client.host if request.client else None):
                return local_page(origin, "Too many attempts. Try again later.", status=429)
            if not await run_in_threadpool(authenticate, form.get("username"), form.get("password")):
                return local_page(origin, "Operator credentials were not accepted.")
            if not same_site(request) or not request.cookies.get(pos.COOKIE):
                return denied()
            return await run_in_threadpool(open_local_session, pos, request)
        if not same_site(request) or action not in ("save", "logout"):
            return denied()
        if not await run_in_threadpool(local_session, pos, request, logout=action == "logout"):
            return local_page(origin, "Sign in again to manage this storefront.", status=403)
        if action == "logout":
            response = RedirectResponse(ROOT, 303, headers=PRIVATE_HEADERS)
            response.delete_cookie(LOCAL_COOKIE, secure=True, httponly=True, samesite="strict")
            return response
        try:
            state = await run_in_threadpool(manage, pos, "save", form.get("hosting"), form.get("design"),
                                            actor=theme_operator.USERNAME)
        except ValueError as exc:
            return await dashboard(request, str(exc), 400)
        return local_page(origin, "Hosting settings saved.", state=state,
                          recovery_warning=getattr(pos, "THEME_RECOVERY_WARNING", False))

    @pos.app.post(ROOT + "/install", include_in_schema=False)
    async def website_operator_install(request: Request):
        if (theme_operator.enabled() or not allowed(request) or not same_site(request)
                or not await run_in_threadpool(local_session, pos, request)):
            return denied()
        try:
            async with bounded_multipart(request, theme_upload.MAX_ZIP + 65536, max_files=1, max_fields=2) as fields:
                file, address, fingerprint = (fields.get(k) for k in ("package", "address", "fingerprint"))
                if not isinstance(file, UploadFile) or not isinstance(address, str) or not isinstance(fingerprint, str):
                    raise ValueError("Choose a ZIP and provide the approved storefront and SHA-256.")
                fingerprint = fingerprint.strip().lower()
                if not theme_operator.SHA256.fullmatch(fingerprint):
                    raise ValueError("Enter the 64-character SHA-256 provided with the approved ZIP.")
                payload = await file.read(theme_upload.MAX_ZIP + 1)
            if not await run_in_threadpool(local_session, pos, request):
                return denied()
            approval = dict(browser_origin=str(request.base_url).rstrip("/"), address=address.strip(),
                            fingerprint=fingerprint)
            key = await run_in_threadpool(install_package, pos, None, payload, local=approval)
        except ValueError as exc:
            return await dashboard(request, str(exc), 400)
        except (OSError, sqlite3.Error):
            return await dashboard(request, "Check the installed designs and the private theme directory.", 503)
        return await dashboard(request, f"Installed {key}. Select it under Assigned design and save to use it.")
