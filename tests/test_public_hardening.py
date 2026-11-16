import gzip
from pathlib import Path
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

    def test_gallery_rejects_html_disguised_as_image(self):
        response = self.fixture.owner.post("/api/galleries/99/images", files={"file": ("image.jpg", b"<script>alert(1)</script>", "image/jpeg")})
        self.assertEqual(response.status_code, 400)

    def test_login_throttle_applies_before_verifying_and_ignores_raw_forwarding_headers(self):
        from app import auth_throttle

        client = self.fixture.client()
        with patch.object(auth_throttle, "LIMIT", 1), patch.object(self.fixture.main, "login_staff") as verify:
            response = client.post("/login", data={"username": "different-user", "password": "invalid"},
                                   headers={"X-Forwarded-For": "203.0.113.24"})
        self.assertEqual(response.status_code, 429)
        verify.assert_not_called()
