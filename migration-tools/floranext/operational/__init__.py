"""Reusable operational Floranext -> FlowerShop POS importer.

Reads prepared source bundles and
writes only operational POS tables in an isolated destination database. The
preservation/reconciliation CLI in migrate.py is unchanged; import commands are
dispatched here.
"""

from .engine import main as main
