"""Operational Floranext -> FlowerShop POS import engine.

One entry point for the whole operational migration:

    import-plan   preview counts and batches, write nothing
    apply         write operational tables through the proven crosswalk
    verify        integrity, referential, count and exact balance parity gate
    status        show the durable progress ledger
    rollback      restore a pre-apply database backup

All writes go through ``sources`` -> ``writers`` -> ``progress``; every batch is
one SQLite transaction and leaves a durable receipt.  Re-running is idempotent.
Inputs are read-only; the repository stays free of customer data unless a caller
deliberately commits a synthetic fixture (the fixtures here are fictional).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import date
from pathlib import Path

from . import balances, mapping, sources, writers
from .core import (OpError, backup_database, foreign_keys_ok, integrity_ok, now,
                   open_rw, private_output, require, sha256_text, table_exists,
                   transaction, write_json)
from .progress import Progress

TERMINAL = ("inserted", "updated", "unchanged", "verified")
DEFAULT_BATCH = 200
AREAS = ("customers", "catalog", "orders", "payments", "reports",
         "delivery_zip", "feedback", "galleries", "proposals", "billing", "balances")

AUX_DDL = """
CREATE TABLE IF NOT EXISTS imported_customer_ids (
  source_id INTEGER PRIMARY KEY, customer_id INTEGER UNIQUE NOT NULL REFERENCES customers(customer_id));
CREATE TABLE IF NOT EXISTS imported_order_ids (
  entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id), source_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS customer_order_links (
  entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
  customer_id INTEGER NOT NULL REFERENCES customers(customer_id));
