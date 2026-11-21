from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from app import build_revision
from app.stage_print_connector import FILENAME, REQUIRED as CONNECTOR_FILES
from src.package_clean import MANIFEST, REQUIRED, build


class CleanPackageTest(unittest.TestCase):
    def test_reviewed_migration_specs_and_templates_ship_without_raw_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'source'
            extras = {'migration-tools/floranext/migrate.py',
                      'migration-tools/floranext/specifications/inventory.csv',
                      'migration-tools/floranext/templates/mapping.json'}
            for name in REQUIRED | extras | {'migration-tools/floranext/raw/customers.csv'}:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fictional fixture')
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
