import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from app.stage_print_connector import FILENAME, REQUIRED, stage


class StageConnectorTest(unittest.TestCase):
    def test_stages_valid_archive_and_preserves_previous_on_invalid(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "connector.zip"
            with ZipFile(source, "w") as archive:
                for path in REQUIRED:
                    archive.writestr(path, "fixture")
            target = stage(source, root / "app")
            self.assertEqual(target.name, FILENAME)
            before = target.read_bytes()
            with ZipFile(source, "w") as archive:
                archive.writestr("Install.cmd", "incomplete")
            with self.assertRaises(ValueError):
                stage(source, root / "app")
            self.assertEqual(target.read_bytes(), before)
