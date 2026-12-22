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
import sqlite3
import sys
import uuid
from collections import Counter
from contextlib import closing
from datetime import date
from pathlib import Path

from . import balances, content, mapping, sources, writers
from . import ownership as own
from .core import (
    OpError,
    backup_database,
    foreign_keys_ok,
    integrity_ok,
    open_rw,
    private_output,
    require,
    sha256_file,
    sha256_text,
    table_exists,
    transaction,
    write_json,
)
from .progress import Progress

TERMINAL = ("inserted", "updated", "unchanged", "verified")
DEFAULT_BATCH = 200
AREAS = (
    "customers",
    "catalog",
    "orders",
    "payments",
    "reports",
    "delivery_zip",
    "feedback",
    "galleries",
    "proposals",
    "billing",
    "balances",
)

AUX_DDL = """
CREATE TABLE IF NOT EXISTS imported_customer_ids (
  source_id INTEGER PRIMARY KEY, customer_id INTEGER UNIQUE NOT NULL REFERENCES customers(customer_id));
CREATE TABLE IF NOT EXISTS imported_order_ids (
  entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id), source_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS imported_order_numbers (
  entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
  source_order_number TEXT NOT NULL, source_entity_id INTEGER);
CREATE TABLE IF NOT EXISTS seq (name TEXT PRIMARY KEY, next INTEGER NOT NULL);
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
    from .core import card_display

    db.executescript(AUX_DDL)
    db.execute(card_display().IMPORTED_SCHEMA)


def _bundle_count(bundle):
    return sum(1 for role in sources.ROLES if role in bundle)


def _window(args):
    return {"from_day": args.from_day, "through_day": args.through_day, "scope": args.scope}


def _run_id(bundle_dir, args):
    payload = {
        "bundle": str(Path(bundle_dir).resolve()),
        "scope": args.scope,
        "from": args.from_day,
        "through": args.through_day,
        "tenant": args.tenant or "",
        "instance": args.instance or "",
        "revision": args.revision or "",
    }
    return sha256_text(json.dumps(payload, sort_keys=True))[:24]


def _package(bundle_dir, args):
    package = Path(args.package) if args.package else Path(bundle_dir) / ".run"
    private_output(package, Path(__file__).resolve().parents[3])
    package.mkdir(mode=0o700, parents=True, exist_ok=True)
    return package


def _materialize(bundle, cfg, args):
    lo, hi = args.from_day, args.through_day
    for day in (lo, hi, args.cutoff):
        require(day is None or date.fromisoformat(day).isoformat() == day, "Use YYYY-MM-DD dates.")
    require(not (lo and hi and lo > hi), "Reversed date range.")
    data = {area: [] for area in (*WRITERS, "accounts", "invoice_balances")}
    if args.scope in ("both", "catalog"):
        data["catalog"] = list(sources.catalog_records(bundle, cfg))
    if args.scope in ("both", "orders"):
        data["customers"] = list(sources.customer_records(bundle, cfg))
        orders = list(sources.order_records(bundle, cfg, list(sources.sale_records(bundle))))
        by_base = {}
        for order in orders:
            by_base.setdefault(order["base"], []).append(order)
            day = sources.canonical_day(order["created_at"])
            require(day or not (lo or hi), "Cannot filter an undated order.")
            if (not lo or day >= lo) and (not hi or day <= hi):
                data["orders"].append(order)
        selected = {o["entity_id"] for o in data["orders"]}
        data["payments"] = list(sources.payment_records(bundle, by_base, cfg, selected))
        refs = {p["reference"] for p in data["payments"]}
        occurrences = Counter()
        for payload in sources.report_records(bundle):
            row = json.loads(payload)
            ref = sources.text(row.get("Order #") or row.get("Order Number"))
            if not (lo or hi) or ref in refs:
                occurrences[payload] += 1
                n = occurrences[payload]
                data["reports"].append(payload if n == 1 else {"payload": payload, "occurrence": n})
    if args.scope == "both":
        for area in ("delivery_zip", "feedback", "proposals", "billing"):
            data[area] = list(getattr(sources, area.removesuffix("s") + "_records")(bundle))
        data["galleries"] = list(sources.gallery_records(bundle))
    if args.scope in ("both", "balances"):
        data["accounts"] = list(sources.account_records(bundle))
        data["invoice_balances"] = list(sources.invoice_balance_records(bundle))
        require(
            data["accounts"] or ("accounts" in bundle and args.expected_accounts == 0),
            "Missing account controls. Use orders or catalog scope for partial imports.",
        )
        ids = {a["account_id"] for a in data["accounts"]}
        require(len(ids) == len(data["accounts"]), "Duplicate account controls.")
        if args.command in ("apply", "verify"):
            require(
                args.expected_accounts is not None,
                "Supply an independently established --expected-accounts count.",
            )
        if args.expected_accounts is not None:
            require(len(ids) == args.expected_accounts, "Incomplete account controls.")
        data["fees"] = list(sources.rows(bundle["late_fees"])) if bundle.get("late_fees") else []
        totals = dict.fromkeys(ids, 0)
        seen = set()
        for fee in data["fees"]:
            cid = sources.as_int(fee["customer_id"])
            day = fee["charge_date"]
            require(
                cid in ids
                and sources.canonical_day(day) == day
                and day <= args.cutoff[:10]
                and (cid, day) not in seen,
                "Invalid, duplicated or unmapped late fee.",
            )
            seen.add((cid, day))
            totals[cid] += balances.cents(sources.control(fee, "remaining"))
        for account in data["accounts"]:
            amount = totals[account["account_id"]]
            if account["fees"] is not None:
                require(balances.cents(account["fees"]) == amount, "Supply matching dated late fees.")
            account["fees"] = amount / 100
        if not data["invoice_balances"] and not args.allow_opening_balances:
            require(
                all(a["due"] == a["fees"] for a in data["accounts"]),
                "Supply invoice-remaining.csv or explicitly allow opening balances.",
            )
    if args.payment_coverage:
        start, end = args.payment_coverage
        require(
            args.scope in ("both", "orders")
            and bundle.get("sales")
            and not (lo or hi)
            and sources.canonical_day(start) == start
            and sources.canonical_day(end) == end
            and start <= end <= args.cutoff[:10],
            "Supply a complete, unfiltered payment report and valid coverage dates.",
        )
        data["activity"] = {"start": start, "end": end, "digest": own.digest(data["reports"])}
    content.prepare(args.bundle, data, args.scope in ("both", "catalog"))
    cfg["_root"] = Path(args.bundle).resolve()
    if data["orders"]:
        require(bundle.get("sales"), "Include the payment report for selected orders, even if empty.")
    for area in WRITERS:
        ids = [_source_id(area, r) for r in data[area]]
        require(
            all(str(i or "").strip() for i in ids) and len(set(map(str, ids))) == len(ids),
            f"Missing or duplicate {area} identity. Resolve before import.",
        )
    require(
        any(data.values()) or (args.scope == "balances" and args.expected_accounts == 0),
        "No records in requested scope.",
    )
    data["_coverage"] = coverage(data, bundle, cfg, args)
    return data


WRITERS = {
    "customers": "write_customers",
    "catalog": "write_catalog",
    "orders": "write_orders",
    "payments": "write_payments",
    "reports": None,
    "delivery_zip": "write_delivery_zip",
    "feedback": "write_feedback",
    "galleries": "write_galleries",
    "proposals": "write_proposals",
    "billing": "write_billing",
    "storefront": None,
}


def _source_id(area, record):
    if area == "storefront":
        return 1
    if area in ("reports", "feedback", "galleries"):
        return own.digest(record)
    return record.get(
        {
            "customers": "customer_id",
            "catalog": "sku",
            "orders": "entity_id",
            "payments": "source_key",
            "delivery_zip": "pk",
            "proposals": "entity_id",
            "billing": "number",
        }[area]
    )


def coverage(data, bundle, cfg, args):
    draft = data["storefront"][0]["draft"] if data["storefront"] else {}
    proposals = [p["raw"] for p in data["proposals"]]
    tenders = {}
    for payment in data["payments"]:
        key = (payment["business_date"] or "unknown", payment["method"], payment["kind"])
        totals = tenders.setdefault(key, {"count": 0, "amount_cents": 0})
        totals["count"] += 1
        totals["amount_cents"] += balances.cents(payment["amount"])
    return {
        "scope": _window(args),
        "cutoff": args.cutoff,
        "input_files": {role: path.name for role, path in bundle.items()},
        "orders_with_detail": sum(bool(o.get("has_detail")) for o in data["orders"]),
        "masked_order_cards": sum(bool(o.get("imported_card")) for o in data["orders"]),
        "order_cards_for_review": [o["entity_id"] for o in data["orders"] if o.get("card_review")],
        "order_notes": sum(len(o.get("notes", [])) for o in data["orders"]),
        "order_fields": {
            key: sum(bool(o.get(key)) for o in data["orders"])
            for key in (
                "billing_name",
                "shipping_name",
                "sender_lines",
                "recipient_lines",
                "card_message",
                "delivery_instructions",
                "delivery_date",
                "pickup_time",
                "fsn_number",
            )
        },
        "customer_fields": {
            key: sum(bool(c.get(key)) for c in data["customers"])
            for key in (
                "attention",
                "phone",
                "phone_home",
                "phone_cell",
                "email",
                "billing_raw",
                "shipping_raw",
            )
        },
        "line_items": sum(len(o["items"]) for o in data["orders"]),
        "orders_without_items": [o["entity_id"] for o in data["orders"] if not o["items"]],
        "linked_payment_totals": [
            {"day": day, "method": method, "kind": kind, **totals}
            for (day, method, kind), totals in sorted(tenders.items())
        ],
        "payment_types": dict(Counter(p["kind"] for p in data["payments"])),
        "zero_sales_without_payment": cfg.get("_zero_sales", 0),
        "payment_exceptions": cfg.get("_payment_audit", []),
        "repeated_report_rows": sum(isinstance(r, dict) for r in data["reports"]),
        "dated_activity_requested": bool(data.get("activity")),
        "ordinal_skus": cfg.get("_ordinal", []),
        "disabled_products": sum(bool(r.get("disabled")) for r in data["catalog"]),
        "draft_supplied": bool(data["storefront"]),
        "website": {
            key: len(draft.get(key, []))
            for key in ("products", "collections", "pages", "locations", "areas", "redirects", "addon_groups")
        },
        "size_options": sum(len(r.get("sizes", [])) for r in draft.get("products", [])),
        "local_website_images": sum(len(r["files"]) for r in data["storefront"]),
        "proposal_items": sum(len(s.get("items", [])) for p in proposals for s in p.get("sections", [])),
        "proposal_images": sum(len(p.get("images", [])) for p in proposals),
        "proposal_payments": sum(len(p.get("payments", [])) for p in proposals),
        "supplied_accounts": len(data["accounts"]),
        "orders_by_status": dict(Counter(str(o.get("status") or "unknown") for o in data["orders"])),
        "future_fulfillment_ids": [
            o["entity_id"] for o in data["orders"] if (o.get("delivery_date") or "") > args.cutoff
        ],
        "missing_fulfillment_date_ids": [
            o["entity_id"] for o in data["orders"] if not o.get("delivery_date")
        ],
        "missing_price_skus": [p["sku"] for p in data["catalog"] if p.get("price") is None],
        "catalog_without_draft_entry": sorted(
            {p["sku"] for p in data["catalog"]} - {p["sku"] for p in draft.get("products", [])}
        ),
        "invoice_remainders": len(data["invoice_balances"]),
        "assumed_zero_accounts": [],
        "ambiguous_invoices": [],
        "opening_balance_accounts": [],
    }


def check_history(db, failures):
    root = Path(__file__).resolve().parents[3]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from app import order_numbers

    minimum = order_numbers.minimum_next_numbers(db)
    actual = dict(db.execute("SELECT name,next FROM seq WHERE name IN ('entity_id','increment_id')"))
    if any(actual.get(k, 0) < v for k, v in minimum.items()):
        failures["number_sequence"] = 1
    historical = {}
    for eid, number, original, source_id in db.execute("""
        SELECT o.entity_id,o.increment_id,n.source_order_number,n.source_entity_id
        FROM fn_import_receipts r JOIN orders o ON o.entity_id=r.target
        LEFT JOIN imported_order_numbers n ON n.entity_id=o.entity_id
        WHERE r.area='orders' ORDER BY o.entity_id"""):
        if not number or number != original or eid != source_id:
            failures["historical_number"] = failures.get("historical_number", 0) + 1
        historical.setdefault(number, []).append(eid)
    return {
        "orders": sum(map(len, historical.values())),
        "next_numbers": actual,
        "duplicate_groups": {k: v for k, v in historical.items() if len(v) > 1},
    }


def _plan_counts(data):
    return {
        area: (1 if area == "activity" else len(records))
        for area, records in data.items()
        if area != "_coverage"
    }


def _write_series(db, area, records, cfg, progress, *, batch_size):
    totals = {"inserted": 0, "updated": 0, "unchanged": 0, "batches": 0}
    offset = progress.next_batch() - 1
    for start in range(0, len(records), batch_size):
        batch = records[start : start + batch_size]
        done = []
        with transaction(db):
            for record in batch:
                sid = _source_id(area, record)
                target = record if area == "reports" else sid
                if area in ("payments", "feedback", "galleries"):
                    target = None
                prior = own.guard(db, area, sid, target)
                if prior and prior["input_hash"] == own.digest(record):
                    done.append((sid, prior["target"], "unchanged"))
                    continue
                if prior and area == "catalog" and sid in cfg.get("_ordinal", []):
                    current = db.execute("SELECT name FROM catalog WHERE sku=?", (sid,)).fetchone()
                    require(
                        current and current[0] == record["name"],
                        "Ordinal product changed identity. Map stable SKUs before refresh.",
                    )
                if prior and area in ("payments", "billing"):
                    raise OpError(f"Changed {area} identity needs explicit reconciliation.")
                if area == "orders":
                    cid = record.get("customer_id")
                    require(not cid or own.receipt(db, "customers", cid), "Unmapped order customer.")
                    require(record.get("increment_id"), "Missing historical order number.")
                    if prior:
                        archived = db.execute(
                            "SELECT source_order_number FROM imported_order_numbers WHERE entity_id=?", (sid,)
                        ).fetchone()
                        require(
                            archived and archived[0] == record["increment_id"],
                            "Historical order number changed. Resolve the mapping.",
                        )
                    collision = db.execute(
                        """SELECT 1 FROM orders o WHERE increment_id=? AND entity_id<>?
                        AND NOT EXISTS (SELECT 1 FROM fn_import_receipts r
                        WHERE r.area='orders' AND r.target=CAST(o.entity_id AS TEXT))""",
                        (record["increment_id"], sid),
                    ).fetchone()
                    require(not collision, "Order number collision.")
                if area == "reports":
                    target = json.dumps(writers.write_report(db, record))
                elif area == "storefront":
                    content.write_draft(db, record, cfg["_root"])
                else:
                    result = getattr(writers, WRITERS[area])(db, [record], cfg)
                if area == "proposals":
                    content.proposal_details(db, record, cfg["_root"])
                if target is None:
                    require(result["inserted"] == 1, "Unmapped existing auxiliary record.")
                    target = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                own.save(db, area, sid, record, target)
                done.append((sid, target, "updated" if prior else "inserted"))
            if area == "orders":
                _advance_order_numbers(db)
        counts = {"inserted": 0, "updated": 0, "unchanged": 0}
        for record, (sid, target, state) in zip(batch, done):
            counts[state] += 1
            progress.put(area, sid, input_hash=own.digest(record), target_id=str(target), state=state)
        totals["batches"] += 1
        for key, value in counts.items():
            totals[key] += value
        progress.receipt(
            offset + totals["batches"],
            area=area,
            revision=cfg.get("schema", 1),
            first_source_id=done[0][0],
            last_source_id=done[-1][0],
            expected=len(done),
            **counts,
            held=0,
            state="ok",
        )
    return totals


def payment_conflicts(db, data):
    # Each selected order must include its previous receipts, even in an incremental bundle.
    selected = {o["entity_id"] for o in data["orders"]}
    expected = {p["source_key"] for p in data["payments"]}
    conflicts = 0
    for key, eid in db.execute("""SELECT r.identity,p.entity_id FROM fn_import_receipts r
            LEFT JOIN payments p ON p.id=r.target WHERE r.area='payments'"""):
        if eid is None or (eid in selected and key not in expected):
            conflicts += 1
    for (eid,) in db.execute("""SELECT p.entity_id FROM payments p LEFT JOIN fn_import_receipts r
            ON r.area='payments' AND r.target=CAST(p.id AS TEXT) WHERE r.identity IS NULL"""):
        if eid in selected:
            conflicts += 1
    return conflicts


def control_hash(data, args):
    return [args.cutoff, data["accounts"], data["invoice_balances"], data["fees"]]


def _check(db, data, args):
    own.check_origin(db, args.tenant, args.instance)
    failures = {}
    audit = data["_coverage"]
    audit["history"] = check_history(db, failures)
    # Earlier batches may no longer be in the input directory. Verify their committed rows too.
    for area, target, expected in db.execute("SELECT area,target,target_hash FROM fn_import_receipts"):
        if own.digest(own.snapshot(db, area, target)) != expected:
            failures[area] = failures.get(area, 0) + 1
    if payment_conflicts(db, data):
        failures["payment_coverage"] = 1
    if data.get("activity") and not own.matches(db, "activity", 1, data["activity"]):
        failures["payment_activity"] = 1
    for area in WRITERS:
        missing = sum(not own.matches(db, area, _source_id(area, r), r) for r in data[area])
        if missing:
            failures[area] = max(failures.get(area, 0), missing)
    result = {
        "integrity": "ok" if integrity_ok(db) else "failed",
        "foreign_keys": "ok" if foreign_keys_ok(db) else "failed",
        "mismatches": failures,
        "counts_ok": not failures,
        "balances_ok": None,
        "counts": {
            "source": _plan_counts(data),
            "observed": {
                t: _count(db, t) for t in ("customers", "orders", "catalog", "payments", "report_sales")
            },
        },
    }
    if args.scope in ("both", "balances"):
        if not own.matches(db, "controls", 1, control_hash(data, args)):
            failures["financial_snapshot"] = 1
        if (data["fees"] or own.receipt(db, "fees", 1)) and not own.matches(
            db, "fees", 1, [args.cutoff[:10], data["fees"]]
        ):
            failures["fees"] = 1
        result["balances"] = balances.verify_balances(db, data["accounts"])
        desired, openings = balances.positions(
            db, data["accounts"], data["invoice_balances"], args.allow_opening_balances, audit=audit
        )
        audit["opening_balance_accounts"] = [cid for cid, value in openings.items() if value]
        for cid, value in openings.items():
            prior = own.receipt(db, "opening", cid)
            if prior:
                own.guard(db, "opening", cid, None)
                desired[int(prior["target"])] = value
            elif value:
                failures["opening"] = 1
        for eid, value in desired.items():
            own.guard(db, "reviews", eid, eid)
            row = db.execute(
                "SELECT balance_cents FROM receivable_reviews WHERE entity_id=?", (eid,)
            ).fetchone()
            if (row[0] if row else 0) != value:
                failures["invoice_remaining"] = 1
        result["balances_ok"] = not result["balances"]["exceptions"] and not failures
    audit["missing_optional_inputs"] = []
    if args.scope in ("both", "catalog") and not audit["draft_supplied"]:
        audit["missing_optional_inputs"].append("storefront-draft.json")
    if args.scope == "both" and not data["proposals"]:
        audit["missing_optional_inputs"].append("proposal records")
    if args.scope in ("both", "orders") and not audit["dated_activity_requested"]:
        audit["missing_optional_inputs"].append("independent dated payment activity")
    result["coverage"] = audit
    result["review_areas"] = [
        key
        for key in (
            "payment_exceptions",
            "repeated_report_rows",
            "assumed_zero_accounts",
            "ambiguous_invoices",
            "ordinal_skus",
            "opening_balance_accounts",
            "orders_without_items",
            "missing_optional_inputs",
            "missing_price_skus",
        )
        if audit[key]
    ]
    result["review_required"] = bool(result["review_areas"])
    result["verification_scope"] = "supplied records and existing import receipts"
    result["counts_ok"] = not failures
    result["passed"] = bool(
        not failures
        and result["balances_ok"] is not False
        and result["integrity"] == result["foreign_keys"] == "ok"
    )
    result["independent_account_count_checked"] = bool(
        args.scope in ("both", "balances") and args.expected_accounts is not None
    )
    return result


def cmd_plan(args):
    bundle = sources.discover(args.bundle)
    require(bundle, "No recognised source files in the bundle.")
    cfg = mapping.load(args.mapping, args.currency)
    data = _materialize(bundle, cfg, args)
    counts = _plan_counts(data)
    report = {
        "command": "import-plan",
        "coverage": data["_coverage"],
        "bundle": str(Path(args.bundle).resolve()),
        "roles": sorted(bundle),
        "counts": counts,
        "orders_with_items": sum(1 for o in data["orders"] if o["items"]),
        "orders_with_report": sum(1 for o in data["orders"] if o["report"]),
        "batch_size": args.batch_size,
        "order_batches": _batches(counts["orders"], args.batch_size),
        "payment_batches": _batches(len({p["entity_id"] for p in data["payments"]}), args.batch_size),
        "accounts": counts["accounts"],
        "window": _window(args),
    }
    if args.json:
        private_output(args.json, Path(__file__).resolve().parents[3])
        write_json(args.json, report)
    _print(report)
    return 0


def _batches(n, size):
    return (n + size - 1) // size if size else n


def _advance_order_numbers(db):
    """Keep local allocation above every imported historical order number.

    Old order numbers stay on ``orders.increment_id`` (and an immutable copy in
    ``imported_order_numbers``); advancing ``seq`` means a new local order never
    reuses a historical number.
    """
    root = Path(__file__).resolve().parents[3]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from app import order_numbers

    return order_numbers.advance_sequences(db)


def cmd_apply(args):
    bundle = sources.discover(args.bundle)
    require(bundle, "No recognised source files in the bundle.")
    cfg = mapping.load(args.mapping, args.currency)
    data = _materialize(bundle, cfg, args)
    run_id = _run_id(args.bundle, args)
    db_path = Path(args.db)
    result = {"command": "apply", "db": str(db_path), "run_id": run_id, "dry_run": not args.apply}
    if not args.apply:
        result["counts"] = _plan_counts(data)
        _print(result)
        return 0
    require(db_path.is_file(), "Apply needs an existing POS database file.")
    package = _package(args.bundle, args)
    backup = args.backup or package / "backups" / (uuid.uuid4().hex + ".sqlite")
    private_output(backup, Path(__file__).resolve().parents[3])
    result["backup"] = backup_database(db_path, backup)
    write_json(
        str(backup) + ".json",
        {"target": str(db_path.resolve()), "sha256": result["backup"]["sha256"]},
        exclusive=True,
    )
    print("Pre-import backup", backup, file=sys.stderr)
    progress = Progress(package, run_id)
    db = open_rw(db_path)
    try:
        progress.begin_run(
            tenant=args.tenant,
            instance=args.instance,
            revision=args.revision,
            scope=args.scope,
            cutoff=args.cutoff,
            from_day=args.from_day,
            through_day=args.through_day,
            expected_unique=len(data["orders"]),
        )
        if table_exists(db, "fn_import_origin"):
            own.check_origin(db, args.tenant, args.instance)
        _ensure_aux(db)
        with transaction(db):
            own.initialize(db, args.tenant, args.instance)
            if args.scope in ("both", "balances"):
                prior = own.receipt(db, "controls", 1)
                if prior:
                    require(args.cutoff >= prior["target"], "Refusing an older financial cutoff.")
            require(
                not payment_conflicts(db, data),
                "Missing previous receipt or local payment. Reconcile the complete selected order history.",
            )
        for area in WRITERS:
            result[area] = _write_series(db, area, data[area], cfg, progress, batch_size=args.batch_size)
        with transaction(db):
            if data.get("activity"):
                balances.payment_snapshot(db, data)
            if args.scope in ("both", "balances"):
                balances.late_fee_snapshot(db, data["fees"], args.cutoff[:10])
                result["balances"] = balances.apply_snapshot(
                    db,
                    data["accounts"],
                    cfg,
                    args.cutoff[:10],
                    invoices=data["invoice_balances"],
                    fallback=args.allow_opening_balances,
                    entity_base=args.balance_entity_base,
                )
                result["credits"] = balances.store_credit(db, data["accounts"], args.cutoff[:10])
                own.save(db, "controls", 1, control_hash(data, args), args.cutoff)
            result["next_order_numbers"] = _advance_order_numbers(db)
            result["verification"] = _check(db, data, args)
            if not result["verification"]["passed"]:
                _print(result["verification"])
            require(
                result["verification"]["passed"],
                "Verification failed. Financial changes rolled back. Inspect committed batches and reconcile.",
            )
        result["db"] = {
            t: _count(db, t) for t in ("orders", "customers", "order_items", "payments", "catalog")
        }
        progress.finish_run("complete")
    except Exception:
        progress.finish_run("failed")
        raise
    finally:
        progress.close()
        db.close()
    _print(result)
    return 0


def _count(db, table):
    if not table_exists(db, table):
        return 0
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def cmd_verify(args):
    bundle = sources.discover(args.bundle)
    require(bundle, "No recognised source files in the bundle.")
    cfg = mapping.load(args.mapping, args.currency)
    data = _materialize(bundle, cfg, args)
    with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        result = _check(db, data, args)
    if args.json:
        private_output(args.json, Path(__file__).resolve().parents[3])
        write_json(args.json, result, exclusive=True)
    _print(dict(command="verify", **result))
    return 0 if result["passed"] else 1


def cmd_acquire_impl(args):
    from . import acquire

    return acquire.run(args)


def cmd_status(args):
    package = _package(args.bundle, args)
    run_id = _run_id(args.bundle, args)
    progress = Progress(package, run_id)
    try:
        result = {
            "command": "status",
            "run_id": run_id,
            "run": progress.run_row(),
            "counts": progress.counts(),
        }
    finally:
        progress.close()
    _print(result)
    return 0


def cmd_rollback(args):
    db_path = Path(args.db)
    require(db_path.is_file(), "Rollback needs the live database file.")
    require(args.backup and Path(args.backup).is_file(), "Rollback needs --backup FILE.")
    require(args.backup.resolve() != db_path.resolve(), "Backup must differ from target.")
    package = _package(args.bundle, args)
    require(
        not any(Path(str(args.backup) + suffix).exists() for suffix in ("-wal", "-journal", "-shm")),
        "Rollback requires a frozen standalone backup without SQLite sidecars.",
    )
    proof = json.loads(Path(str(args.backup) + ".json").read_text())
    require(
        proof == {"target": str(db_path.resolve()), "sha256": sha256_file(args.backup)},
        "Backup fingerprint or destination mismatch.",
    )
    safety = db_path.with_suffix(".pre-rollback-" + uuid.uuid4().hex + ".sqlite")
    with closing(
        sqlite3.connect(args.backup.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as source:
        require(
            integrity_ok(source)
            and foreign_keys_ok(source)
            and table_exists(source, "orders")
            and table_exists(source, "customers"),
            "Invalid POS backup.",
        )
        backup_database(db_path, safety)
        with closing(sqlite3.connect(db_path)) as target:
            source.backup(target)
            state = target.execute("PRAGMA integrity_check").fetchone()[0]
    result = {
        "command": "rollback",
        "restored": str(args.backup),
        "db": str(db_path),
        "safety_copy": str(safety),
        "integrity": state,
    }
    progress = Progress(package, _run_id(args.bundle, args))
    try:
        progress.finish_run("rolled_back")
    finally:
        progress.close()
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
    common.add_argument("--allow-opening-balances", action="store_true")
    common.add_argument(
        "--payment-coverage",
        nargs=2,
        metavar=("START", "END"),
        help="Attest a complete payment report for these dates and import dated activity",
    )
    common.add_argument("--expected-accounts", type=int)
    common.add_argument("--tenant", default="")
    common.add_argument("--instance", default="")
    common.add_argument("--revision", default="")
    common.add_argument("--cutoff", default=None)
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
    for name, func in (
        ("import-plan", cmd_plan),
        ("apply", cmd_apply),
        ("verify", cmd_verify),
        ("status", cmd_status),
        ("rollback", cmd_rollback),
    ):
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
    if args.command == "import-plan" and not args.cutoff:
        args.cutoff = date.today().isoformat()
    if args.command in ("apply", "verify", "rollback") and args.db is None:
        parser.error("--db is required for " + args.command)
    if getattr(args, "batch_size", 1) <= 0:
        parser.error("--batch-size must be positive")
    try:
        if args.command in ("apply", "verify") and not args.cutoff:
            raise OpError("Supply the agreed --cutoff.")
        if args.command in ("apply", "verify"):
            require(args.tenant.strip() and args.instance.strip(), "Supply --tenant and --instance.")
        return args.func(args)
    except (OpError, ValueError, KeyError, TypeError, OSError) as exc:
        print(f"operational importer stopped: {exc}", file=sys.stderr)
        return 2
    except sqlite3.Error as exc:
        print(f"operational importer database error: {exc}", file=sys.stderr)
        return 3
