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
        for site in ("fts", " FTS ", "fts.cardconnect.com", "FTS.CARDCONNECT.COM/",
                     "https://fts.cardconnect.com", "https://fts.cardconnect.com/",
                     "https://fts.cardconnect.com/cardconnect/rest",
                     "HTTPS://FTS.CARDCONNECT.COM/cardconnect/rest/",
                     "fts.cardconnect.com/cardconnect/rest/"):
            with self.subTest(site=site):
                self.assertEqual(settings.validate_environment({**self.data,"site":site},"production")["site"],"fts")
        for site in ("EXAMPLE-UAT", "example-uat.cardconnect.com",
                     "https://example-uat.cardconnect.com/",
                     "https://example-uat.cardconnect.com/cardconnect/rest/"):
            with self.subTest(site=site):
                self.assertEqual(settings.validate_environment({**self.data,"site":site},"uat")["site"],"example-uat")
        for url in ("http://example-uat.cardconnect.com/cardconnect/rest/",
                    "https://example-uat.cardconnect.com.evil.example/cardconnect/rest/",
                    "https://example-uat.cardconnect.com/cardconnect/rest/?x=1",
                    "https://example-uat.cardconnect.com:443/cardconnect/rest/",
                    "https://other.cardconnect.com/cardconnect/rest/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                settings.validate_environment({**self.data,"site":url},"uat")

    def test_site_rejects_unsafe_or_ambiguous_addresses(self):
        for site in (None, 123, "", " ",
                     "http://fts.cardconnect.com/", "ftp://fts.cardconnect.com/",
                     "//fts.cardconnect.com/", "fts.example.com", "fts.cardconnect.com.evil.example",
                     "https://fts.extra.cardconnect.com/", "https://user:secret@fts.cardconnect.com/",
                     "https://fts.cardconnect.com@evil.example/", "https://fts.cardconnect.com:443/",
                     "https://fts.cardconnect.com/cardconnect/rest/auth", "fts.cardconnect.com/other",
                     "https://fts.cardconnect.com/?", "https://fts.cardconnect.com/#",
                     "fts.cardconnect.com?merchid=123", "https://fts.cardconnect.com/#fragment",
                     "https://f\nts.cardconnect.com/", "https://fts.cardconnect.\tcom/",
                     "\x1fhttps://fts.cardconnect.com/", "https://fts.cardconnect.com/\n",
                     "https://fts.cardconnect.com/\x00", "https://ſts.cardconnect.com/",
                     "https://[broken", "x" * 64, "x" * 64 + ".cardconnect.com"):
            with self.subTest(site=site), self.assertRaises(ValueError):
                settings.normalize_site(site)
        self.assertEqual(settings.normalize_site("x" * 63 + ".cardconnect.com"), "x" * 63)

    def test_normalization_does_not_allow_cross_environment_credentials(self):
        for environment, site in (("uat", "fts.cardconnect.com"),
                                  ("production", "HTTPS://FTS-UAT.CARDCONNECT.COM/")):
            with self.subTest(environment=environment), self.assertRaises(ValueError):
                settings.validate_environment({**self.data,"site":site},environment)

    def test_production_and_sandbox_settings_remain_separate(self):
        settings.save(self.base,"uat",self.data)
        production={"site":"https://FTS.cardconnect.com/", "merchant_id":"456",
                    "username":"production-user", "password":"production-test-secret"}
        settings.save(self.base,"production",production)
        self.assertEqual(settings.read(self.base,"uat"),self.data)
        self.assertEqual(settings.read(self.base,"production"),{**production,"site":"fts"})
        self.assertNotIn("password",settings.public_status(self.base)["environments"]["production"])
        self.assertEqual(settings.path_for(self.base,"production").stat().st_mode&0o777,0o600)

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
