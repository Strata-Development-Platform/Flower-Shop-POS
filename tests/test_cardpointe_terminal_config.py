import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from app import cardpointe_terminal_config as config

class TerminalConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name)/"gateway"
        self.data={"merchant_id":"123456","api_key":"test-key","registers":{"1":"HSN123","2":"HSN456"}}

    def test_private_roundtrip(self):
        self.assertIsNone(config.read(self.base))
        config.save(self.base,self.data)
        self.assertEqual(config.read(self.base),self.data)
        self.assertEqual(config.path_for(self.base).stat().st_mode&0o777,0o600)
        public=config.public(self.base)
        self.assertNotIn("api_key",public)
        self.assertFalse(public["payment_enabled"])
        self.assertEqual(public["registers"],self.data["registers"])

    def test_duplicate_device(self):
        with self.assertRaises(ValueError):
            config.save(self.base,{**self.data,"registers":{"1":"HSN123","2":"HSN123"}})

    def test_invalid_register(self):
        for value in ("01","-1","0","not-id"):
            with self.assertRaises(ValueError):
                config.validate({**self.data,"registers":{value:"HSN123"}})

    def test_unsafe_permissions(self):
        config.save(self.base,self.data)
        config.path_for(self.base).chmod(0o644)
        with self.assertRaises(ValueError):
            config.read(self.base)

    def test_exclusive_lock(self):
        with config.lock(self.base):
            with self.assertRaises(BlockingIOError):
                with config.lock(self.base):
                    self.fail("Concurrent terminal operation was allowed")

    def test_environment_files_are_isolated(self):
        config.save(self.base,self.data)
        config.save(self.base,{**self.data,"api_key":"other-key"},"production")
        self.assertEqual(config.read(self.base)["api_key"],"test-key")
        self.assertEqual(config.read(self.base,"production")["api_key"],"other-key")
        self.assertNotEqual(config.path_for(self.base),config.path_for(self.base,"production"))
