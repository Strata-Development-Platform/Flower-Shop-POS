"""Server-side transport for the Flower Shop Network POS API."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from sqlite3 import Connection
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from .request_payloads import json_object
else:
    from request_payloads import json_object


SETTING = "fsn_enabled"
ENVIRONMENT_SETTING = "fsn_environment"
ALERT_SOUND_SETTING = "fsn_alert_sound"
ALERT_SOUNDS = {"chime": "Chime", "bell": "Bell", "urgent": "Urgent", "silent": "Silent"}
DEFAULT_ALERT_SOUND = "chime"
ALERT_VOLUME_SETTING = "fsn_alert_volume"
ALERT_VOLUMES = {"standard": "Standard", "loud": "Loud (2× signal)"}
DEFAULT_ALERT_VOLUME = "loud"
HOSTS = {"development": "dev-api.flowershopnetwork.com", "production": "api.flowershopnetwork.com"}
TOKEN_CHECK = "API/Token.apiCheck"
TOKEN_ISSUE = "API/ForeignSystem.apiGetPosToken"
INCOMING_ORDERS = "RelayOrder.apiReceiveOrders"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
OPERATIONS = frozenset({
    TOKEN_CHECK, INCOMING_ORDERS, "RelayOrder.apiGetOrder",
    "RelayOrder.apiAcceptOrder", "RelayOrder.apiRefuseOrder", "RelayOrder.apiSendOrder",
    "RelayOrder.apiConfirmDelivery", "RelayOrder.apiGetDeliveryConfirmation",
    "RelayUtil.apiSearchFlorists", "MyfsnProduct.apiLoadProductData",
})
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class ConfigurationError(Exception):
    pass


class ResponseError(Exception):
    pass


def enabled(get_db):
    with closing(get_db()) as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (SETTING,)).fetchone()
    return row is not None and row[0] == "1"


def alert_sound(db):
    row = db.execute("SELECT value FROM settings WHERE key=?", (ALERT_SOUND_SETTING,)).fetchone()
    return row[0] if row and row[0] in ALERT_SOUNDS else DEFAULT_ALERT_SOUND


def alert_volume(db):
    row = db.execute("SELECT value FROM settings WHERE key=?", (ALERT_VOLUME_SETTING,)).fetchone()
    return row[0] if row and row[0] in ALERT_VOLUMES else DEFAULT_ALERT_VOLUME


def server_environment():
    return os.getenv("POS_FSN_ENVIRONMENT", "development").strip()


def environment_override(get_db):
    with closing(get_db()) as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (ENVIRONMENT_SETTING,)).fetchone()
    return (row[0] or "") if row else ""


def validate_environment(value):
    if not isinstance(value, str) or value not in ("", *HOSTS):
        raise ValueError("Choose the server default, Development, or Production for Flower Shop Network.")
    return value


def active_environment(get_db):
    environment = environment_override(get_db) or server_environment()
    if environment not in HOSTS:
        raise ConfigurationError("Select a valid FSN environment in Wire Services.")
    return environment


def token_path(environment):
    session_key = Path(os.getenv("POS_SECRET", str(Path(__file__).with_name("secret.key"))))
    return session_key.with_name(f".fsn-{environment}-token")


def token_for_environment(environment):
    if environment not in HOSTS:
        raise ConfigurationError("Select a valid FSN environment in Wire Services.")
    try:
        saved = token_path(environment).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        saved = ""
    except (OSError, UnicodeError):
        raise ConfigurationError("The POS could not read the saved FSN token.") from None
    if saved:
        return saved
    variable = f"POS_FSN_{environment.upper()}_API_TOKEN"
    token = os.getenv(variable, "").strip()
    if not token and environment == server_environment():
        token = os.getenv("POS_FSN_API_TOKEN", "").strip()
    if not token:
        raise ConfigurationError(f"Get a token in Wire Services or set {variable} on the POS server.")
    return token


@dataclass(frozen=True)
class Client:
    environment: str
    token: str = field(repr=False)
    get_db: Callable[[], Connection] = field(repr=False)

    @classmethod
    def from_environment(cls, get_db):
        environment = active_environment(get_db)
        return cls(environment, token_for_environment(environment), get_db)

    def request(self, operation, parameters=None):
        if operation not in OPERATIONS:
            raise ValueError("Unsupported FSN API operation.")
        if not enabled(self.get_db):
            raise ConfigurationError("Flower Shop Network is disabled in Settings.")
        if active_environment(self.get_db) != self.environment:
            raise ConfigurationError("The FSN environment changed. Reload Wire Services and try again.")
        return call_fsn(self.environment, operation, {**(parameters or {}), "__token": self.token})

    def check(self):
        result = self.request(TOKEN_CHECK)
        if not isinstance(result, dict) or result.get("active") is not True:
            raise ResponseError("FSN did not confirm the POS API token.")


def call_fsn(environment, operation, parameters, *, rejection="FSN rejected the request. Check the token and shop access."):
    connection = HTTPSConnection(HOSTS[environment], timeout=10)
    try:
        connection.request("POST", "/api/" + operation,
                           body=urlencode(parameters).encode("ascii"),
                           headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                                    "Accept": "application/json",
                                    "User-Agent": "Flower Shop POS"})
        response = connection.getresponse()
        if response.status != 200:
            raise ResponseError("FSN returned an HTTP error. Check the connection settings.")
        content = response.read(MAX_RESPONSE_BYTES + 1)
        if len(content) > MAX_RESPONSE_BYTES:
            raise ResponseError("FSN returned a response larger than the POS supports.")
        data = json.loads(content)
    except (OSError, HTTPException, ValueError) as exc:
        raise ResponseError("The POS could not read a response from FSN.") from exc
    finally:
        connection.close()
    if isinstance(data, dict) and "exception" in data:
        raise ResponseError(rejection)
    if not isinstance(data, (dict, list)):
        raise ResponseError("FSN returned an unexpected response.")
    return data


def get_and_save_token(get_db, environment, username, password):
    if not enabled(get_db):
        raise ConfigurationError("Enable Flower Shop Network in Wire Services first.")
    if active_environment(get_db) != environment:
        raise ConfigurationError("The FSN environment changed. Reload Wire Services and try again.")
    response = call_fsn(environment, TOKEN_ISSUE, {"username": username, "password": password},
                        rejection="FSN rejected the sign-in. Check the credentials and environment.")
    token = response.get("token") if isinstance(response, dict) else None
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,4096}", token):
        raise ResponseError("FSN did not return a usable API token.")
    Client(environment, token, get_db).check()
    if active_environment(get_db) != environment:
        raise ConfigurationError("The FSN environment changed. Reload Wire Services and try again.")
    path = token_path(environment)
    with NamedTemporaryFile(dir=path.parent, prefix=".fsn-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(token.encode("ascii"))
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def test_inbox(get_db):
    if active_environment(get_db) != "development":
        raise ConfigurationError("Switch to the FSN Development environment to check test orders.")
    client = Client("development", token_for_environment("development"), get_db)
    result = client.request(INCOMING_ORDERS)
    orders = result.get("orders") if isinstance(result, dict) else None
    if not isinstance(orders, list):
        raise ResponseError("FSN did not return an incoming order list.")
    summaries = []
    for order in orders:
        order_id = order.get("id") if isinstance(order, dict) else None
        if type(order_id) not in (str, int) or not re.fullmatch(r"[0-9]{1,24}", str(order_id)):
            raise ResponseError("An FSN order is missing a valid ID.")
        status = order.get("status")
        delivery_date = order.get("dateDelivery")
        summaries.append({
            "id": str(order_id),
            "status": status if status in ("Pending", "Processing", "Cancelled", "Problem", "Complete") else None,
            "delivery_date": delivery_date if isinstance(delivery_date, str)
                and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", delivery_date) else None,
        })
    return summaries


def install(pos):
    @pos.app.get("/api/settings/fsn")
    async def fsn_settings(request: Request):
        if denied := await pos.guard(request):
            return denied
        override = environment_override(pos.get_db)
        environment = override or server_environment()
        result = {"enabled": enabled(pos.get_db), "environment_override": override,
                  "environment": environment if environment in HOSTS else None}
        with closing(pos.get_db()) as db:
            result.update(alert_sound=alert_sound(db), alert_sounds=ALERT_SOUNDS,
                          alert_volume=alert_volume(db), alert_volumes=ALERT_VOLUMES,
                          live_wire_out=pos.wire_out.production_enabled(db))
        try:
            token_for_environment(environment)
        except ConfigurationError as exc:
            return {**result, "configured": False, "message": str(exc)}
        return {**result, "configured": True}

    @pos.app.post("/api/settings/fsn/test")
    async def fsn_test(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            if not enabled(pos.get_db):
                raise ConfigurationError("Flower Shop Network is disabled in Settings.")
            client = Client.from_environment(pos.get_db)
            await run_in_threadpool(client.check)
        except ConfigurationError as exc:
            return JSONResponse({"error": str(exc)}, 409)
        except ResponseError as exc:
            return JSONResponse({"error": str(exc)}, 502)
        return {"ok": True, "environment": client.environment}

    @pos.app.post("/api/settings/fsn/token")
    async def fsn_token(request: Request):
        if denied := await pos.guard(request):
            return denied
        if request.url.scheme != "https" and not (
            request.url.hostname in LOCAL_HOSTS and request.client and request.client.host in LOCAL_HOSTS
        ):
            return JSONResponse({"error": "Open Wire Services over HTTPS to enter FSN credentials."}, 403)
        body = await json_object(request)
        environment, username, password = (body.get(key) for key in ("environment", "username", "password"))
        if (environment not in tuple(HOSTS) or not isinstance(username, str) or not username.strip()
                or len(username) > 254 or not isinstance(password, str) or not password.strip() or len(password) > 1024):
            return JSONResponse({"error": "Choose the saved FSN environment and enter your FSN username and password."}, 400)
        try:
            await run_in_threadpool(get_and_save_token, pos.get_db, environment, username.strip(), password)
        except ConfigurationError as exc:
            return JSONResponse({"error": str(exc)}, 409)
        except ResponseError as exc:
            return JSONResponse({"error": str(exc)}, 502)
        except OSError:
            return JSONResponse({"error": "The POS could not save the verified FSN token."}, 500)
        return {"ok": True, "environment": environment}

    @pos.app.post("/api/settings/fsn/test-inbox")
    async def fsn_test_inbox(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            orders = await run_in_threadpool(test_inbox, pos.get_db)
        except ConfigurationError as exc:
            return JSONResponse({"error": str(exc)}, 409)
        except ResponseError as exc:
            return JSONResponse({"error": str(exc)}, 502)
        return {"orders": orders}
