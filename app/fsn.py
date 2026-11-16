"""Server-side transport for the Flower Shop Network POS API."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPSConnection, HTTPException
import json
import os
from sqlite3 import Connection

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool


SETTING = "fsn_enabled"
HOSTS = {"development": "dev-api.flowershopnetwork.com", "production": "api.flowershopnetwork.com"}
TOKEN_CHECK = "API/Token.apiCheck"
OPERATIONS = frozenset({
    TOKEN_CHECK, "RelayOrder.apiReceiveOrders", "RelayOrder.apiGetOrder",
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


@dataclass(frozen=True)
class Client:
    environment: str
    token: str = field(repr=False)
    get_db: Callable[[], Connection] = field(repr=False)

    @classmethod
    def from_environment(cls, get_db):
        environment = os.getenv("POS_FSN_ENVIRONMENT", "development").strip()
        if environment not in HOSTS:
            raise ConfigurationError("Set POS_FSN_ENVIRONMENT to development or production.")
        token = os.getenv("POS_FSN_API_TOKEN", "").strip()
        if not token:
            raise ConfigurationError("Set the FSN API token on the POS server.")
        return cls(environment, token, get_db)

    def request(self, operation, parameters=None):
        if operation not in OPERATIONS:
            raise ValueError("Unsupported FSN API operation.")
        if not enabled(self.get_db):
            raise ConfigurationError("Flower Shop Network is disabled in Settings.")
        connection = HTTPSConnection(HOSTS[self.environment], timeout=10)
        try:
            connection.request("POST", "/api/" + operation,
                               body=json.dumps({**(parameters or {}), "__token": self.token}).encode(),
                               headers={"Content-Type": "application/json", "Accept": "application/json",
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
            raise ResponseError("FSN rejected the request. Check the API token and the shop’s FSN access.")
        if not isinstance(data, (dict, list)):
            raise ResponseError("FSN returned an unexpected response.")
        return data

    def check(self):
        result = self.request(TOKEN_CHECK)
        if not isinstance(result, dict) or not result or result.get("valid") is False:
            raise ResponseError("FSN did not confirm the POS API token.")


def install(pos):
    @pos.app.get("/api/settings/fsn")
    async def fsn_settings(request: Request):
        if denied := await pos.guard(request):
            return denied
        active = enabled(pos.get_db)
        try:
            client = Client.from_environment(pos.get_db)
        except ConfigurationError as exc:
            return {"enabled": active, "configured": False, "message": str(exc)}
        return {"enabled": active, "configured": True, "environment": client.environment}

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
