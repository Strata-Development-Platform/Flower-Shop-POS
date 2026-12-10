"""Reusable operational Floranext -> FlowerShop POS importer (stdlib only).

Reuses the migrate.py run package (manifest + captures) as source evidence and
writes only operational POS tables in an isolated destination database. The
preservation/reconciliation CLI in migrate.py is unchanged; import commands are
dispatched here.
"""
from .engine import main  # noqa: F401
