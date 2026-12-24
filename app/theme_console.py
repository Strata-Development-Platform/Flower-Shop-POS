"""Standalone Strata sign-in and theme dashboard. Never mounted by the POS."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
import json
from pathlib import Path
import secrets
import sqlite3
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from jinja2 import Environment, StrictUndefined
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import auth_throttle, storefront_themes, theme_operator as op, theme_upload
from .request_payloads import bounded_multipart, credential_form

COOKIE = "__Host-strata-theme-console"
LIFETIME = 15 * 60
PASSWORDS = PasswordHasher()
HERE = Path(__file__).resolve().parent
PAGE = Environment(autoescape=True, undefined=StrictUndefined).from_string(
    (HERE / "templates" / "theme-operator.html").read_text(encoding="utf-8"))
app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


@dataclass(frozen=True, repr=False)
class Console:
    path: Path
    origin: str
    shops: frozenset
    password_hash: str
    key: Ed25519PrivateKey
    revision: str


def read_console():
    if op.enabled():
        raise ValueError("Run the console separately from a customer POS.")
    path = op.private_path("STRATA_THEME_CONSOLE_FILE")
    data = op.read_file(path)
    host = op.origin(data.get("origin"))
    if (path.parent.stat().st_mode & 0o077 or not isinstance(data.get("shops"), list)
            or not isinstance(data.get("password_hash"), str) or not data["password_hash"].startswith("$argon2id$")
            or not isinstance(data.get("revision"), str) or not op.SHA256.fullmatch(data["revision"])
            or not isinstance(data.get("private_key"), str) or not op.SHA256.fullmatch(data["private_key"])):
        raise ValueError("Check the dedicated console configuration and its permissions.")
    shops = frozenset(op.origin(s) for s in data["shops"])
    if host in shops:
        raise ValueError("Run the console on its own origin.")
    return Console(path, host, shops, data["password_hash"],
                   Ed25519PrivateKey.from_private_bytes(bytes.fromhex(data["private_key"])), data["revision"])


def session_db(console):
    path = console.path.with_name(console.path.name + ".sessions.sqlite")
    if path.is_symlink():
        raise ValueError("Invalid session database.")
    return sqlite3.connect(path)


def login(console, client, form, previous):
    with closing(session_db(console)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not auth_throttle.reserve(db, client):
            return 429, None
    password = form.get("password", "")
    try:
        if (not 1 <= len(password) <= 256 or not PASSWORDS.verify(console.password_hash, password)
                or form.get("username") != op.USERNAME):
            return 401, None
    except (InvalidHashError, VerificationError):
        return 401, None
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with closing(session_db(console)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sessions(id BLOB PRIMARY KEY, expires INTEGER, revision TEXT)")
        db.execute("DELETE FROM sessions WHERE expires<=? OR revision<>? OR id=?",
                   (now, console.revision, sha256(previous.encode()).digest()))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (sha256(token.encode()).digest(), now+LIFETIME, console.revision))
    return 303, token


def session_valid(console, token, *, logout=False):
    if not token or read_console().revision != console.revision:
        return False
    with closing(session_db(console)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
            return False
        key = sha256(token.encode()).digest()
        if logout:
            db.execute("DELETE FROM sessions WHERE id=?", (key,))
            return False
        return db.execute("SELECT 1 FROM sessions WHERE id=? AND expires>? AND revision=?",
                          (key, int(time.time()), console.revision)).fetchone() is not None


class ShopError(Exception):
    pass


def send(console, shop, action, body=b""):
    """Only the configured HTTPS origin and fixed path. Never forward cookies or follow redirects."""
    token = op.sign_command(console, shop, action, body)
    connection = HTTPSConnection(storefront_themes._origin_host(shop), timeout=75)
    try:
        connection.request("POST", op.COMMAND, body, headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/octet-stream"})
        response = connection.getresponse()
        if response.status == 400:
            raise ShopError("The shop rejected the package or design selection. Check its approval and design ID.")
        if response.status != 200:
            raise ShopError("The shop declined the request. Check its enrollment, clock and HTTPS configuration.")
        raw = response.read(262145)
        if len(raw) > 262144:
            raise ShopError("The shop response is too large.")
        result = json.loads(raw)
    except (OSError, HTTPException, RecursionError, ValueError) as exc:
        raise ShopError("The shop did not confirm the operation. Check its current settings before retrying.") from exc
    finally:
        connection.close()
    if (not isinstance(result, dict) or result.get("origin") != shop
            or not isinstance(result.get("hosting"), bool) or not isinstance(result.get("design"), str)
            or not isinstance(result.get("themes"), dict)
            or not all(storefront_themes.ID.fullmatch(k) and isinstance(v, str) for k, v in result["themes"].items())
            or not isinstance(result.get("approved"), list)
            or not all(isinstance(d, str) and op.SHA256.fullmatch(d) for d in result["approved"])):
        raise ShopError("The response does not match the selected storefront.")
    return result


def page(console, *, signed_in=False, shop="", dashboard=None, message="", status=200, target=op.ROOT):
    return HTMLResponse(PAGE.render(
        origin=console.origin, root=op.ROOT, target=target, username=op.USERNAME,
        signed_in=signed_in, shop=shop, dashboard=dashboard, message=message,
        shops=sorted(storefront_themes._origin_host(s) for s in console.shops) if signed_in else [],
    ), status_code=status, headers=op.HEADERS)


def denied():
    return JSONResponse({"error": "Access denied."}, 403, headers=op.HEADERS)


@app.get("/static/theme-operator.css")
async def stylesheet():
    return FileResponse(HERE / "static" / "theme-operator.css", media_type="text/css")


@app.api_route(op.ROOT, methods=["GET", "POST"])
@app.api_route(op.ROOT + "/shops/{host}", methods=["GET", "POST"])
@app.post(op.ROOT + "/shops/{host}/themes")
async def dashboard(request: Request):
    try:
        console = await run_in_threadpool(read_console)
        if (request.url.scheme != "https" or op.origin(str(request.base_url)) != console.origin
                or request.method == "POST" and (request.headers.get("origin") != str(request.base_url).rstrip("/")
                    or request.headers.get("sec-fetch-site", "same-origin") != "same-origin")):
            return denied()
        return await handle(request, console)
    except (OSError, sqlite3.Error, ValueError, RecursionError):
        return JSONResponse({"error": "Check the Strata console configuration."}, 503, headers=op.HEADERS)


async def handle(request, console):
    host = request.path_params.get("host")
    shop = "https://" + host if host else ""
    target = op.ROOT + "/shops/" + host if shop in console.shops else op.ROOT
    upload = host is not None and request.url.path == op.ROOT + "/shops/" + host + "/themes"
    token = request.cookies.get(COOKIE, "")
    form = {}
    if request.method == "POST" and not upload:
        form = await credential_form(request)
    action = form.get("action")
    if action == "login":
        status, session = await run_in_threadpool(login, console, request.client.host if request.client else None,
                                                 form, token)
        if not session:
            message = "Too many attempts. Try again later." if status == 429 else "Sign-in failed."
            return page(console, message=message, status=status, target=target)
        response = RedirectResponse(target, 303, headers=op.HEADERS)
        response.set_cookie(COOKIE, session, secure=True, httponly=True, samesite="lax", max_age=LIFETIME)
        return response
    if not await run_in_threadpool(session_valid, console, token):
        return page(console, target=target) if request.method == "GET" else denied()
    if action == "logout":
        await run_in_threadpool(session_valid, console, token, logout=True)
        response = RedirectResponse(op.ROOT, 303, headers=op.HEADERS)
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="lax")
        return response
    if not shop and request.method == "GET":
        return page(console, signed_in=True)
    if shop not in console.shops:
        return denied()
    state, message, status = None, "", 200
    try:
        if upload:
            async with bounded_multipart(request, theme_upload.MAX_ZIP + 65536, max_files=1) as fields:
                file = fields.get("package")
                if not isinstance(file, UploadFile):
                    raise ValueError("Choose a theme ZIP.")
                payload = await file.read(theme_upload.MAX_ZIP + 1)
            if not await run_in_threadpool(session_valid, console, token):
                return denied()
            state = await run_in_threadpool(send, console, shop, "view")
            key, _ = await run_in_threadpool(theme_upload.inspect_package, payload, shop, state["approved"])
            if key in state["themes"] or key == state["design"]:
                raise ValueError("This design is already installed or assigned. Choose a new design ID.")
            if not await run_in_threadpool(session_valid, console, token):
                return denied()
            state = await run_in_threadpool(send, console, shop, "install", payload)
            if state.get("installed") != key or key not in state["themes"]:
                raise ShopError("The shop did not confirm installation. Check the design list before retrying.")
            message = f"Installed {key}. Select it below to assign it. The current design is unchanged."
        elif request.method == "POST":
            if action != "save":
                return denied()
            data = json.dumps({"hosting": form.get("hosting"), "design": form.get("design")}).encode()
            state = await run_in_threadpool(send, console, shop, "save", data)
            message = "Hosting settings saved."
        else:
            state = await run_in_threadpool(send, console, shop, "view")
    except ValueError as exc:
        message, status = str(exc), 400
    except ShopError as exc:
        message, status = str(exc), 502
    return page(console, signed_in=True, shop=shop, target=target, dashboard=state, message=message, status=status)
