"""Credential configuration remains independent of checkout activation and cleanup."""
import asyncio
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError

from starlette.responses import JSONResponse
from app import main, cardpointe, cardpointe_settings as settings
from app import cardpointe_sandbox_cleanup as modes, gateway_attempts


class CardPointeConfigApiTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.base = folder / "cardpointe"
        self.database = folder / "pos.db"
        self.sandbox = {"site": "fts-uat", "merchant_id": "123", "username": "sandbox-api", "password": "sandbox-fixture"}
        self.production = {"site": "fts", "merchant_id": "456", "username": "production-api", "password": "production-fixture"}
        settings.save(self.base, "uat", self.sandbox)
        with self.connect() as db:
            gateway_attempts.initialize(db)
            modes.initialize(db)
            db.executescript("""CREATE TABLE gateway_refund_intents(attempt_id TEXT,status TEXT,payment_id INTEGER,amount_cents INTEGER,refund_id INTEGER);
                CREATE TABLE gateway_reversals(attempt_id TEXT,status TEXT,amount_cents INTEGER);
                CREATE TABLE checkout_refunds(id INTEGER,payment_id INTEGER,cents INTEGER);
                CREATE TABLE refunded_order_removals(entity_id INTEGER);
                CREATE TABLE payments(id INTEGER,entity_id INTEGER);""")
            db.execute("BEGIN IMMEDIATE")
            modes.switch(db, "uat")
        self.enterContext(patch.object(main, "CARDPOINTE_CONFIG", self.base))
        self.enterContext(patch.object(main, "get_db", side_effect=self.connect))
        self.enterContext(patch.object(main, "get_rw", side_effect=self.connect))
        self.guard = self.enterContext(patch.object(main, "cardpointe_admin_guard", new=AsyncMock(return_value=None)))
        self.enterContext(patch.object(main, "CARDPOINTE_PRODUCTION_INTERFACES_READY", False))
        self.request = SimpleNamespace(url=SimpleNamespace(scheme="https"),
            headers={"origin": "https://pos.example"}, base_url="https://pos.example/")

    def connect(self):
        return sqlite3.connect(self.database)

    def save(self, data, environment="production"):
        with patch.object(main, "json_object", new=AsyncMock(return_value=data)):
            return asyncio.run(main.cardpointe_config_save(environment, self.request))

    def test_production_save_and_test_work_when_sandbox_cleanup_blocks_switch(self):
        with self.connect() as db:
            gateway_attempts.prepare(db, checkout_key="sandbox-settings-001", provider="cardpointe",
                merchant="123", environment="uat", amount_cents=100, actor="1", context_hash="a" * 64)
        with patch.object(main, "json_object", new=AsyncMock(return_value={"environment": "production"})):
            blocked = asyncio.run(main.cardpointe_mode_save(self.request))
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(self.save({**self.production, "site": "fts.cardconnect.com"}), {"ok": True})
        self.assertEqual(settings.read(self.base, "production"), self.production)
        self.assertEqual(settings.read(self.base, "uat"), self.sandbox)
        gateway = Mock(spec=cardpointe.CardPointe)
        with patch.object(main.cardpointe, "CardPointe", return_value=gateway) as factory:
            result = asyncio.run(main.cardpointe_config_test("production", self.request))
        self.assertEqual(result, {"ok": True, "charged": False})
        factory.assert_called_once_with(**self.production)
        self.assertEqual([call[0] for call in gateway.mock_calls], ["test_connection"])
        with self.connect() as db:
            self.assertEqual(modes.mode(db), "uat")
            self.assertEqual(db.execute("SELECT count(*) FROM gateway_payment_attempts").fetchone()[0], 1)
        self.assertFalse(main.CARDPOINTE_PRODUCTION_INTERFACES_READY)

    def test_blank_password_keeps_only_the_matching_environment_and_identity(self):
        self.assertEqual(self.save(self.production), {"ok": True})
        self.assertEqual(self.save({**self.production, "site": "https://FTS.cardconnect.com/", "password": ""}), {"ok": True})
        self.assertEqual(settings.read(self.base, "production"), self.production)
        self.assertEqual(settings.read(self.base, "uat"), self.sandbox)
        for field, value in (("site", "other"), ("merchant_id", "789"), ("username", "different-api")):
            with self.subTest(field=field):
                rejected = self.save({**self.production, field: value, "password": ""})
                self.assertEqual(rejected.status_code, 400)
                self.assertIn("Enter the API password", json.loads(rejected.body)["error"])
                self.assertEqual(settings.read(self.base, "production"), self.production)

    def test_blank_password_cannot_copy_sandbox_password_to_new_production_configuration(self):
        result = self.save({**self.production, "password": ""})
        self.assertEqual(result.status_code, 400)
        self.assertIsNone(settings.read(self.base, "production"))
        self.assertEqual(settings.read(self.base, "uat"), self.sandbox)

    def test_password_rotation_is_private_and_persistent(self):
        self.assertEqual(self.save(self.production), {"ok": True})
        rotated = {**self.production, "password": "rotated-fixture"}
        self.assertEqual(self.save(rotated), {"ok": True})
        self.assertEqual(settings.read(self.base, "production"), rotated)
        self.assertEqual(settings.path_for(self.base, "production").stat().st_mode & 0o777, 0o600)
        public = settings.public_status(self.base)
        self.assertNotIn("password", public["environments"]["production"])
        self.assertNotIn("rotated-fixture", json.dumps(public))

    def test_historical_identity_is_preserved_even_with_a_new_password(self):
        self.assertEqual(self.save(self.production), {"ok": True})
        with self.connect() as db:
            gateway_attempts.prepare(db, checkout_key="production-settings-001", provider="cardpointe",
                merchant="456", environment="production", amount_cents=100, actor="1", context_hash="a" * 64)
        for field, value in (("site", "other"), ("merchant_id", "789")):
            with self.subTest(field=field):
                rejected = self.save({**self.production, field: value, "password": "replacement-fixture"})
                self.assertEqual(rejected.status_code, 400)
                self.assertIn("original merchant and site", json.loads(rejected.body)["error"])
                self.assertEqual(settings.read(self.base, "production"), self.production)
        rotated = {**self.production, "password": "rotated-fixture"}
        self.assertEqual(self.save(rotated), {"ok": True})
        self.assertEqual(settings.read(self.base, "production"), rotated)

    def test_invalid_save_preserves_existing_credentials(self):
        self.assertEqual(self.save(self.production), {"ok": True})
        for data in ({**self.production, "site": "fts-uat.cardconnect.com"},
                     {**self.production, "site": "http://fts.cardconnect.com/"},
                     {**self.production, "password": "", "extra": "unexpected"}):
            with self.subTest(data={key: value for key, value in data.items() if key != "password"}):
                self.assertEqual(self.save(data).status_code, 400)
                self.assertEqual(settings.read(self.base, "production"), self.production)

    def test_connection_failure_reports_safe_actionable_detail(self):
        self.save(self.production)
        gateway = cardpointe.CardPointe(**self.production)
        gateway._opener = Mock()
        gateway._opener.open.side_effect = HTTPError("https://private.invalid/", 401, "private response", {}, None)
        with patch.object(main.cardpointe, "CardPointe", return_value=gateway):
            result = main.cardpointe_check("production")
        self.assertEqual(result.status_code, 502)
        self.assertFalse(json.loads(result.body)["charged"])
        self.assertIn("401", json.loads(result.body)["error"])
        self.assertEqual(result.headers["cache-control"], "no-store")
        for private in ("production-fixture", "private response", "private.invalid", "production-api"):
            self.assertNotIn(private, result.body.decode())

    def test_connection_failure_without_diagnostic_does_not_expose_raw_error(self):
        self.save(self.production)
        gateway = Mock(spec=cardpointe.CardPointe)
        gateway.test_connection.side_effect = cardpointe.GatewayUncertain("private provider failure")
        with patch.object(main.cardpointe, "CardPointe", return_value=gateway):
            result = main.cardpointe_check("production")
        self.assertEqual(result.status_code, 502)
        self.assertFalse(json.loads(result.body)["charged"])
        self.assertIn("Check the assigned site and account", json.loads(result.body)["error"])
        self.assertNotIn("private provider failure", result.body.decode())

    def test_test_rejects_credentials_saved_under_the_wrong_environment(self):
        settings.save(self.base, "production", self.sandbox)
        with patch.object(main.cardpointe, "CardPointe") as gateway:
            result = main.cardpointe_check("production")
            self.assertEqual(result.status_code, 400)
            gateway.assert_not_called()

    def test_test_rejects_missing_or_invalid_environment_without_gateway_call(self):
        with patch.object(main.cardpointe, "CardPointe") as gateway:
            for environment in ("production", "invalid", "../production"):
                with self.subTest(environment=environment):
                    self.assertEqual(main.cardpointe_check(environment).status_code, 400)
            gateway.assert_not_called()

    def test_admin_and_same_origin_save_guards_still_apply(self):
        self.guard.return_value = JSONResponse({"error": "Administrator access required."}, 403)
        self.assertEqual(self.save(self.production).status_code, 403)
        self.assertEqual(asyncio.run(main.cardpointe_config_test("production", self.request)).status_code, 403)
        self.assertIsNone(settings.read(self.base, "production"))
        self.guard.return_value = None
        self.request.headers = {"origin": "https://different.example"}
        self.assertEqual(self.save(self.production).status_code, 403)
        self.assertIsNone(settings.read(self.base, "production"))


if __name__ == "__main__":
    unittest.main()
