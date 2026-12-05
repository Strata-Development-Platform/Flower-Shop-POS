from pathlib import Path
import tempfile
import unittest
from src.package_clean import MANIFEST, REQUIRED, build
from zipfile import ZipFile

class ThemeMetadataPackagingTests(unittest.TestCase):
    def test_theme_metadata_is_included_and_unrelated_json_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "source"
            theme = "themes/sunlit-florist/theme.json"
            unexpected = "themes/sunlit-florist/private.json"
            for name in REQUIRED | {theme, unexpected}:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture")
            (root / MANIFEST).write_text("\n".join(sorted(REQUIRED | {theme})))
            archive = Path(tmp) / "release.zip"
            build(root, archive)
            with ZipFile(archive) as result:
                self.assertIn(theme, result.namelist())
            (root / MANIFEST).write_text("\n".join(sorted(REQUIRED | {theme, unexpected})))
            with self.assertRaisesRegex(ValueError, "outside the source package"):
                build(root, Path(tmp) / "invalid.zip")
