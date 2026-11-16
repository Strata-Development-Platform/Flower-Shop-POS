from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from src.package_clean import MANIFEST, REQUIRED, build


class CleanPackageTest(unittest.TestCase):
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
            (root / "app/static/site.js").write_bytes(b"SQLite format 3\0private record")
            with self.assertRaises(ValueError):
                build(root, Path(temp) / "bad.zip")
            self.assertFalse((Path(temp) / "bad.zip").exists())
