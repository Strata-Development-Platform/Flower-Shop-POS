import gzip
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import test_locations


class PublicHardeningTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_locations.LocationTest("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_archive_html_is_sandboxed(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(self.fixture.main, "PRINTS", Path(temp)):
            with gzip.open(Path(temp) / "1-invoice.html.gz", "wt") as out:
                out.write('<script>alert(1)</script><p>Invoice</p>')
            response = self.fixture.owner.get("/print/1/invoice?format=original")
            self.assertEqual(response.status_code, 200)
            self.assertIn("sandbox", response.headers["content-security-policy"])
            self.assertIn("default-src 'none'", response.headers["content-security-policy"])

    def test_invalid_json_and_invalid_new_customer_return_client_errors(self):
        owner = self.fixture.owner
        self.assertEqual(owner.post("/api/orders", content="{", headers={"content-type": "application/json"}).status_code, 400)
        self.assertEqual(owner.post("/api/orders", json={"items": [], "new_customer": "not an object"}).status_code, 400)
        self.assertEqual(owner.post("/api/order/1/status", json=[]).status_code, 400)

    def test_legacy_commands_reject_malformed_and_oversized_json(self):
        owner = self.fixture.owner
        path = "/api/order/1/note"
        headers = {"content-type": "application/json; charset=utf-8"}
        for raw in ('{"text":', "[]", '{"text": {"nested": true}}', '{"text":"hi","number":1e999}'):
            self.assertEqual(owner.post(path, content=raw, headers=headers).status_code, 400)
        self.assertEqual(owner.post(path, content='{"text":"not JSON media"}').status_code, 415)
        with patch.object(self.fixture.main, "STANDARD_JSON_LIMIT", 32):
            chunks = iter([b'{"text":"', b'x' * 32, b'"}'])
            self.assertEqual(owner.post(path, content=chunks, headers=headers).status_code, 413)
        self.assertEqual(owner.post(path, json={"text": "Ordinary note"}).status_code, 200)
        self.assertEqual(owner.post("/api/admin/locations", json=[]).status_code, 400)
        self.assertEqual(owner.post("/api/order/1/credit-memo", json={"note": "Recorded memo"}).status_code, 200)

    def test_browser_protections_apply_to_shells_and_rejections(self):
        owner = self.fixture.owner
        for path in ("/", "/static/index.html", "/delivery-log"):
            with self.subTest(path=path):
                response = owner.get(path)
                self.assertEqual(response.status_code, 200)
                policy = response.headers["content-security-policy"]
                if path == "/delivery-log":
                    self.assertIn("default-src 'self'", policy)
                    self.assertIn("frame-ancestors 'none'", policy)
                else:
                    self.assertIn("script-src 'self'", policy)
                    self.assertIn("object-src 'none'", policy)
                self.assertEqual(response.headers["x-content-type-options"], "nosniff")
                self.assertEqual(response.headers["x-frame-options"], "DENY" if path == "/delivery-log" else "SAMEORIGIN")
                self.assertEqual(response.headers["referrer-policy"], "no-referrer" if path == "/delivery-log" else "same-origin")
        for headers in ({"Sec-Fetch-Site": "same-site"}, {"Origin": "null"}, {"Origin": ""}):
            response = owner.post("/api/order/1/note", json={"text": "Blocked note"}, headers=headers)
            self.assertEqual(response.status_code, 403)
            self.assertIn("no-store", response.headers["cache-control"])

    def test_catalog_uses_one_database_connection_for_access_rules(self):
        with patch.object(self.fixture.main, "get_db", wraps=self.fixture.main.get_db) as reads:
            response = self.fixture.owner.get("/api/catalog?page=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(reads.call_count, 3)

    def test_login_rejects_oversized_forms_before_hashing(self):
        client = self.fixture.client()
        with patch.object(self.fixture.main, "login_staff") as verify:
            response = client.post("/login", data={"username": "someone", "password": "x" * (17 * 1024)})
        self.assertEqual(response.status_code, 413)
        verify.assert_not_called()

    def test_gallery_rejects_html_disguised_as_image(self):
        response = self.fixture.owner.post("/api/galleries/99/images", files={"file": ("image.jpg", b"<script>alert(1)</script>", "image/jpeg")})
        self.assertEqual(response.status_code, 400)

    def test_gallery_enforces_the_total_multipart_limit_before_processing_images(self):
        owner = self.fixture.owner
        main = self.fixture.main
        path = "/api/galleries/99/images"
        headers = {"content-type": "multipart/form-data; boundary=test"}
        prefix = b'--test\r\nContent-Disposition: form-data; name="file"; filename="image.jpg"\r\n\r\n'
        data = prefix + b"x" * 128 + b"\r\n--test--\r\n"
        with patch.object(main, "GALLERY_UPLOAD_LIMIT", 128), patch.object(main.proposal_images, "clean_image") as clean:
            self.assertEqual(owner.post(path, content=data, headers=headers).status_code, 413)
            self.assertEqual(owner.post(path, content=iter([prefix, data[len(prefix):]]), headers=headers).status_code, 413)
            clean.assert_not_called()

        with sqlite3.connect(main.DB) as db:
            db.executescript(Path("src/schema_reference.sql").read_text())
            db.execute("INSERT INTO galleries(id,name) VALUES (99,'Test')")
        image = (main.APP / "static" / "flowers" / "counter.webp").read_bytes()
        with tempfile.TemporaryDirectory() as temp, patch.object(main, "GALLERY_FILES", temp):
            response = owner.post(path, files=[("file", ("one.webp", image, "image/webp")),
                                               ("file", ("two.webp", image, "image/webp"))])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([row["name"] for row in response.json()["saved"]], ["one.webp", "two.webp"])

    def test_login_throttle_applies_before_verifying_and_ignores_raw_forwarding_headers(self):
        from app import auth_throttle

        client = self.fixture.client()
        with patch.object(auth_throttle, "LIMIT", 1), patch.object(self.fixture.main, "login_staff") as verify:
            response = client.post("/login", data={"username": "different-user", "password": "invalid"},
                                   headers={"X-Forwarded-For": "203.0.113.24"})
        self.assertEqual(response.status_code, 429)
        verify.assert_not_called()
