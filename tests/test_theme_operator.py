"""Central console, isolated shop enrollments and end-to-end private theme checks."""
from contextlib import closing, contextmanager
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

import test_locations
from app import storefront, theme_console as hub, theme_operator as op, theme_recovery, theme_upload
from src.configure_theme_operator import configure_console, configure_shop

ORIGIN = "https://pos.example.test"
OTHER = "https://second.example.test"
STRATA = "https://themes.example.test"
ROOT = op.ROOT
HEADERS = {"origin": STRATA}


def dashboard(origin):
    return ROOT + "/shops/" + origin.removeprefix("https://")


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
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.file = self.root / "first" / "enrollment.json"
        self.themes = self.root / "first" / "themes"
        self.config = self.root / "central" / "console.json"
        self.password = secrets.token_urlsafe(32)
        self.zip = package()
        self.enterContext(patch.dict(os.environ, {"STRATA_THEME_CONSOLE_FILE": str(self.config)}))
        os.environ.pop("POS_THEME_OPERATOR_FILE", None)
        _, self.public = configure_console("init", origin=STRATA, prompt=lambda _: self.password)
        for shop in (ORIGIN, OTHER):
            configure_console("add-shop", shop=shop)
        self.account = hub.read_console()
        self.environments = {}
        for shop, name in [(ORIGIN, "first"), (OTHER, "second")]:
            self.environments[shop] = {
                "POS_THEME_OPERATOR_FILE": str(self.root / name / "enrollment.json"),
                "POS_STOREFRONT_THEME_DIR": str(self.root / name / "themes"),
                "POS_STOREFRONT_ORIGIN": shop, "POS_STOREFRONT_DESIGN": "garden", "POS_STOREFRONT_PUBLIC": "0"}
            with self.shop_env(shop):
                configure_shop("enroll", [digest(self.zip)] if shop == ORIGIN else [],
                               console=STRATA, public_key=self.public)

    @contextmanager
    def shop_env(self, shop):
        with patch.dict(os.environ, self.environments[shop]):
            del os.environ["STRATA_THEME_CONSOLE_FILE"]
            yield