CREATE TABLE IF NOT EXISTS receivable_reviews (
  entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
  balance_cents INTEGER NOT NULL CHECK (balance_cents >= 0),
  evidence TEXT NOT NULL, note TEXT NOT NULL, verified_at TEXT NOT NULL, revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS imported_late_fee_snapshot (
  id INTEGER PRIMARY KEY CHECK (id=1), as_of TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS imported_late_fees (
  customer_id INTEGER NOT NULL REFERENCES customers(customer_id), charge_date TEXT NOT NULL,
  remaining_cents INTEGER NOT NULL CHECK(remaining_cents>0), PRIMARY KEY(customer_id,charge_date));
CREATE TABLE IF NOT EXISTS imported_payment_snapshot (
  id INTEGER PRIMARY KEY CHECK (id=1), from_day TEXT NOT NULL, through_day TEXT NOT NULL,
  source_sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS imported_payment_activity (
  id INTEGER PRIMARY KEY, source_key TEXT NOT NULL, payment_date TEXT NOT NULL, kind TEXT NOT NULL,
  amount_cents INTEGER NOT NULL, order_reference TEXT NOT NULL,
  entity_id INTEGER REFERENCES orders(entity_id), method TEXT NOT NULL, raw TEXT NOT NULL,
  requires_review INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS store_credit_entries (
  id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
  source_key TEXT NOT NULL UNIQUE, entity_id INTEGER, reference TEXT,
  cents INTEGER NOT NULL CHECK(cents<>0), method TEXT NOT NULL, check_number TEXT,
  location_id INTEGER NOT NULL REFERENCES locations(id),
  staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
  register_id INTEGER REFERENCES registers(id), posted_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS invoice_tax_reviews (
  entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id), order_reference TEXT NOT NULL,
  business_date TEXT NOT NULL, invoice_total_cents INTEGER NOT NULL CHECK (invoice_total_cents >= 0),
  tax_cents INTEGER NOT NULL CHECK (tax_cents BETWEEN 0 AND invoice_total_cents),
  source_sha256 TEXT NOT NULL, verified_at TEXT NOT NULL);
"""


def _ensure_aux(db):
    db.executescript(AUX_DDL)


def _bundle_count(bundle):
    return sum(1 for role in sources.ROLES if role in bundle)


def _window(args):
    return {"from_day": args.from_day, "through_day": args.through_day, "scope": args.scope}


def _run_id(bundle_dir, args):
    payload = {"bundle": str(Path(bundle_dir).resolve()), "scope": args.scope,
               "from": args.from_day, "through": args.through_day,
               "tenant": args.tenant or "", "revision": args.revision or ""}
    return sha256_text(json.dumps(payload, sort_keys=True))[:24]


def _package(bundle_dir, args):
    package = Path(args.package) if args.package else Path(bundle_dir) / ".run"
    package.mkdir(mode=0o700, parents=True, exist_ok=True)
    return package


def _materialize(bundle, cfg):
    """Read a bundle once into memory so plan/apply/verify agree on the data."""
    sale_index = list(sources.sale_records(bundle))
    orders = list(sources.order_records(bundle, cfg, sale_index))
    orders_by_base = {}
    for order in orders:
        orders_by_base.setdefault(order["base"], []).append(order)
    data = {
        "customers": list(sources.customer_records(bundle, cfg)),
        "catalog": list(sources.catalog_records(bundle, cfg)),
        "orders": orders,
        "payments": list(sources.payment_records(bundle, orders_by_base, cfg)),
        "reports": list(sources.report_records(bundle)),
        "delivery_zip": list(sources.delivery_zip_records(bundle)),
        "feedback": list(sources.feedback_records(bundle)),
        "galleries": list(sources.gallery_records(bundle)),
        "proposals": list(sources.proposal_records(bundle)),
        "billing": list(sources.billing_records(bundle)),
        "accounts": list(sources.account_records(bundle)),
        "invoice_balances": list(sources.invoice_balance_records(bundle)),
    }
    return data


def _source_id(area, record):
    if area == "customers":
        return record["customer_id"]
    if area == "catalog":
        return record["sku"]
    if area == "orders":
        return record["entity_id"]
    if area == "payments":
        return record["source_key"]
    return None


def _hash(record):
    return sha256_text(json.dumps(record, sort_keys=True, ensure_ascii=False, default=str))


def _plan_counts(data):
    return {area: len(data[area]) for area in
            ("customers", "catalog", "orders", "payments", "reports", "accounts")}


def _write_series(db, area, records, cfg, progress, *, batch_size, resume):
    writer = {
        "customers": writers.write_customers,
        "catalog": writers.write_catalog,
        "delivery_zip": writers.write_delivery_zip,
        "feedback": writers.write_feedback,
        "galleries": writers.write_galleries,
        "proposals": writers.write_proposals,
        "billing": writers.write_billing,
        "reports": writers.write_reports,
    }[area]
    totals = {"inserted": 0, "updated": 0, "unchanged": 0, "batches": 0}
    batch = []
    for index, record in enumerate(records, 1):
        sid = _source_id(area, record)
        digest = _hash(record)
        if resume and sid is not None:
            prior = progress.get(area, sid)
            if prior and prior["state"] in TERMINAL and prior["input_hash"] == digest:
                totals["unchanged"] += 1
                continue
        if sid is not None:
            progress.put(area, sid, input_hash=digest, state="pending")
        batch.append(record)
        if len(batch) >= batch_size:
            totals = _commit_batch(db, area, batch, writer, cfg, progress, totals, batch_size, records)
            batch = []
    if batch:
        totals = _commit_batch(db, area, batch, writer, cfg, progress, totals, batch_size, records)
    return totals


def _commit_batch(db, area, batch, writer, cfg, progress, totals, batch_size, all_records):
    with transaction(db):
        counts = writer(db, batch, cfg, progress)
    totals["inserted"] += counts.get("inserted", 0)
    totals["updated"] += counts.get("updated", 0)
    totals["unchanged"] += counts.get("unchanged", 0)
    totals["batches"] += 1
    first = _source_id(area, batch[0])
    last = _source_id(area, batch[-1])
    inserted = counts.get("inserted", 0)
    updated = counts.get("updated", 0)
    progress.receipt(totals["batches"], area=area, revision=cfg.get("schema", 1),
                     first_source_id=first, last_source_id=last, expected=len(batch),
                     inserted=inserted, updated=updated, unchanged=counts.get("unchanged", 0),
                     held=0, state="ok")
    return totals


def _apply_orders(db, data, cfg, progress, *, batch_size, resume):
    totals = {"inserted": 0, "updated": 0, "unchanged": 0, "batches": 0, "items": 0}
    batch = []
    for record in data["orders"]:
        eid = record["entity_id"]
        digest = _hash(record)
        if resume and progress.get("orders", eid) and progress.get("orders", eid)["state"] in TERMINAL \
                and progress.get("orders", eid)["input_hash"] == digest:
            totals["unchanged"] += 1
            continue
        progress.put("orders", eid, input_hash=digest, state="pending",
                     parent_source_id=record.get("customer_id"), target_id=str(eid))
        batch.append(record)
        if len(batch) >= batch_size:
            totals = _orders_batch(db, batch, cfg, progress, totals)
            batch = []
    if batch:
        totals = _orders_batch(db, batch, cfg, progress, totals)
    return totals


def _orders_batch(db, batch, cfg, progress, totals):
    with transaction(db):
        counts = writers.write_orders(db, batch, cfg, progress)
    totals["inserted"] += counts.get("inserted", 0)
    totals["updated"] += counts.get("updated", 0)
    totals["unchanged"] += counts.get("unchanged", 0)
    totals["items"] += counts.get("items", 0)
    totals["batches"] += 1
    progress.receipt(totals["batches"], area="orders", revision=cfg.get("schema", 1),
                     first_source_id=batch[0]["entity_id"], last_source_id=batch[-1]["entity_id"],
                     expected=len(batch), inserted=counts.get("inserted", 0),
                     updated=counts.get("updated", 0), unchanged=counts.get("unchanged", 0),
                     held=0, state="ok")
    return totals


def _apply_payments(db, data, cfg, progress, *, batch_size, resume):
    groups = {}
    for record in data["payments"]:
        groups.setdefault(record["entity_id"], []).append(record)
    totals = {"inserted": 0, "updated": 0, "unchanged": 0, "batches": 0}
    batch = []
    order_count = 0
    for eid, events in groups.items():
        batch.extend(events)
        order_count += 1
        if order_count >= batch_size:
            totals = _payments_batch(db, batch, cfg, progress, totals)
            batch, order_count = [], 0
    if batch:
        totals = _payments_batch(db, batch, cfg, progress, totals)
    return totals


def _payments_batch(db, batch, cfg, progress, totals):
    with transaction(db):
        counts = writers.write_payments(db, batch, cfg, progress)
    totals["inserted"] += counts.get("inserted", 0)
    totals["batches"] += 1
    progress.receipt(totals["batches"], area="payments", revision=cfg.get("schema", 1),
                     first_source_id=batch[0]["entity_id"], last_source_id=batch[-1]["entity_id"],
                     expected=len(batch), inserted=counts.get("inserted", 0),
                     updated=0, unchanged=0, held=0, state="ok")
    return totals


def cmd_plan(args):
    bundle = sources.discover(args.bundle)
    require(bundle, "No recognised source files in the bundle.")
    cfg = mapping.load(args.mapping, args.currency)
    data = _materialize(bundle, cfg)
    counts = _plan_counts(data)
    report = {"command": "import-plan", "bundle": str(Path(args.bundle).resolve()),
              "roles": sorted(bundle), "counts": counts,
              "orders_with_items": sum(1 for o in data["orders"] if o["items"]),
              "orders_with_report": sum(1 for o in data["orders"] if o["report"]),
              "batch_size": args.batch_size,
              "order_batches": _batches(counts["orders"], args.batch_size),
              "payment_batches": _batches(len({p["entity_id"] for p in data["payments"]}), args.batch_size),
              "accounts": counts["accounts"], "window": _window(args)}
    if args.json:
        write_json(args.json, report)
    _print(report)
    return 0


def _batches(n, size):
    return (n + size - 1) // size if size else n


def cmd_apply(args):
    bundle = sources.discover(args.bundle)
    require(bundle, "No recognised source files in the bundle.")
    cfg = mapping.load(args.mapping, args.currency)
    data = _materialize(bundle, cfg)
    package = _package(args.bundle, args)
    run_id = _run_id(args.bundle, args)
    progress = Progress(package, run_id)
    db_path = Path(args.db)
    result = {"command": "apply", "db": str(db_path), "run_id": run_id, "dry_run": not args.apply}
    if not args.apply:
        result["counts"] = _plan_counts(data)
        progress.close()
        _print(result)
        return 0
    require(db_path.is_file(), "Apply needs an existing POS database file.")
    backup = None
    if args.backup:
        backup = backup_database(db_path, args.backup)
        result["backup"] = backup
    db = open_rw(db_path)
    try:
        progress.begin_run(tenant=args.tenant, instance=args.instance, revision=args.revision,
                           scope=args.scope, cutoff=args.cutoff,
                           from_day=args.from_day, through_day=args.through_day,
                           expected_unique=len(data["orders"]))
        _ensure_aux(db)
        with transaction(db):
            balances.ensure_anchors(db)
        result["customers"] = _write_series(db, "customers", data["customers"], cfg, progress,
                                            batch_size=args.batch_size, resume=args.resume)
        result["catalog"] = _write_series(db, "catalog", data["catalog"], cfg, progress,
                                          batch_size=args.batch_size, resume=args.resume)
        result["orders"] = _apply_orders(db, data, cfg, progress, batch_size=args.batch_size,
                                         resume=args.resume)
        result["payments"] = _apply_payments(db, data, cfg, progress, batch_size=args.batch_size,
                                             resume=args.resume)
        for area in ("reports", "delivery_zip", "feedback", "galleries", "proposals", "billing"):
            result[area] = _write_series(db, area, data[area], cfg, progress,
                                         batch_size=args.batch_size, resume=args.resume)
        if args.scope in ("both", "balances") and data["accounts"]:
            result["balances"] = balances.apply_snapshot(
                db, data["accounts"], cfg, args.cutoff[:10],
                entity_base=args.balance_entity_base)
            with transaction(db):
                result["credits"] = balances.store_credit(db, data["accounts"], args.cutoff[:10])
        result["integrity"] = "ok" if integrity_ok(db) else "failed"
        result["foreign_keys"] = "ok" if foreign_keys_ok(db) else "failed"
        result["db"] = {"orders": _count(db, "orders"), "customers": _count(db, "customers"),
                        "items": _count(db, "order_items"), "payments": _count(db, "payments"),
                        "catalog": _count(db, "catalog")}
        progress.finish_run("complete")
    finally:
        progress.close()
        db.close()
    _print(result)
    return 0 if result["integrity"] == "ok" else 1


def _count(db, table):
    if not table_exists(db, table):
        return 0
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def cmd_verify(args):
    bundle = sources.discover(args.bundle)
    require(bundle, "No recognised source files in the bundle.")
    cfg = mapping.load(args.mapping, args.currency)
    data = _materialize(bundle, cfg)
    db = open_rw(args.db)
    try:
        result = {"command": "verify", "integrity": "ok" if integrity_ok(db) else "failed",
                  "foreign_keys": "ok" if foreign_keys_ok(db) else "failed"}
        expected = _plan_counts(data)
        observed = {"customers": _count(db, "customers"), "catalog": _count(db, "catalog"),
                    "orders": _count(db, "orders"), "payments": _count(db, "payments"),
                    "reports": _count(db, "report_sales"), "accounts": None}
        result["counts"] = {"source": expected, "observed": observed}
        result["counts_ok"] = (observed["customers"] >= expected["customers"]
                               and observed["orders"] >= expected["orders"]
                               and observed["catalog"] >= expected["catalog"])
        if data["accounts"]:
            result["balances"] = balances.verify_balances(db, data["accounts"])
            result["balances_ok"] = not result["balances"]["exceptions"]
        else:
            result["balances_ok"] = None
    finally:
        db.close()
    _print(result)
    passed = result["integrity"] == "ok" and result["foreign_keys"] == "ok" \
        and result["counts_ok"] and result["balances_ok"] in (True, None)
    return 0 if passed else 1


def cmd_acquire_impl(args):
    from . import acquire
    return acquire.run(args)


def cmd_status(args):
    package = _package(args.bundle, args)
    run_id = _run_id(args.bundle, args)
    progress = Progress(package, run_id)
    try:
        result = {"command": "status", "run_id": run_id, "run": progress.run_row(),
                  "counts": progress.counts()}
    finally:
        progress.close()
    _print(result)
    return 0


def cmd_rollback(args):
    db_path = Path(args.db)
    require(db_path.is_file(), "Rollback needs the live database file.")
    require(args.backup and Path(args.backup).is_file(), "Rollback needs --backup FILE.")
    safety = db_path.with_suffix(db_path.suffix + ".pre-rollback")
    with sqlite3.connect(db_path) as source, sqlite3.connect(safety) as target:
        source.backup(target)
    with sqlite3.connect(args.backup) as source, sqlite3.connect(db_path) as target:
        source.backup(target)
    with sqlite3.connect(db_path) as check:
        state = check.execute("PRAGMA integrity_check").fetchone()[0]
    result = {"command": "rollback", "restored": str(args.backup), "db": str(db_path),
              "safety_copy": str(safety), "integrity": state}
    _print(result)
    return 0 if state == "ok" else 1


def _print(value):
    print(json.dumps(value, indent=1, ensure_ascii=False, default=str))


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--bundle", required=True, help="Captured source bundle directory")
    common.add_argument("--mapping", type=Path, default=None, help="Optional mapping override JSON")
    common.add_argument("--currency", default=None, help="ISO currency override")
    common.add_argument("--scope", choices=("both", "catalog", "orders", "balances"), default="both")
    common.add_argument("--tenant", default="")
    common.add_argument("--instance", default="")
    common.add_argument("--revision", default="")
    common.add_argument("--cutoff", default=date.today().isoformat())
    common.add_argument("--from-day", default=None)
    common.add_argument("--through-day", default=None)
    common.add_argument("--package", type=Path, default=None, help="Run ledger directory (outside the repo)")
    common.add_argument("--batch-size", type=int, default=DEFAULT_BATCH)
    common.add_argument("--json", type=Path, default=None)

    parser = argparse.ArgumentParser(prog="operational", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    acq = sub.add_parser("acquire", help="Opt-in, read-only, WAF-paced Floranext capture")
    acq.add_argument("--bundle", required=True, type=Path, help="New bundle directory to create")
    acq.add_argument("--base-url", required=True)
    acq.add_argument("--session", required=True, type=Path)
    acq.add_argument("--from-day", required=True)
    acq.add_argument("--through-day", required=True)
    acq.add_argument("--mode", default="exports", help="exports | all | sales,customers,orders,products")
    acq.add_argument("--seed", type=int, default=7)
    acq.add_argument("--fast-gap", type=float, default=1.2)
    acq.add_argument("--slow-gap", type=float, default=12.0)
    acq.add_argument("--max-pages", type=int, default=None)
    acq.set_defaults(func=cmd_acquire_impl)
    for name, func in (("import-plan", cmd_plan), ("apply", cmd_apply), ("verify", cmd_verify),
                       ("status", cmd_status), ("rollback", cmd_rollback)):
        cmd = sub.add_parser(name, parents=[common])
        cmd.add_argument("--db", type=Path, default=None)
        if name == "apply":
            cmd.add_argument("--apply", action="store_true", help="Write; omit for a preview")
            cmd.add_argument("--backup", type=Path, default=None)
            cmd.add_argument("--resume", action="store_true", help="Skip unchanged ledger records")
            cmd.add_argument("--balance-entity-base", type=int, default=9000000)
        if name == "rollback":
            cmd.add_argument("--backup", type=Path, required=True)
        cmd.set_defaults(func=func)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command in ("apply", "verify") and args.db is None:
        parser.error("--db is required for " + args.command)
    if args.batch_size <= 0:
        parser.error("--batch-size must be positive")
    try:
        return args.func(args)
    except OpError as exc:
        print(f"operational importer stopped: {exc}", file=sys.stderr)
        return 2
    except sqlite3.Error as exc:
        print(f"operational importer database error: {exc}", file=sys.stderr)
        return 3
