"""Evidence-bound administrative decisions for imported local shop records."""

import csv
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path


REGISTER = Path(__file__).with_name("historical-review-resolutions.csv")


@lru_cache(maxsize=4)
def decisions(path):
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            return {(row["queue"], row["order_number"], row["reason"], row["evidence"]): row
                    for row in csv.DictReader(stream)}
    except FileNotFoundError:
        return {}


def lookup(queue, order_number, reason, evidence):
    return decisions(REGISTER).get((queue, order_number or "", reason, evidence))


def fingerprint(*values):
    return sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def receivable_evidence(invoice):
    return fingerprint(invoice["evidence"], invoice["revision"])


def payment_evidence(event):
    return fingerprint(event["source_key"], event["entity_id"], event["requires_review"], event["copies"])