class ProvisioningTest(HostFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(self.shop_env(ORIGIN))

    def test_shop_gets_only_the_public_key_and_its_own_approvals(self):
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.assertNotIn(self.password, self.config.read_text())
        self.assertEqual(set(json.loads(self.file.read_text())),
                         {"origin", "directory", "issuer", "public_key", "approved"})
        account = op.read_enrollment()
        self.assertEqual(account.public_key, self.public)
        self.assertEqual(account.issuer, STRATA)
        self.assertNotIn(self.account.key.private_bytes_raw().hex(), self.file.read_text())
        with self.assertRaises(ValueError):
            configure_shop("enroll", [], console=STRATA, public_key=self.public)
        with self.assertRaises(ValueError):
            configure_shop("approve", ["invalid"])
        configure_shop("revoke", [digest(self.zip)])
        self.assertFalse(op.read_enrollment().approved)
        configure_shop("approve", [digest(self.zip)])
        self.assertEqual(op.read_enrollment().approved, account.approved)
        self.file.chmod(0o644)
        with self.assertRaises(ValueError):
            op.read_enrollment()

    def test_rejects_mismatched_host_or_unsafe_storage(self):
        for env in ({"POS_STOREFRONT_ORIGIN": "https://other.example.test"},
                    {"POS_STOREFRONT_ORIGIN": ORIGIN + "/path"},
                    {"POS_STOREFRONT_THEME_DIR": str(self.themes.parent)},
                    {"POS_THEME_OPERATOR_FILE": str(self.themes / "secrets.json")},
                    {"POS_THEME_OPERATOR_FILE": "relative/operator.json"}):
            with self.subTest(env=env), patch.dict(os.environ, env), self.assertRaises(ValueError):
                op.read_enrollment()

    def test_even_approved_archives_must_be_safe_private_and_valid(self):
        link = ZipInfo("studio/assets/link.css")
        link.external_attr = (stat.S_IFLNK | 0o700) << 16
        cases = [b"invalid", package(origin="https://other.example.test"), package(engine="1"),
                 package(extra=link), package(extra="../file"), package(extra="/absolute"),
                 package(extra="studio/assets/Studio.css"), package(extra="studio/assets/script.js"),
                 package(key="garden"), package(key="sunlit-florist"), package(template="missing heading")]
        configure_shop("approve", list(map(digest, cases)))
        account = op.read_enrollment()
        for i, data in enumerate(cases):
            with self.subTest(case=i), self.assertRaises(ValueError):
                theme_upload.install_zip(account, data)
        with patch.object(theme_upload, "MAX_EXPANDED", 20), self.assertRaises(ValueError):
            theme_upload.install_zip(account, self.zip)
        with self.assertRaises(ValueError):
            theme_upload.install_zip(account, self.zip, current="studio")
        self.assertFalse(any(p.is_dir() for p in self.themes.iterdir()))
        self.assertFalse((self.themes.parent / "file").exists())


class ConsoleTest(HostFixture):
    def setUp(self):
        super().setUp()
        self.client = TestClient(hub.app, base_url=STRATA, follow_redirects=False)
        self.credentials = dict(action="login", username=op.USERNAME, password=self.password)

    def login(self, target=ROOT):
        response = self.client.post(target, data=self.credentials, headers=HEADERS)
        self.assertEqual(response.status_code, 303, response.text)
        self.assertEqual(response.headers["location"], target)
        for flag in (hub.COOKIE, "Secure", "HttpOnly", "SameSite=lax", "Max-Age=900", "Path=/"):
            self.assertIn(flag, response.headers["set-cookie"])
        return self.client.cookies.get(hub.COOKIE)

    def test_one_password_rotation_logout_and_expiry_across_all_shops(self):
        first = self.login()
        token = self.login()
        self.assertFalse(hub.session_valid(self.account, first))
        with patch("app.theme_console.time.time", return_value=time.time()+950):
            self.assertFalse(hub.session_valid(self.account, token))
        self.assertEqual(self.client.post(ROOT, headers=HEADERS, data={"action": "logout"}).status_code, 303)
        self.assertFalse(hub.session_valid(self.account, token))
        self.login()
        new = secrets.token_urlsafe(32)
        _, public = configure_console("reset", prompt=lambda _: new)
        self.assertEqual(public, self.public)
        for shop in self.account.shops:
            self.assertIn('autocomplete="current-password"', self.client.get(dashboard(shop)).text)
        self.assertEqual(self.client.post(ROOT, headers=HEADERS, data=self.credentials).status_code, 401)
        self.credentials["password"] = new
        self.login()
        self.assertIn(dashboard(OTHER), self.client.get(ROOT).text)
        configure_console("remove-shop", shop=OTHER)
        self.assertNotIn(dashboard(ORIGIN), self.client.get(ROOT).text)
        self.login()
        self.assertEqual(self.client.get(dashboard(OTHER)).status_code, 403)

    def test_console_isolation_origin_and_throttling(self):
        form = self.client.get(ROOT)
        self.assertEqual(form.status_code, 200)
        self.assertIn('autocomplete="username"', form.text)
        self.assertIn('autocomplete="current-password"', form.text)
        self.assertIn("no-store", form.headers["cache-control"])
        self.assertNotIn(dashboard(ORIGIN), form.text)
        self.assertEqual(self.client.get("/static/theme-operator.css").status_code, 200)
        self.assertEqual(self.client.get("http://themes.example.test" + ROOT).status_code, 403)
        self.assertEqual(self.client.get(ORIGIN + ROOT).status_code, 403)
        for headers in ({}, {"origin": ORIGIN}, {**HEADERS, "sec-fetch-site": "same-site"}):
            self.assertEqual(self.client.post(ROOT, headers=headers, data=self.credentials).status_code, 403)
        with patch.object(hub.auth_throttle, "reserve", return_value=False):
            self.assertEqual(self.client.post(ROOT, headers=HEADERS, data=self.credentials).status_code, 429)
        self.login()
        self.assertEqual(self.client.get("/api/admin/storefront").status_code, 404)
        with patch.object(hub, "HTTPSConnection") as connection:
            self.assertEqual(self.client.get(ROOT + "/shops/unknown.example.test").status_code, 403)
            connection.assert_not_called()
            connection.return_value.getresponse.return_value.status = 307
            self.assertEqual(self.client.get(dashboard(ORIGIN)).status_code, 502)
            self.assertEqual(connection.call_count, 1)
        self.config.unlink()
        self.assertEqual(self.client.get(ROOT).status_code, 503)


class DeploymentTest(HostFixture):
    login = ConsoleTest.login

    def setUp(self):
        super().setUp()
        self.fixture = test_locations.LocationTest("runTest")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.main = self.fixture.main
        self.databases = {ORIGIN: self.main.DB, OTHER: str(self.root / "other.sqlite")}
        with closing(sqlite3.connect(self.main.DB)) as db, closing(sqlite3.connect(self.databases[OTHER])) as second:
            db.backup(second)
        self.client = TestClient(hub.app, base_url=STRATA, follow_redirects=False)
        self.credentials = dict(action="login", username=op.USERNAME, password=self.password)
        self.calls = []
        fixture = self

        class LocalHTTPS:
            def __init__(self, host, timeout):
                self.shop = "https://" + host

            def request(self, method, path, body, headers):
                fixture.assertEqual((method, path), ("POST", op.COMMAND))
                fixture.assertEqual(set(headers), {"Authorization", "Content-Type"})
                fixture.calls.append((self.shop, body))
                self.response = fixture.command(self.shop, headers["Authorization"], body)

            def getresponse(self):
                self.status = self.response.status_code
                return self

            def read(self, limit):
                return self.response.content[:limit]

            def close(self):
                pass

        self.enterContext(patch.object(hub, "HTTPSConnection", LocalHTTPS))

    def command(self, shop, auth, body=b""):
        with self.shop_env(shop), patch.object(self.main, "DB", self.databases[shop]):
            client = TestClient(self.main.app, base_url=shop, follow_redirects=False)
            return client.post(op.COMMAND, headers={"authorization": auth}, content=body)

    def upload(self, shop, payload):
        return self.client.post(dashboard(shop) + "/themes", headers=HEADERS,
                                files={"package": ("theme.zip", payload, "application/zip")})

    def test_one_login_two_shops_restricted_upload_assignment_audit_and_preview(self):
        with self.shop_env(ORIGIN):
            redirect = self.fixture.client().get(ROOT)
            self.assertEqual(redirect.headers["location"], STRATA + dashboard(ORIGIN))
        self.login(dashboard(ORIGIN))
        self.assertIn('name="package"', self.client.get(dashboard(ORIGIN)).text)
        self.assertNotIn('name="package"', self.client.get(dashboard(OTHER)).text)
        self.assertEqual(self.upload(ORIGIN, self.zip + b"x").status_code, 400)
        # Even an erroneous second host approval cannot change a restricted manifest.
        with self.shop_env(OTHER):
            configure_shop("approve", [digest(self.zip)])
        self.assertEqual(self.upload(OTHER, self.zip).status_code, 400)
        self.assertFalse(any(body for shop, body in self.calls))
        self.assertEqual(self.command(OTHER, "Bearer " + op.sign_command(
            self.account, OTHER, "install", self.zip), self.zip).status_code, 400)
        response = self.upload(ORIGIN, self.zip)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("Installed studio", response.text)
        self.assertIn('value="garden" selected', response.text)
        self.assertEqual(sorted(p.name for p in (self.themes / "studio").rglob("*") if p.is_file()),
                         ["home.html", "studio.css", "theme.json"])
        self.assertEqual(self.upload(ORIGIN, self.zip).status_code, 400)
        self.assertFalse((self.themes / ".previous").exists())
        selection = dict(action="save", hosting="1", design="studio")
        self.assertEqual(self.client.post(dashboard(ORIGIN), headers=HEADERS, data=selection).status_code, 200)
        other = self.client.get(dashboard(OTHER))
        self.assertNotIn("studio", other.text)
        self.assertIn('value="garden" selected', other.text)
        self.assertNotEqual(self.client.post(dashboard(OTHER), headers=HEADERS, data=selection).status_code, 200)
        with closing(sqlite3.connect(self.databases[OTHER])) as db:
            self.assertEqual(storefront.design_key(db), "garden")
            self.assertFalse(storefront.hosting_available(db))
        with self.shop_env(ORIGIN), closing(self.main.get_db()) as db:
            self.assertEqual(storefront.design_key(db), "studio")
            self.assertTrue(storefront.hosting_available(db))
            self.assertFalse(storefront.activation_enabled(db))
            self.assertFalse(storefront.live_enabled(db))
            events = db.execute("SELECT field FROM audit_log WHERE tbl='storefront' AND actor=?", (op.USERNAME,))
            self.assertEqual({r[0] for r in events},
                             {"operator_storefront_design", "operator_storefront_hosting", "theme_zip_sha256"})
            self.assertIn("Private preview", self.fixture.owner.get("/api/admin/storefront/preview/").text)

    def test_commands_are_bound_to_one_shop_action_body_and_use(self):
        auth = "Bearer " + op.sign_command(self.account, ORIGIN, "view", b"")
        self.assertEqual(self.command(OTHER, auth).status_code, 403)
        self.assertEqual(self.command(ORIGIN, auth, b"changed").status_code, 403)
        self.assertEqual(self.command(ORIGIN, auth).status_code, 200)
        self.assertEqual(self.command(ORIGIN, auth).status_code, 403)
        for console in (replace(self.account, origin="https://different.example.test"),
                        replace(self.account, key=Ed25519PrivateKey.generate())):
            other = "Bearer " + op.sign_command(console, ORIGIN, "view", b"")
            self.assertEqual(self.command(ORIGIN, other).status_code, 403)
        with patch("app.theme_operator.time.time", return_value=time.time()-100):
            old = "Bearer " + op.sign_command(self.account, ORIGIN, "view", b"")
        self.assertEqual(self.command(ORIGIN, old).status_code, 403)
        with patch.object(self.main, "LIVE_DEMO", True):
            self.assertEqual(self.command(ORIGIN, auth).status_code, 403)
        with self.shop_env(ORIGIN):
            self.assertEqual(self.fixture.owner.post(op.COMMAND, content=self.zip).status_code, 403)
            self.assertEqual(self.fixture.owner.post(ROOT, data=self.credentials).status_code, 403)
            self.assertEqual(self.fixture.owner.get(OTHER + ROOT).status_code, 403)
            self.file.unlink()
            self.assertEqual(self.fixture.owner.get(ROOT).status_code, 503)
        self.assertEqual(self.fixture.client().get(ROOT).status_code, 403)
        self.assertEqual(self.fixture.owner.post(op.COMMAND).status_code, 403)


class HiddenPageTest(unittest.TestCase):
    """A normal installed POS can manage private themes without a separate service."""
    def setUp(self):
        from app import storefront_operator
        self.operator = storefront_operator
        self.fixture = test_locations.LocationTest("runTest")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.pos, self.client = self.fixture.main, self.fixture.owner
        self.enterContext(patch.dict(os.environ, {"POS_DB": self.pos.DB, "POS_STOREFRONT_PUBLIC": "0",
                                               "POS_STOREFRONT_DESIGN": "garden", "POS_DEMO": "0"}))
        for key in ("POS_STOREFRONT_ORIGIN", "POS_STOREFRONT_THEME_DIR", "POS_THEME_OPERATOR_FILE", "STRATA_THEME_CONSOLE_FILE"):
            os.environ.pop(key, None)
        self.enterContext(patch.object(storefront_operator, "authenticate", return_value=True))
        self.headers = {"origin": ORIGIN}
        self.zip = package()
        self.selection = {"action": "save", "hosting": "1", "design": "studio"}
        self.upload_url = ROOT + "/install"

    def login(self):
        response = self.client.post(ROOT, headers=self.headers, data={"action": "view", "username": op.USERNAME})
        self.assertEqual(response.status_code, 303, response.text)
        self.assertEqual(response.headers["location"], ROOT)
        for flag in (self.operator.LOCAL_COOKIE, "Secure", "HttpOnly", "SameSite=strict", "Max-Age=900"):
            self.assertIn(flag, response.headers["set-cookie"])
        return self.client.get(ROOT)

    def upload(self, archive=None, address=ORIGIN, fingerprint=None):
        archive = self.zip if archive is None else archive
        return self.client.post(self.upload_url, headers=self.headers,
                                data={"address": address, "fingerprint": fingerprint or digest(archive)},
                                files={"package": ("approved.zip", archive, "application/zip")})

    def test_database_upgrade_recovers_active_and_inactive_designs_before_first_request(self):
        self.login()
        self.assertEqual(self.upload().status_code, 200)
        self.assertEqual(self.upload(package(key="spare")).status_code, 200)
        self.assertEqual(self.client.post(ROOT, data=self.selection, headers=self.headers).status_code, 200)
        source, _ = theme_upload.local_target()
        target = source.parent / "next release.sqlite"
        with closing(self.pos.get_rw()) as db, closing(sqlite3.connect(target)) as staged:
            storefront.set_activation(db, True)
            db.commit()
            rows = dict(db.execute("SELECT design, sealed FROM storefront_theme_recovery"))
            self.assertEqual(set(rows), {"studio", "spare"})
            self.assertNotIn(b"Private preview", rows["studio"])
            self.assertNotIn(ORIGIN.encode(), rows["studio"])
            db.backup(staged)
        # Staff exports must remain portable and cannot enroll another shop.
        categories = "records settings branding galleries catalog reference".split()
        backup = self.client.get("/api/admin/backup/download", params={"category": categories})
        self.assertEqual(backup.status_code, 200)
        with ZipFile(BytesIO(backup.content)) as archive:
            self.assertNotIn(b"storefront_theme_recovery", archive.read("manifest.json"))
            self.assertFalse(any("storefront-themes" in n or "theme_recovery" in n for n in archive.namelist()))
        with patch.object(self.pos, "DB", str(target)), patch.dict(os.environ, {"POS_DB": str(target)}):
            destination, pin = theme_upload.local_target()
            self.assertIsNone(pin)
            with TestClient(self.pos.app, base_url=ORIGIN):
                self.assertFalse(self.pos.THEME_RECOVERY_WARNING)
                self.assertIn("Private preview", self.client.get("/api/admin/storefront/preview/").text)
                self.assertEqual(theme_upload.local_target()[1], ORIGIN)
                self.assertIn("spare", dict(self.operator.available_themes()))
                self.assertFalse(destination.stat().st_mode & 0o077)
                for f in source.rglob("*"):
                    if f.is_file():
                        self.assertEqual(f.read_bytes(), (destination / f.relative_to(source)).read_bytes())
            with closing(self.pos.get_rw()) as db, patch.object(theme_upload, "install_directory") as install:
                self.assertEqual(theme_recovery.synchronize(db, self.pos.SECRET), 2)
                install.assert_not_called()
                self.assertEqual(storefront.design_key(db), "studio")
                self.assertTrue(storefront.live_enabled(db))
                self.assertEqual(dict(db.execute("SELECT design, sealed FROM storefront_theme_recovery")), rows)

    def test_first_upgrade_protects_existing_installs_and_checks_assignment(self):
        root, _ = theme_upload.local_target()
        # Simulate a release predating recovery storage.
        theme_upload.install_local(self.zip, address=ORIGIN, fingerprint=digest(self.zip),
                                   browser_origin=ORIGIN, current="garden")
        self.operator.manage(self.pos, "save", "1", "studio")
        (root / "studio" / "notes.txt").write_text("never ship")
        secret = root.parent / "persistent.key"
        secret.write_bytes(self.pos.SECRET)
        command = [sys.executable, "-m", "app.theme_recovery", "--expect"]
        env = dict(os.environ, POS_SECRET=str(secret))
        check = subprocess.run([*command, "studio"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("protected: 1", check.stdout)
        self.assertNotEqual(subprocess.run([*command, "other"], env=env, capture_output=True, timeout=30).returncode, 0)
        (root / "studio").rename(root.parent / "old-studio")
        with closing(self.pos.get_rw()) as db:
            self.assertEqual(theme_recovery.synchronize(db, self.pos.SECRET), 1)
            self.assertFalse((root / "studio" / "notes.txt").exists())
            self.assertTrue((root / "studio" / "theme.json").is_file())

    def test_recovery_requires_the_service_key_and_an_eligible_matching_installation(self):
        self.login()
        self.assertEqual(self.upload().status_code, 200)
        self.operator.manage(self.pos, "save", "1", "studio")
        root, _ = theme_upload.local_target()
        root.rename(root.parent / "old")
        with closing(self.pos.get_rw()) as db:
            for change in ({"POS_DEMO": "live"}, {"POS_DEMO": "1"}, {"POS_THEME_OPERATOR_FILE": "invalid"},
                           {"STRATA_THEME_CONSOLE_FILE": "invalid"}):
                with self.subTest(change=change), patch.dict(os.environ, change):
                    self.assertEqual(theme_recovery.synchronize(db, self.pos.SECRET), 0)
                    self.assertFalse(root.exists())
            for change, key in (({}, secrets.token_bytes(32)), ({"POS_STOREFRONT_ORIGIN": OTHER}, self.pos.SECRET),
                                ({"POS_STOREFRONT_ORIGIN": ""}, self.pos.SECRET)):
                with self.subTest(change=change), patch.dict(os.environ, change):
                    with self.assertRaises(ValueError):
                        theme_recovery.synchronize(db, key)
                    self.assertFalse(root.exists())
            root.symlink_to(root.parent / "old", target_is_directory=True)
            with self.assertRaises(ValueError):
                theme_recovery.synchronize(db, self.pos.SECRET)
            root.unlink()
            root.mkdir(mode=0o700)
            (root / "installation.txt").write_text(OTHER)
            with self.assertRaises(ValueError):
                theme_recovery.synchronize(db, self.pos.SECRET)
            self.assertEqual((root / "installation.txt").read_text(), OTHER)
            self.assertFalse((root / "studio").exists())

    def test_corrupt_recovery_keeps_assignment_and_warns_only_the_operator(self):
        self.login()
        self.assertEqual(self.upload().status_code, 200)
        self.operator.manage(self.pos, "save", "1", "studio")
        root, _ = theme_upload.local_target()
        with closing(self.pos.get_rw()) as db, db:
            db.execute("UPDATE storefront_theme_recovery SET sealed=randomblob(80)")
        original = root / "studio" / "theme.json"
        data = original.read_bytes()
        with closing(self.pos.get_rw()) as db, self.assertRaises(ValueError):
            theme_recovery.synchronize(db, self.pos.SECRET)
        self.assertEqual(original.read_bytes(), data)
        root.rename(root.parent / "old")
        with patch.object(self.pos, "THEME_RECOVERY_WARNING", False, create=True):
            with self.assertLogs(theme_recovery.LOG, "ERROR"):
                theme_recovery.startup(self.pos)
            self.assertFalse(root.exists())
            self.assertIn("Private theme check failed", self.client.get(ROOT).text)
            self.assertNotIn("Private theme check failed", self.client.get("/api/admin/storefront/preview/").text)
            with closing(self.pos.get_db()) as db:
                self.assertEqual(storefront.design_key(db), "studio")
                self.assertTrue(storefront.hosting_available(db))

    def test_install_and_assign_with_all_bundled_choices_but_no_publication(self):
        page = self.client.get(ROOT)
        self.assertIn("Open management", page.text)
        self.assertNotIn("Assigned design", page.text)
        self.assertIn("no-store", page.headers["cache-control"])
        page = self.login()
        self.assertIn("Install a private theme", page.text)
        self.assertNotIn("All shops", page.text)
        self.assertIn('value="garden" selected', page.text)
        self.assertIn('value="0" selected', page.text)
        self.assertIn('value="virginia-heritage"', page.text)
        self.assertNotIn('value="studio"', page.text)
        ready = self.upload()
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertIn("Installed studio", ready.text)
        self.assertIn('value="garden" selected', ready.text)
        self.assertIn('value="studio"', ready.text)
        self.assertIn('value="virginia-heritage"', ready.text)
        self.assertIn('value="0" selected', ready.text)
        self.assertEqual(self.upload().status_code, 400)
        response = self.client.post(ROOT, data=self.selection, headers=self.headers)
        self.assertIn("Hosting settings saved.", response.text)
        self.assertIn('value="studio" selected', self.client.get(ROOT).text)
        with closing(self.pos.get_db()) as db:
            self.assertEqual(storefront.design_key(db), "studio")
            self.assertTrue(storefront.hosting_available(db))
            self.assertFalse(storefront.live_enabled(db))
            self.assertEqual({row[0] for row in db.execute("SELECT field FROM audit_log WHERE tbl='storefront' AND actor=?",
                                                          (op.USERNAME,))},
                             {"theme_zip_sha256", "operator_storefront_design", "operator_storefront_hosting"})
        self.assertIn("Private preview", self.client.get("/api/admin/storefront/preview/").text)
        # The operator's site pin survives a new browser session but not a change of installation.
        other = Path(self.pos.DB).with_name("other.sqlite")
        other.touch()
        for settings in ({"POS_DB": str(other)}, {"POS_STOREFRONT_ORIGIN": OTHER},
                         {"POS_STOREFRONT_ORIGIN": ""}, {"POS_DEMO": "live"}):
            with self.subTest(settings=settings), patch.dict(os.environ, settings):
                self.assertNotIn("studio", dict(self.operator.available_themes()))
                with self.assertRaises(ValueError):
                    self.operator.storefront_themes.load("studio")
        with patch.dict(os.environ, {"POS_STOREFRONT_ORIGIN": OTHER}):
            self.assertEqual(self.client.post(ROOT, data=self.selection, headers=self.headers).status_code, 400)
            self.assertNotIn("Private preview", self.client.get("/api/admin/storefront/preview/").text)
        with closing(self.pos.get_rw()) as db, db:
            storefront.set_activation(db, True)
        self.client.post(ROOT, headers=self.headers, data={**self.selection, "hosting": "0", "design": "garden"})
        with closing(self.pos.get_db()) as db:
            self.assertFalse(storefront.activation_enabled(db))
            self.assertEqual(storefront.design_key(db), "garden")

    def test_private_upload_needs_independent_approval_matching_installation_and_manifest(self):
        self.login()
        for fields in ({"fingerprint": "f"*64}, {"fingerprint": "bad"}, {"address": OTHER},
                       {"archive": package(origin=OTHER)}, {"archive": package(engine="1")},
                       {"archive": package(key="garden")}, {"archive": package(template="bad layout")}):
            with self.subTest(fields=tuple(fields)):
                self.assertEqual(self.upload(**fields).status_code, 400)
        self.assertIsNone(theme_upload.local_target()[1])
        self.assertNotIn("studio", dict(self.operator.available_themes()))
        with patch.dict(os.environ, {"POS_STOREFRONT_ORIGIN": OTHER}):
            self.assertEqual(self.upload().status_code, 400)
            self.assertNotIn('name="package"', self.client.get(ROOT).text)
        with patch.dict(os.environ, {"POS_STOREFRONT_ORIGIN": ORIGIN}):
            self.assertEqual(self.upload().status_code, 200)
        self.assertEqual(theme_upload.local_target()[1], ORIGIN)
        self.assertNotIn("studio", dict(self.operator.storefront_themes.DEMO_THEMES))
        with patch.dict(os.environ, {"POS_THEME_OPERATOR_FILE": "invalid"}):
            self.assertEqual(self.client.get(ROOT).status_code, 503)
            self.assertEqual(self.upload().status_code, 403)
            self.assertEqual(self.client.post(ROOT, headers=self.headers, data=self.selection).status_code, 403)

    def test_operator_session_is_bound_to_admin_and_origin_with_expiry_and_logout(self):
        self.assertEqual(self.fixture.client().get(ROOT).status_code, 403)
        self.assertEqual(self.upload().status_code, 403)
        self.assertEqual(self.client.post(ROOT, headers=self.headers, data=self.selection).status_code, 403)
        self.login()
        cookie = self.client.cookies.get(self.operator.LOCAL_COOKIE)
        for headers in ({}, {"origin": OTHER}, {"origin": ORIGIN, "sec-fetch-site": "same-site"}):
            self.assertEqual(self.client.post(ROOT, data=self.selection, headers=headers).status_code, 403)
        second = self.fixture.client()
        second.post("/login", data={"username": "admin", "password": "owner password long"})
        second.cookies.set(self.operator.LOCAL_COOKIE, cookie)
        self.assertIn("Open management", second.get(ROOT).text)
        self.assertEqual(second.post(self.upload_url, headers=self.headers).status_code, 403)
        with patch.object(self.operator.time, "time", return_value=time.time()+950):
            self.assertEqual(self.upload().status_code, 403)
            self.assertIn("Open management", self.client.get(ROOT).text)
        self.assertEqual(self.client.post(ROOT, data={"action": "logout"}, headers=self.headers).status_code, 303)
        self.client.cookies.set(self.operator.LOCAL_COOKIE, cookie)
        self.assertIn("Open management", self.client.get(ROOT).text)
        self.assertEqual(self.upload().status_code, 403)
        self.assertEqual(self.client.get("/api/admin/storefront").status_code, 200)

    def test_install_leaves_existing_live_design_and_host_managed_files_untouched(self):
        self.operator.manage(self.pos, "save", "1", "virginia-heritage")
        with closing(self.pos.get_rw()) as db, db:
            storefront.set_activation(db, True)
        page = self.login()
        self.assertIn('value="virginia-heritage" selected', page.text)
        self.assertIn('value="1" selected', page.text)
        self.assertEqual(self.upload().status_code, 200)
        self.assertEqual(self.upload(package(key="second-studio")).status_code, 200)
        with closing(self.pos.get_db()) as db:
            self.assertTrue(storefront.live_enabled(db))
            self.assertEqual(storefront.design_key(db), "virginia-heritage")
        root, _ = theme_upload.local_target()
        other = root.parent / "managed"
        (other / "managed-design").mkdir(parents=True)
        with patch.dict(os.environ, {"POS_STOREFRONT_THEME_DIR": str(other)}):
            self.assertEqual(self.upload(package(key="managed-design")).status_code, 400)
            self.assertFalse((root / "managed-design").exists())
            self.assertIn("studio", dict(self.operator.available_themes()))

    def test_existing_control_panel_does_not_require_an_upload_folder(self):
        with patch.dict(os.environ, {"POS_DB": ""}):
            page = self.login()
            self.assertNotIn('name="package"', page.text)
            saved = self.client.post(ROOT, headers=self.headers,
                                     data={"action": "save", "hosting": "1", "design": "atelier"})
            self.assertIn('value="atelier" selected', saved.text)
            self.assertIn('value="1" selected', saved.text)
            with closing(self.pos.get_db()) as db:
                self.assertFalse(storefront.live_enabled(db))
