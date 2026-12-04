import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import storefront, storefront_operator


class HostingOperatorTest(unittest.TestCase):
    def test_wrong_credentials_and_unicode_are_rejected(self):
        self.assertFalse(storefront_operator.authenticate("strata-admin", "wrong"))
        self.assertFalse(storefront_operator.authenticate("é", "wrong"))
        self.assertFalse(storefront_operator.authenticate(None, "wrong"))

    def test_page_requires_https_and_pos_admin_before_operator_credentials(self):
        class Context:
            def get(self):
                return SimpleNamespace(admin=True, must_change_password=False)
        async def form(request):
            return {"username":"bad", "password":"wrong", "action":"view"}
        app = FastAPI()
        pos = SimpleNamespace(app=app, DEMO_MODE=False, reserve_auth_attempt=lambda _: True, credential_form=form)
        storefront_operator.install(pos)
        with patch.object(storefront_operator.staff, "CURRENT", Context(), create=True):
            client = TestClient(app, base_url="https://example.test")
            response = client.post(storefront_operator.ROOT)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("Assigned design", response.text)
            self.assertIn("credentials were not accepted", response.text)
            self.assertEqual(TestClient(app, base_url="http://example.test").get(storefront_operator.ROOT).status_code, 403)
            pos.DEMO_MODE = True
            self.assertEqual(client.get(storefront_operator.ROOT).status_code, 403)

    def test_save_does_not_activate_and_rejects_unknown_theme(self):
        with tempfile.NamedTemporaryFile() as file:
            class Pos:
                def get_rw(self):
                    return sqlite3.connect(file.name)
                def audit(self, *args):
                    pass
            pos = Pos()
            with pos.get_rw() as db:
                db.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
                db.execute("INSERT INTO meta VALUES('storefront_live','1')")
            with patch.object(storefront_operator, "available_themes", return_value=[("garden", "Garden"), ("sunlit-florist", "Sunlit Florist")]), patch.dict("os.environ", {"POS_STOREFRONT_PUBLIC":"0"}):
                with self.assertRaises(ValueError):
                    storefront_operator.manage(pos, "save", "1", "bad-theme")
                available, design, _ = storefront_operator.manage(pos, "save", "1", "sunlit-florist")
                self.assertTrue(available)
                self.assertEqual(design, "sunlit-florist")
                with pos.get_rw() as db:
                    self.assertFalse(storefront.activation_enabled(db))
                    self.assertFalse(storefront.live_enabled(db))
                storefront_operator.manage(pos, "save", "0", "garden")
                with pos.get_rw() as db:
                    self.assertFalse(storefront.hosting_available(db))
                    self.assertFalse(storefront.activation_enabled(db))

