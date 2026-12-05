import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from app import storefront


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.NamedTemporaryFile()
        self.addCleanup(self.temp.close)
        class Pos:
            def get_rw(inner):
                db = sqlite3.connect(self.temp.name)
                db.row_factory = sqlite3.Row
                return db
            def read_settings(inner, db, location=None):
                return {"shop_name":"Flower Shop", "shop_phone":"8045550142", "shop_email":"shop@example.test",
                        "shop_website":"example.test", "shop_addr1":"12 Main St", "shop_addr2":"Town, VA 23181"}
            def now_iso(inner): return "2026-01-01T00:00:00Z"
            def audit(inner, *args): pass
        self.pos = Pos()
        with self.pos.get_rw() as db:
            db.execute(storefront.STATE_SCHEMA)
            db.execute(storefront.PHOTO_SCHEMA)
            db.execute("CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT)")
            db.execute("CREATE TABLE locations(id INTEGER PRIMARY KEY,name TEXT,active INTEGER)")
            db.execute("INSERT INTO locations VALUES(1,'Main',1)")
            db.execute("CREATE TABLE shop_print_logo(id INTEGER PRIMARY KEY,mime TEXT,data BLOB)")
            db.execute("INSERT INTO shop_print_logo VALUES(1,'image/png',?)", (b'logo',))

    def test_initial_draft_imports_once_and_preserves_changes(self):
        with self.pos.get_rw() as db, patch.object(storefront.proposal_images, "clean_image", return_value=("image/png", b'clean-logo')):
            storefront.initialize_website_draft(db, self.pos)
            _, draft, _, _ = storefront.state(db, self.pos)
            self.assertEqual(draft["shop"]["phone"], "8045550142")
            self.assertEqual(draft["shop"]["website_url"], "https://example.test")
            self.assertEqual(draft["locations"][0]["region"], "VA")
            self.assertTrue(draft["shop"]["logo"])
            draft["shop"]["name"] = "Edited"
            db.execute("UPDATE storefront SET draft=? WHERE id=1", (storefront.serialized(draft),))
            storefront.initialize_website_draft(db, self.pos)
            self.assertEqual(storefront.state(db, self.pos)[1]["shop"]["name"], "Edited")

    def test_website_root_and_both_pos_paths_remain_separate(self):
        def request(path):
            return SimpleNamespace(state=SimpleNamespace(storefront_live=True),
                                   url=SimpleNamespace(path=path), query_params={})
        self.assertTrue(storefront.public_request(request("/")))
        self.assertFalse(storefront.public_request(request("/POS")))
        self.assertFalse(storefront.public_request(request("/pos")))
        self.assertEqual(storefront.pos_home(request("/")), "/POS")

    def test_launch_is_explicit_atomic_and_requires_hosting(self):
        with self.pos.get_rw() as db:
            storefront.initialize_website_draft(db, self.pos)
            draft = storefront.state(db, self.pos)[1]
        with patch.object(storefront.proposal_images, "clean_image", return_value=("image/png", b'clean-logo')), patch.object(storefront, "design_label", return_value="Garden"), patch.dict("os.environ", {"POS_STOREFRONT_PUBLIC":"0"}):
            with self.assertRaises(ValueError):
                storefront.save(self.pos, {"revision":0,"draft":draft}, operation="launch")
            with self.pos.get_rw() as db:
                self.assertFalse(storefront.activation_enabled(db))
        with patch.object(storefront, "design_label", return_value="Garden"), patch.dict("os.environ", {"POS_STOREFRONT_PUBLIC":"1"}):
            invalid = {**draft, "shop": {**draft["shop"], "website_url": ""}}
            with self.assertRaises(ValueError):
                storefront.save(self.pos, {"revision":0,"draft":invalid}, operation="launch")
            with self.pos.get_rw() as db:
                self.assertFalse(storefront.activation_enabled(db))
                self.assertEqual(storefront.state(db, self.pos)[0], 0)
            result = storefront.save(self.pos, {"revision":0,"draft":draft}, operation="launch")
            self.assertTrue(result["live_enabled"])
            with self.assertRaises(storefront.OutdatedDraft):
                storefront.save(self.pos, {"revision":0,"draft":draft}, operation="launch")
