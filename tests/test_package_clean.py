from html.parser import HTMLParser
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from app import build_revision
from app.stage_print_connector import FILENAME, REQUIRED as CONNECTOR_FILES
from src.package_clean import MANIFEST, REQUIRED, build
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles


class ScriptOrder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and (src := dict(attrs).get('src', '')).startswith('/static/'):
            self.paths.append('app' + src.split('?', 1)[0])


class CleanPackageTest(unittest.TestCase):
    def test_packaged_application_initializes_clean_database(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            release = Path(temp) / 'release.zip'
            unpacked = Path(temp) / 'unpacked'
            build(root, release)
            with ZipFile(release) as archive:
                archive.extractall(unpacked)
                self.assertEqual({name for name in archive.namelist() if name.startswith("connect_service/")},
                                 {"connect_service/" + name for name in
                                  ("provider.py", "register.py", "service.py", "sandbox.py", "README.md", "requirements.txt")})
            self.assertIn(next(line for line in (unpacked / "connect_service/requirements.txt").read_text().splitlines()
                               if line.startswith("stripe==")), (unpacked / "requirements.txt").read_text().splitlines())
            bundled = Path("app/downloads") / FILENAME
            self.assertEqual((unpacked / bundled).read_bytes(), (root / bundled).read_bytes())
            with ZipFile(unpacked / bundled) as connector:
                self.assertTrue(CONNECTOR_FILES.issubset(connector.namelist()))
            result = subprocess.run([sys.executable, '-m', 'src.init_clean', str(Path(temp) / 'pos.sqlite')],
                                    cwd=unpacked, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

            # Start the extracted application with isolated settings. Do not let
            # the checkout satisfy missing modules through PYTHONPATH.
            env = {k: v for k, v in os.environ.items() if not k.startswith("POS_") and k != "PYTHONPATH"}
            env["POS_DB"] = str(Path(temp) / "pos.sqlite")
            smoke = """
from pathlib import Path
from fastapi.testclient import TestClient
from app import main
assert Path(main.__file__).resolve().is_relative_to(Path.cwd())
with TestClient(main.app, base_url="https://testserver") as client:
    assert any(getattr(route, 'path', None) == '/api/web-orders' for route in main.app.routes)
    for size in (64, 192, 512):
        response = client.get(f'/static/flower-shop-pos-{size}.png')
        assert response.status_code == 200 and response.headers['content-type'] == 'image/png'
    for script in ('web-orders.js', 'standing.js', 'route-map.js'):
        response = client.get('/static/' + script, follow_redirects=False)
        assert response.status_code == 200 and response.content, (script, response.status_code)
    assert '/static/fonts/great-vibes.woff2' in client.get('/static/card-fonts.css').text
    assert client.get('/static/fonts/great-vibes.woff2').content.startswith(b'wOF2')
    assert 'SIL OPEN FONT LICENSE' in client.get('/static/fonts/great-vibes-OFL.txt').text
"""
            result = subprocess.run([sys.executable, "-c", smoke], cwd=unpacked, env=env,
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_local_import_stops_packaging_and_install_before_writes(self):
        import install
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in REQUIRED:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture")
            (root / MANIFEST).write_text("\n".join(sorted(REQUIRED)))
            (root / "app/main.py").write_text("from . import omitted as feature")
            (root / "app/omitted.py").write_text("# Present in the checkout only")
            with self.assertRaisesRegex(ValueError, "app/main.py imports app/omitted.py"):
                build(root, root / "release.zip")
            with patch.object(install, "ROOT", root), self.assertRaisesRegex(ValueError, "app/omitted.py"):
                install.install(root / "target", "clean")
            self.assertFalse((root / "target").exists())
            self.assertFalse((root / "release.zip").exists())

    def test_actual_release_ships_and_serves_shared_script_before_every_consumer(self):
        # Use the real deployment manifest and real pages. Synthetic manifests
        # alone missed a helper that worked in source tests but was absent live.
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            release = Path(temp) / 'release.zip'
            build(root, release)
            with ZipFile(release) as archive:
                included = set(archive.namelist())
                shared = 'app/static/pos-common.js'
                self.assertIn(shared, included)
                self.assertEqual(archive.read(shared), (root / shared).read_bytes())
                for page, consumers in {
                    'app/static/index.html': ('app/static/app.js', 'app/static/delivery-history.js'),
                    'app/static/retail-register.html': ('app/static/retail-register.js',),
                }.items():
                    parser = ScriptOrder()
                    parser.feed(archive.read(page).decode('utf-8'))
                    for script in parser.paths:
                        self.assertIn(script, included, f'{page} references a missing release file')
                    for consumer in consumers:
                        self.assertLess(parser.paths.index(shared), parser.paths.index(consumer))
                archive.extract(shared, temp)
            static = Path(temp) / 'app/static'
            app = Starlette(routes=[Mount('/static', StaticFiles(directory=static))])
            with TestClient(app) as client:
                response = client.get('/static/pos-common.js')
                self.assertEqual(response.status_code, 200)
                self.assertIn(response.headers['content-type'].split(';')[0],
                              ('text/javascript', 'application/javascript'))
                self.assertIn('const POSCommon', response.text)
                self.assertIn('proofLinks', response.text)

    def test_reviewed_migration_specs_and_templates_ship_without_raw_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'source'
            extras = {'migration-tools/floranext/migrate.py',
                      'migration-tools/floranext/specifications/inventory.csv',
                      'migration-tools/floranext/templates/mapping.json'}
            for name in REQUIRED | extras | {'migration-tools/floranext/raw/customers.csv'}:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('# fictional fixture')
            (root / MANIFEST).write_text('\n'.join(sorted(REQUIRED | extras)))
            target = Path(temp) / 'migration-release.zip'
            build(root, target)
            with ZipFile(target) as archive:
                self.assertEqual(set(archive.namelist()), REQUIRED | extras)
            (root / MANIFEST).write_text('\n'.join(sorted(REQUIRED | extras | {'migration-tools/floranext/raw/customers.csv'})))
            with self.assertRaisesRegex(ValueError, 'outside the source package'):
                build(root, Path(temp) / 'bad.zip')

    def test_package_requires_scripts_referenced_by_html(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            page = "app/static/index.html"
            script = "app/static/workspace.js"
            for name in (*REQUIRED, page, script):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture")
            (root / page).write_text('<script src="/static/workspace.js?v=2" defer></script>')
            manifest = root / MANIFEST
            manifest.write_text("\n".join(sorted(REQUIRED | {page})))
            archive_path = Path(temp) / "release.zip"

            with self.assertRaisesRegex(ValueError, "app/static/index.html.*app/static/workspace.js"):
                build(root, archive_path)
            self.assertFalse(archive_path.exists())

            manifest.write_text("\n".join(sorted(REQUIRED | {page, script})))
            build(root, archive_path)
            with ZipFile(archive_path) as archive:
                self.assertIn(script, archive.namelist())

    def test_only_explicit_files_ship_and_private_content_blocks_release(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            for name in (*REQUIRED, "app/static/site.js", "app/unreviewed.py", "pos.sqlite",
                         "app/history.csv", "app/secret.key", ".git/config"):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture")
            (root / MANIFEST).write_text("\n".join(sorted(REQUIRED | {"app/static/site.js"})))
            target = Path(temp) / "release.zip"
            build(root, target)
            with ZipFile(target) as archive:
                self.assertEqual(set(archive.namelist()), REQUIRED | {"app/static/site.js"})
                self.assertEqual(archive.getinfo("install.sh").external_attr >> 16, 0o100755)
            stamped = Path(temp) / "stamped-release.zip"
            revision = "a1" * 20
            build(root, stamped, revision=revision.upper())
            with ZipFile(stamped) as archive:
                self.assertEqual(archive.read(f"app/{build_revision.FILENAME}"), (revision + "\n").encode())
            with self.assertRaisesRegex(ValueError, "full Git commit SHA"):
                build(root, Path(temp) / "invalid-revision.zip", revision="abcdef0")
            connector = Path(temp) / "connector.zip"
            with ZipFile(connector, "w") as archive:
                archive.writestr("Install.cmd", "incomplete")
            with self.assertRaisesRegex(ValueError, "missing required connector files"):
                build(root, Path(temp) / "invalid-connector.zip", connector)
            self.assertFalse((Path(temp) / "invalid-connector.zip").exists())

            with ZipFile(connector, "w") as archive:
                for name in CONNECTOR_FILES:
                    archive.writestr(name, "connector fixture")
            installed = Path(temp) / "with-connector.zip"
            build(root, installed, connector)
            bundled = f"app/downloads/{FILENAME}"
            with ZipFile(installed) as archive:
                self.assertEqual(set(archive.namelist()), REQUIRED | {"app/static/site.js", bundled})
                self.assertEqual(archive.read(bundled), connector.read_bytes())

            (root / "app/static/site.js").write_bytes(b"SQLite format 3\0private record")
            with self.assertRaises(ValueError):
                build(root, Path(temp) / "bad.zip")
            self.assertFalse((Path(temp) / "bad.zip").exists())
