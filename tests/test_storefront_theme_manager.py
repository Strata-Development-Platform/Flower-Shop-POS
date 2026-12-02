"""Host theme install and rollback regression checks."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import shutil
import unittest

from src.manage_storefront_theme import install, rollback


class ThemeManagerTest(unittest.TestCase):
    def test_install_update_rollback_and_reject_invalid_package(self):
        reference = Path(__file__).resolve().parents[1] / "themes" / "reference-botanical"
        with TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / reference.name
            shutil.copytree(reference, source)
            root = base / "installed"
            install(source, root)
            manifest = source / "theme.json"
            data = json.loads(manifest.read_text())
            data["version"] = "2.0.0"
            manifest.write_text(json.dumps(data))
            install(source, root)
            live = root / source.name / "theme.json"
            self.assertEqual(json.loads(live.read_text())["version"], "2.0.0")
            rollback(root, source.name)
            self.assertEqual(json.loads(live.read_text())["version"], "1.0.0")
            rollback(root, source.name)
            self.assertEqual(json.loads(live.read_text())["version"], "2.0.0")
            data["engine_version"] = "unsupported"
            manifest.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                install(source, root)
            self.assertEqual(json.loads(live.read_text())["version"], "2.0.0")
            with self.assertRaises(ValueError):
                rollback(root, "../private")
