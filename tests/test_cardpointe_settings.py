import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from app import cardpointe_settings as settings, gateway_attempts

class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        gateway_attempts.initialize(self.db)
        self.db.commit()
        self.data={"site":"example-uat","merchant_id":"123","username":"test","password":"test-secret"}
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)/"gateway"

    def test_environment(self):
        self.assertEqual(settings.validate_environment(self.data,"uat"),self.data)
        with self.assertRaises(ValueError):
            settings.validate_environment(self.data,"production")

    def test_api_server_url_is_normalized_and_restricted(self):
        data={**self.data, "site":"https://example-uat.cardconnect.com/cardconnect/rest/"}
        self.assertEqual(settings.validate_environment(data,"uat")["site"],"example-uat")
        for url in ("http://example-uat.cardconnect.com/cardconnect/rest/",
                    "https://example-uat.cardconnect.com.evil.example/cardconnect/rest/",
                    "https://example-uat.cardconnect.com/cardconnect/rest/?x=1",
                    "https://example-uat.cardconnect.com:443/cardconnect/rest/",
                    "https://other.cardconnect.com/cardconnect/rest/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                settings.validate_environment({**self.data,"site":url},"uat")

    def test_private_rotation(self):
        settings.save(self.base,"uat",self.data)
        self.assertEqual(settings.path_for(self.base,"uat").stat().st_mode&0o777,0o600)
        self.assertNotIn("password",settings.public_status(self.base)["environments"]["uat"])

    def test_existing_identity_preserved(self):
        gateway_attempts.prepare(self.db,checkout_key="test",provider="cardpointe",merchant="123",
            environment="uat",amount_cents=100,actor="1",context_hash="a"*64)
        settings.ensure_identity_preserved(self.db,self.data,{**self.data,"password":"rotated"},"uat")
        for new in (None,{**self.data,"site":"other-uat"},{**self.data,"merchant_id":"456"}):
            with self.assertRaises(ValueError):
                settings.ensure_identity_preserved(self.db,self.data,new,"uat")

    def test_lock_is_exclusive(self):
        with settings.lock(self.base):
            with self.assertRaises(BlockingIOError):
                with settings.lock(self.base):
                    self.fail("concurrent gateway operation admitted")
