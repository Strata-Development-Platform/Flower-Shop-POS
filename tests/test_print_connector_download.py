import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_locations


class ConnectorDownloadTest(unittest.TestCase):
    def test_admin_download_default_override_and_denied_staff(self):
        fixture = test_locations.LocationTest("runTest")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            download = root / "downloads" / "Flower-Shop-POS-Print-Connector.zip"
            download.parent.mkdir()
            download.write_bytes(b"default installer")
            override = root / "override.zip"
            override.write_bytes(b"override installer")
            endpoint = "/api/terminal-print/installer"
            cashier, _, _ = fixture.add_staff("download-cashier", [(1, "sales")])
            with patch.object(fixture.main, "APP", root), patch.dict(os.environ, {"POS_PRINT_CONNECTOR_INSTALLER": ""}):
                self.assertEqual(fixture.owner.get(endpoint).content, b"default installer")
                self.assertEqual(cashier.get(endpoint).status_code, 403)
            with patch.dict(os.environ, {"POS_PRINT_CONNECTOR_INSTALLER": str(override)}):
                self.assertEqual(fixture.owner.get(endpoint).content, b"override installer")
