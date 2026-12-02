from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.storefront_design_manager import assignment, inventory
from src.manage_storefront_theme import install


class DesignManagerTest(unittest.TestCase):
    def test_inventory_and_assignment(self):
        reference = Path(__file__).resolve().parents[1] / "themes" / "reference-botanical"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(inventory(root), [])
            self.assertEqual(assignment(root, "garden"), "POS_STOREFRONT_DESIGN=garden")
            install(reference, root)
            self.assertEqual(inventory(root), [("reference-botanical", "Reference Botanical", "1.0.0", "Valid manifest")])
            self.assertEqual(assignment(root, "reference-botanical"), "POS_STOREFRONT_DESIGN=reference-botanical")
            with self.assertRaises(ValueError):
                assignment(root, "../private")
            with self.assertRaises(ValueError):
                assignment(root, "not-installed")
