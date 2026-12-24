"""Hosting login and private ZIP integration on an isolated POS."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import test_locations
from app import storefront, storefront_operator, theme_operator, theme_upload
from src.configure_theme_operator import configure

ORIGIN = "https://pos.example.test"
ROOT = storefront_operator.ROOT
UPLOAD = ROOT + "/themes"
HEADERS = {"origin": ORIGIN}


def package(*, origin=ORIGIN, key="studio", engine="1-restricted", extra="", template="<h1>Private preview</h1>"):
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("README.md", "Distribution notes")
        archive.writestr("previews/desktop.png", b"preview")
        archive.writestr(key + "/theme.json", json.dumps({
            "name": "Studio", "id": key, "engine_version": engine, "version": "1",
            "allowed_origins": [origin], "templates": {"home": "templates/home.html"},
            "styles": ["assets/studio.css"]}))
        archive.writestr(key + "/templates/home.html", template)
        archive.writestr(key + "/assets/studio.css", "h1{color:green}")
        if extra:
            archive.writestr(extra, "extra")
    return buffer.getvalue()


def digest(data):
    return sha256(data).hexdigest()


class HostFixture(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.file = root / "secrets" / "operator.json"
        self.themes = root / "themes"
        self.enterContext(patch.dict(os.environ, {
            "POS_THEME_OPERATOR_FILE": str(self.file), "POS_STOREFRONT_THEME_DIR": str(self.themes),
            "POS_STOREFRONT_ORIGIN": ORIGIN, "POS_STOREFRONT_DESIGN": "garden", "POS_STOREFRONT_PUBLIC": "0"}))
        self.password = secrets.token_urlsafe(32)
        self.zip = package()
        configure("init", [digest(self.zip)], prompt=lambda _: self.password)


class ProvisioningTest(HostFixture):
    def test_private_configuration_and_rotation(self):
        account = theme_operator.read_account()
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertNotIn(self.password, self.file.read_text())
        self.assertTrue(account.accepts(theme_operator.USERNAME, self.password))
        self.assertFalse(account.accepts("staff", self.password))
        with self.assertRaises(ValueError):
            configure("init", [])
        with self.assertRaises(ValueError):
            configure("reset", [], prompt=lambda _: "short")
        with self.assertRaises(ValueError):
            configure("approve", ["invalid"])
        token = theme_operator.start_session(account)
        configure("revoke", [digest(self.zip)])
        new = theme_operator.read_account()
        self.assertFalse(new.approved)
        self.assertFalse(theme_operator.valid_session(new, token))
        configure("approve", [digest(self.zip)])
        self.assertEqual(theme_operator.read_account().approved, account.approved)
        self.assertFalse(theme_operator.valid_session(theme_operator.read_account(), token))
        self.file.chmod(0o644)
        with self.assertRaises(ValueError):
            theme_operator.read_account()

    def test_rejects_mismatched_host_or_unsafe_storage(self):
        for env in ({"POS_STOREFRONT_ORIGIN": "https://other.example.test"},
                    {"POS_STOREFRONT_ORIGIN": ORIGIN + "/path"},
                    {"POS_STOREFRONT_THEME_DIR": str(self.themes.parent)},
                    {"POS_THEME_OPERATOR_FILE": str(self.themes / "secrets.json")},
                    {"POS_THEME_OPERATOR_FILE": "relative/operator.json"}):
            with self.subTest(env=env), patch.dict(os.environ, env), self.assertRaises(ValueError):
                theme_operator.read_account()

    def test_even_approved_archives_must_be_safe_private_and_valid(self):
        link = ZipInfo("studio/assets/link.css")
        link.external_attr = (stat.S_IFLNK | 0o700) << 16
        cases = [b"invalid", package(origin="https://other.example.test"), package(engine="1"),
                 package(extra=link), package(extra="../file"), package(extra="/absolute"),
                 package(extra="studio/assets/Studio.css"), package(extra="studio/assets/script.js"),
                 package(key="garden"), package(key="sunlit-florist"), package(template="missing heading")]
        configure("approve", list(map(digest, cases)))
        account = theme_operator.read_account()
        for i, data in enumerate(cases):
            with self.subTest(case=i), self.assertRaises(ValueError):
                theme_upload.install_zip(account, data)
        with patch.object(theme_upload, "MAX_EXPANDED", 20), self.assertRaises(ValueError):
            theme_upload.install_zip(account, self.zip)
        with self.assertRaises(ValueError):
            theme_upload.install_zip(account, self.zip, current="studio")
        self.assertFalse(any(p.is_dir() for p in self.themes.iterdir()))
        self.assertFalse((self.themes.parent / "file").exists())


class ThemeLoginTest(HostFixture):
    def setUp(self):
        super().setUp()
        self.fixture = test_locations.LocationTest("runTest")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.client = self.fixture.client()
        self.main, self.admin = self.fixture.main, self.fixture.owner
        self.credentials = dict(action="login", username=theme_operator.USERNAME, password=self.password)

    def login(self):
        response = self.client.post(ROOT, data=self.credentials, headers=HEADERS)
        self.assertEqual(response.status_code, 303, response.text)
        self.assertEqual(response.headers["location"], ROOT)
        cookie = response.headers["set-cookie"]
        for flag in (theme_operator.COOKIE, "Secure", "HttpOnly", "SameSite=strict", "Max-Age=900", "Path=/"):
            self.assertIn(flag, cookie)
        return self.client.cookies.get(theme_operator.COOKIE)

    def upload(self, client, data):
        return client.post(UPLOAD, headers=HEADERS, files={"package": ("theme.zip", data, "application/zip")})

    def test_operator_can_install_assign_and_preview_without_activating(self):
        form = self.client.get(ROOT)
        self.assertEqual(form.status_code, 200)
        self.assertIn('autocomplete="username"', form.text)
        self.assertIn('autocomplete="current-password"', form.text)
        self.assertNotIn('name="package"', form.text)
        self.assertIn("no-store", form.headers["cache-control"])
        self.assertEqual(self.client.get("/static/theme-operator.css").status_code, 200)
        self.login()
        self.assertEqual(self.client.get("/api/admin/storefront").status_code, 403)
        self.assertEqual(self.upload(self.admin, self.zip).status_code, 403)
        self.assertEqual(self.upload(self.client, self.zip + b"x").status_code, 400)
        response = self.upload(self.client, self.zip)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("Installed studio", response.text)
        self.assertIn('value="garden" selected', response.text)
        installed = self.themes / "studio"
        self.assertEqual(sorted(p.name for p in installed.rglob("*") if p.is_file()),
                         ["home.html", "studio.css", "theme.json"])
        self.assertEqual(self.upload(self.client, self.zip).status_code, 400)
        self.assertFalse((self.themes / ".previous").exists())
        data = dict(action="save", hosting="1", design="studio")
        self.assertEqual(self.client.post(ROOT, headers=HEADERS, data={**data, "design":"unknown"}).status_code, 400)
        self.assertEqual(self.client.post(ROOT, headers=HEADERS, data=data).status_code, 200)
        with closing(self.main.get_db()) as db:
            self.assertEqual(storefront.design_key(db), "studio")
            self.assertTrue(storefront.hosting_available(db))
            self.assertFalse(storefront.activation_enabled(db))
            self.assertFalse(storefront.live_enabled(db))
            events = db.execute("SELECT field FROM audit_log WHERE tbl='storefront' AND actor=?",
                                (theme_operator.USERNAME,)).fetchall()
            self.assertEqual({r[0] for r in events},
                             {"operator_storefront_design", "operator_storefront_hosting", "theme_zip_sha256"})
        self.assertIn("Private preview", self.admin.get("/api/admin/storefront/preview/").text)

    def test_login_origin_isolation_throttling_and_fail_closed_config(self):
        self.assertEqual(self.client.get("http://pos.example.test" + ROOT).status_code, 403)
        self.assertEqual(self.client.get("https://other.example.test" + ROOT).status_code, 403)
        for headers in ({}, {"origin": "https://other.example.test"}, {**HEADERS, "sec-fetch-site": "same-site"}):
            self.assertEqual(self.client.post(ROOT, headers=headers, data=self.credentials).status_code, 403)
        wrong = {**self.credentials, "password": secrets.token_urlsafe()}
        self.assertEqual(self.client.post(ROOT, headers=HEADERS, data=wrong).status_code, 401)
        with patch.object(self.main, "reserve_auth_attempt", return_value=False):
            self.assertEqual(self.client.post(ROOT, headers=HEADERS, data=self.credentials).status_code, 429)
        self.assertEqual(self.upload(self.client, self.zip).status_code, 403)
        with patch.object(self.main, "LIVE_DEMO", True):
            self.assertEqual(self.client.get(ROOT).status_code, 403)
        self.file.unlink()
        self.assertEqual(self.admin.get(ROOT).status_code, 503)
        with patch.dict(os.environ):
            del os.environ["POS_THEME_OPERATOR_FILE"]
            self.assertEqual(self.upload(self.admin, self.zip).status_code, 403)
            self.assertEqual(self.client.get(ROOT).status_code, 403)

    def test_expiration_logout_and_host_reset_invalidate_sessions(self):
        first = self.login()
        token = self.login()
        account = theme_operator.read_account()
        self.assertFalse(theme_operator.valid_session(account, first))
        self.assertEqual(self.client.post(ROOT, headers=HEADERS, data={"action": "logout"}).status_code, 303)
        self.assertFalse(theme_operator.valid_session(account, token))
        token = self.login()
        with patch("app.theme_operator.time.time", return_value=10**10):
            self.assertFalse(theme_operator.valid_session(account, token))
        new_password = secrets.token_urlsafe(32)
        configure("reset", [], prompt=lambda _: new_password)
        self.assertEqual(self.upload(self.client, self.zip).status_code, 403)
        self.assertEqual(self.client.post(ROOT, headers=HEADERS, data=self.credentials).status_code, 401)
        self.credentials["password"] = new_password
        self.login()
        self.assertIn('name="package"', self.client.get(ROOT).text)
