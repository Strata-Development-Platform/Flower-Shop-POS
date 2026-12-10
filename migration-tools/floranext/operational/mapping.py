"""Generic Floranext -> POS mapping options with no customer-specific hardcoding.

A per-run ``--mapping`` file is merged over ``mappings/floranext-pos-defaults.json``.
The importer never assumes a tenant, store id, tax rate, SKU pattern or house-account
suffix that is not declared here (or discoverable in the captured source data).
"""
from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path

from .core import OpError, read_json, require

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "mappings" / "floranext-pos-defaults.json"

REQUIRED = {
    "schema": int,
    "source_value": str,
    "house_account_suffixes": list,
    "channel_suffix_map": dict,
    "order_type_text_map": dict,
    "payment_method_map": dict,
    "status_map": dict,
    "store_name_map": dict,
    "sku_prefix": str,
    "currency": str,
}


def _load(path) -> dict:
    value = read_json(path)
    require(isinstance(value, dict), "Mapping file must be a JSON object.")
    for key, typ in REQUIRED.items():
        require(key in value and isinstance(value[key], typ), f"Mapping missing/typed-bad key: {key}")
    require(bool(re.fullmatch(r"archive|floranext|clone", value["source_value"])),
            "source_value must be archive|floranext|clone.")
    require(bool(re.fullmatch(r"[A-Z]{3}", value["currency"])), "currency must be an ISO code.")
    return value


def load(mapping_path=None, currency=None) -> dict:
    value = _load(DEFAULT_PATH)
    if mapping_path:
        override = _load(mapping_path) if Path(mapping_path).stat().st_size else {}
        value = deepcopy(merge(value, override))
    if currency:
        require(bool(re.fullmatch(r"[A-Z]{3}", currency)), "Invalid currency override.")
        value["currency"] = currency
    return value


def merge(base: dict, override: dict) -> dict:
    result = deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], val)
        else:
            result[key] = deepcopy(val)
    return result


def classify_suffix(suffix, cfg):
    """Return a normalized channel suffix (keeps unknown suffixes verbatim)."""
    if suffix is None:
        return None
    clean = str(suffix).strip().lstrip("-").strip()
    return cfg["channel_suffix_map"].get(clean, clean or None)


def classify_order_type(raw, cfg):
    if raw is None:
        return None
    text = str(raw).strip()
    return cfg["order_type_text_map"].get(text.casefold(), text)


def classify_payment(raw, cfg):
    if raw is None:
        return None
    return cfg["payment_method_map"].get(str(raw).strip().casefold(), str(raw).strip())


def classify_status(raw, cfg):
    if raw is None:
        return None
    return cfg["status_map"].get(str(raw).strip().casefold(), str(raw).strip())


def is_house_account(suffix, cfg):
    return suffix is not None and suffix in cfg["house_account_suffixes"]
