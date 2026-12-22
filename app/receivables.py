"""Current house-account balances, with traceable verification of ambiguous invoices."""

from collections import OrderedDict, defaultdict
from contextlib import contextmanager
from decimal import Decimal, DecimalException
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import Lock

if __package__:
    from . import customer_accounts, financials, imported_payments, historical_review
else:
    import customer_accounts
    import financials
    import imported_payments
    import historical_review


ADJUSTMENTS = {"Account payment", "Credit", "Balance forward"}
EVIDENCE_FIELDS = ("entity_id", "kind", "business_date", "invoice_total", "paid", "tender_paid", "due", "refund")
STATEMENT_NOTE = "Imported statement as of "


class SnapshotReader:
    """Reuse read-only results only inside the same file and SQLite data version.

    Each reader owns its connection. Its cache is valid only under read()'s lock.
    """

    def __init__(self):
        self._lock = Lock()
        self._db = None
        self._identity = None
        self._reset()

    def _reset(self, version=None):
        self._version = version
        self.cache = {}

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = self._identity = None
                self._reset()

    @contextmanager
    def read(self, database):
        with self._lock:
            path = Path(database).resolve()
            stat = path.stat()
            identity = (path, stat.st_dev, stat.st_ino)
            if identity != self._identity:
                if self._db is not None:
                    self._db.close()
                self._db = self._identity = None
                self._reset()
                self._db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, check_same_thread=False)
                self._db.row_factory = sqlite3.Row
                self._identity = identity
            with self._db as db:
                db.execute("BEGIN")
                version = db.execute("PRAGMA data_version").fetchone()[0]
                if version != self._version:
                    self._reset(version)
                yield db


class CustomerDirectory(SnapshotReader):
    def _reset(self, version=None):
        super()._reset(version)
        self._profiles = self._directory = self._reference_index = None
        self._company_ledger = self._company_report = None
        self._period = self._period_ledger = None
        self._due_report = self._receivables_overview = None
        self._tickets = OrderedDict()
        self._reports = OrderedDict()
        self._order_ids = defaultdict(list)
        self._list_rows = {}

    def profiles(self, db):
        if self._profiles is None:
            self._profiles = customer_accounts.Accounts(db)
        return self._profiles

    def directory(self, db):
        if self._directory is None:
            self._directory = customer_accounts.Accounts(db, order_rows=db.execute(
                "SELECT entity_id,customer_id,customer_name,customer_email,guest_email_key"
                " FROM orders ORDER BY entity_id DESC"))
            for entity_id, key in self._directory.order_accounts.items():
                self._order_ids[key].append(entity_id)
        return self._directory

    def order_ids(self, db, key):
        """Effective buyer history without constructing a financial ledger."""
        self.directory(db)
        return tuple(self._order_ids.get(key, ()))

    def account_report(self, db, key):
        if key not in self.directory(db).profiles:
            return None
        return self._report_for(db, {key})

    def ticket_references(self, db, increment_id):
        if self._reference_index is not None:
            return self._reference_index
        # Don't construct a shop-wide tax ledger just to inspect one ticket.
        number = financials.OrderReferenceIndex.ticket_number(increment_id)
        if not number:
            return self.reference_index(db)
        if number not in self._tickets:
            self._tickets[number] = financials.OrderReferenceIndex.for_ticket(db, number)
            if len(self._tickets) > 16:
                self._tickets.popitem(last=False)
        return self._tickets[number]

    def reference_index(self, db):
        if self._reference_index is None:
            references = financials.OrderReferenceIndex.from_database(db)
            references.tax_rows = references.read_tax(db)
            self._reference_index = references
        return self._reference_index

    def period_ledger(self, db, start, end):
        """Keep only the latest time window. A loaded company ledger covers every window."""
        if self._company_ledger is not None or not (start or end):
            return self.company_ledger(db)
        if self._period != (start, end):
            ids = financials.period_order_ids(db, start, end)
            self._period_ledger = financials.OrderLedger(
                db, entity_ids=ids, reference_index=self.reference_index(db) if ids else None)
            self._period = (start, end)
        return self._period_ledger

    def company_ledger(self, db):
        """Read-only report model, scoped to this connection's current SQLite snapshot."""
        if self._company_ledger is None:
            self._company_ledger = financials.OrderLedger(db, reference_index=self.reference_index(db))
            self._period = self._period_ledger = None
        return self._company_ledger

    def company_report(self, db):
        if self._company_report is None:
            self._company_report = self._make_report(db, self.company_ledger(db))
            self._due_report = None
            self._reports.clear()
        return self._company_report

    def due_report(self, db):
        """Keep the due list separate from full sales and customer history."""
        if self._company_ledger is not None:
            return self.company_report(db)
        if self._due_report is None:
            rows = db.execute("""SELECT entity_id, increment_id, channel_suffix, order_type,
                                 payment_method, payment_method_print, house_account_due_date FROM orders""")
            ids = {row["entity_id"] for row in rows if financials.is_house(dict(row))}
            # Review queues also check cancellations and refunds against recent imports.
            cutoff = statement_cutoff(db)
            if cutoff and imported_payments.report_exists(db):
                ids.update(row[0] for row in db.execute("""SELECT DISTINCT entity_id FROM imported_payment_activity
                    WHERE payment_date>? AND amount_cents<>0 AND entity_id IS NOT NULL""", (cutoff,)))
            # OrderLedger expands conflicting references. Resolve guest identities
            # against all buyers, including those with only non-account orders.
            ledger = financials.OrderLedger(db, entity_ids=ids,
                                           reference_index=self.reference_index(db) if ids else None)
            self._due_report = Receivables(db, ledger, accounts=self.directory(db).with_ledger(ledger))
        return self._due_report

    def due_overview(self, db):
        if self._receivables_overview is None:
            self._receivables_overview = self.due_report(db).report_overview()
        return self._receivables_overview

    def receivables_page(self, db, params):
        """Reuse balance/review classification; project fresh rows for each request."""
        return self.due_report(db).report(params, overview=self.due_overview(db))

    def _make_report(self, db, ledger):
        report = Receivables(db, ledger, accounts=self.directory(db).with_ledger(ledger))
        for entries in report.accounts.orders.values():
            for i, entry in enumerate(entries):
                if entry["house_account_due_date"] and (invoice := report.invoice(entry["entity_id"])):
                    entries[i] = {**entry, "due": invoice["open_balance"]}
        return report

    def _report_for(self, db, keys):
        if self._company_ledger is not None:
            return self.company_report(db)
        for cached_keys, report in self._reports.items():
            if keys <= cached_keys:
                self._reports.move_to_end(cached_keys)
                return report
        entity_ids = [eid for key in keys for eid in self._order_ids.get(key, ())]
        ledger = financials.OrderLedger(db, entity_ids=entity_ids,
                                       reference_index=self.reference_index(db) if entity_ids else None)
        report = self._make_report(db, ledger)
        self._reports[frozenset(keys)] = report
        if len(self._reports) > 8:
            self._reports.popitem(last=False)
        return report

    def list_page(self, db, params):
        accounts = self.directory(db)
        matches = accounts.search(params.get("q") or "")
        page = financials.page_rows([{"key": key, "profile": profile} for key, profile in matches], params)
        missing = [row for row in page["rows"] if row["key"] not in self._list_rows]
        if missing:
            report = self._report_for(db, {row["key"] for row in missing})
            for row in missing:
                key = row["key"]
                invoices = list(report.account_invoices(key))
                totals = report.account_totals(key, [invoice for invoice in invoices if invoice["open_balance"]])
                balance = financials.public_money(totals)["open_balance"]
                self._list_rows[key] = {
                    **report.accounts.list_row(key, row["profile"]),
                    "known_due": balance, "house_account_due": balance,
                    "unverified_house_invoices": sum(invoice["open_balance"] is None for invoice in invoices),
                }
        page["rows"] = [self._list_rows[row["key"]] for row in page["rows"]]
        return page


def verified_amount(value, invoice_total):
    try:
        amount = Decimal(str(value))
        balance = financials.cents(amount)
        if balance is not None and Decimal(balance) / 100 == amount and 0 <= balance <= invoice_total:
            return balance
    except (DecimalException, ValueError):
        pass
    raise ValueError("Enter a verified balance between zero and the invoice total, with up to two decimal places.")


def save_review(db, entity_id, balance, evidence, note, verified_at, *, actor="shop"):
    db.execute("""CREATE TABLE IF NOT EXISTS receivable_reviews (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
        balance_cents INTEGER NOT NULL CHECK (balance_cents >= 0),
        evidence TEXT NOT NULL,
        note TEXT NOT NULL,
        verified_at TEXT NOT NULL,
        revision INTEGER NOT NULL
    )""")
    previous = db.execute("SELECT * FROM receivable_reviews WHERE entity_id=?", (entity_id,)).fetchone()
    db.execute("""INSERT INTO receivable_reviews VALUES (?, ?, ?, ?, ?, 1)
        ON CONFLICT(entity_id) DO UPDATE SET balance_cents=excluded.balance_cents,
        evidence=excluded.evidence, note=excluded.note, verified_at=excluded.verified_at,
        revision=receivable_reviews.revision + 1""", (entity_id, balance, evidence, note, verified_at))
    db.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES (?,?,'receivable_reviews',?,'verified_balance',?,?)",
               (verified_at, actor, str(entity_id), json.dumps(dict(previous)) if previous else None,
                json.dumps({"balance_cents": balance, "note": note, "evidence": evidence})))


def late_fee_snapshot(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='imported_late_fee_snapshot'").fetchone():
        return None, []
    date = db.execute("SELECT as_of FROM imported_late_fee_snapshot WHERE id=1").fetchone()
    return date[0] if date else None, db.execute(
        "SELECT customer_id,charge_date,remaining_cents FROM imported_late_fees ORDER BY customer_id,charge_date"
    ).fetchall()


def save_late_fee_snapshot(db, as_of, grouped):
    previous_day, previous = late_fee_snapshot(db)
    if previous_day and previous_day > as_of:
        raise ValueError("A newer imported late-fee snapshot already exists.")
    rows = sorted((int(key.split(":", 1)[1]), day, amount) for (key, day), amount in grouped.items())
    if previous_day == as_of and [tuple(row) for row in previous] == rows:
        return 0
    db.execute("""CREATE TABLE IF NOT EXISTS imported_late_fee_snapshot (
        id INTEGER PRIMARY KEY CHECK (id=1), as_of TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS imported_late_fees (
        customer_id INTEGER NOT NULL REFERENCES customers(customer_id), charge_date TEXT NOT NULL,
        remaining_cents INTEGER NOT NULL CHECK(remaining_cents>0), PRIMARY KEY(customer_id,charge_date)
    )""")
    db.execute("DELETE FROM imported_late_fees")
    db.executemany("INSERT INTO imported_late_fees VALUES (?,?,?)", rows)
    db.execute("INSERT INTO imported_late_fee_snapshot VALUES (1,?) ON CONFLICT(id) DO UPDATE SET as_of=excluded.as_of",
               (as_of,))
    return len(set(rows) ^ {tuple(row) for row in previous})


def evidence_values(entry):
    return [entry[field] for field in EVIDENCE_FIELDS]


def statement_cutoff(db):
    """Read the cutoff recorded by the statement importer, independently of payment coverage."""
    dates = (financials.json_object(row[0]).get("note", "") for row in db.execute(
        "SELECT new FROM audit_log WHERE tbl='receivable_reviews' AND field='verified_balance' AND actor='migration'"))
    return max((day for note in dates if isinstance(note, str) and note.startswith(STATEMENT_NOTE)
                and (day := financials.date_text(note[len(STATEMENT_NOTE):]))), default=None)


class Receivables:
    def __init__(self, db, ledger, *, allow_legacy_evidence=True, accounts=None):
        self.db = db
        self.allow_legacy_evidence = allow_legacy_evidence
        self.legacy_receivables = None
        self.ledger = ledger
        self.pending_removals = {row[0] for row in db.execute("SELECT entity_id FROM order_removal_requests WHERE state='pending'")} if db.execute("SELECT 1 FROM sqlite_master WHERE name='order_removal_requests'").fetchone() else set()
        self.accounts = customer_accounts.Accounts(db, ledger) if accounts is None else accounts
        self.raw_orders = {row["entity_id"]: row for row in ledger.raw_orders}
        self.collections = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='invoice_collections'").fetchone():
            self.collections = dict(db.execute("SELECT entity_id,sum(cents) FROM invoice_collections GROUP BY entity_id"))
        self.edited_balances = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_edit_balances'").fetchone():
            self.edited_balances = dict(db.execute("SELECT entity_id,balance_cents FROM order_edit_balances"))
        self.refunds = {}
        self.write_offs = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='invoice_adjustments'").fetchone():
            for row in db.execute("SELECT entity_id,kind,sum(cents) amount FROM invoice_adjustments GROUP BY entity_id,kind"):
                (self.refunds if row["kind"] == "refund" else self.write_offs)[row["entity_id"]] = row["amount"]
        self.reviews = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receivable_reviews'").fetchone():
            self.reviews = {row["entity_id"]: dict(row) for row in db.execute("SELECT * FROM receivable_reviews")}
        self.native_fee_ids = set()
        self.native_fee_ids.update(eid for eid, row in self.raw_orders.items() if row.get("order_type") == "House Account / Late Fee")
        self.fee_waivers = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='late_fee_assessments'").fetchone():
            self.native_fee_ids.update(row[0] for row in db.execute('SELECT fee_entity_id FROM late_fee_assessments'))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='late_fee_import_waivers'").fetchone():
            self.fee_waivers = {(row[0], row[1]): row[2] for row in db.execute('SELECT customer_id,charge_date,cents FROM late_fee_import_waivers')}
        self.late_fees = defaultdict(list)
        self.late_fee_as_of, fees = late_fee_snapshot(db)
        for customer_id, day, amount in fees:
            amount = max(amount - self.fee_waivers.get((customer_id, day), 0), 0)
            if not amount:
                continue
            key = customer_accounts.account_key(self.accounts.aliases.get(customer_id, customer_id))
            self.late_fees[key].append({
                "increment_id": "Imported late fee", "business_date": day, "entity_id": None,
                "open_balance": amount, "name": self.accounts.profiles[key]["name"],
            })
        self.adjustments = defaultdict(list)
        for entry in ledger.entries.values():
            key = self.accounts.order_accounts.get(entry["entity_id"])
            if key and entry["included"] and entry["house"] and entry["kind"] in ADJUSTMENTS:
                self.adjustments[key].append(entry)

    def invoice(self, entity_id):
        entry = self.ledger.entries.get(entity_id)
        if entry and entry.get('removed'):
            return None
        if not entry or not (entry["included"] and entry["house"] and entry["kind"] == "Invoice"
                             and (entry["invoice_total"] > 0 or entity_id in self.edited_balances and entry["invoice_total"] == 0)):
            return None
        key = self.accounts.order_accounts.get(entity_id)
        profile = self.accounts.profiles.get(key, {})
        linked = bool(profile and not profile.get("ambiguous_email"))
        day = entry["business_date"]
        adjustments = [] if entry.get("house_account_due_date") else [
            evidence_values(row) for row in self.adjustments[key]
            if not day or not row["business_date"] or row["business_date"] >= day
        ]
        order = self.raw_orders[entity_id]
        archived = order["source"] != "clone"
        house_charge = archived and financials.house_tender(order)
        evidence = sha256(json.dumps([key, linked, archived, house_charge, evidence_values(entry), adjustments]).encode()).hexdigest()
        saved = self.reviews.get(entity_id, {})
        balance, reason = None, None
        verified = linked and saved.get("evidence") == evidence
        if linked and saved and not verified and archived and self.allow_legacy_evidence:
            # Existing statement verifications may have been stored before the
            # payment parser stopped including sentence punctuation in amounts.
            if self.legacy_receivables is None:
                legacy = financials.OrderLedger(self.db, entity_ids=self.ledger.entity_ids,
                                                capture_pattern=financials.LEGACY_CAPTURE,
                                                reference_index=self.ledger.reference_index if self.ledger.entity_ids is not None else None)
                self.legacy_receivables = Receivables(self.db, legacy, allow_legacy_evidence=False,
                                                     accounts=self.accounts.with_ledger(legacy)
                                                     if self.ledger.entity_ids is not None else None)
            previous = self.legacy_receivables.invoice(entity_id)
            verified = bool(previous and previous["verified_at"])
        if not linked:
            reason = "Link the invoice to a verified buyer account."
        elif verified:
            balance = saved["balance_cents"]
        elif saved:
            reason = "Invoice or account activity changed after verification."
        elif house_charge:
            reason = "The archived payment method is a house-account charge. Verify against the account statement."
        elif entry["due"] is None:
            reason = "Payment evidence is missing or conflicts."
        elif archived and entry["due"]:
            reason = "Verify this archived balance against the current account statement."
        elif entry["refund"] or (entry["due"] and adjustments):
            reason = "Verify refunds, credits, or account payments against this invoice."
        else:
            balance = entry["due"]
        if entity_id in self.edited_balances and not verified:
            balance = self.edited_balances[entity_id]
            reason = None if balance is not None else "Verify the original house-account balance before applying this pricing change."
            if not linked:
                balance, reason = None, "Link the invoice to a verified buyer account."
        collected = self.collections.get(entity_id, 0) - self.refunds.get(entity_id, 0)
        written_off = self.write_offs.get(entity_id, 0)
        if balance is not None:
            balance = balance - collected - written_off
            if entity_id not in self.edited_balances:
                balance = max(balance, 0)
        revision = saved.get("revision", 0)
        # A receipt posted while a reviewer has the invoice open invalidates the form,
        # while the earlier verification still applies to the pre-collection balance.
        review_version = f"{revision}:{collected}:{written_off}" if collected or written_off else revision
        return {**entry, "removal_pending":entity_id in self.pending_removals, "collected": collected, "written_off": written_off, "account_key": key if linked else None,
                "name": profile.get("name") or entry["customer_name"] or "Unassigned buyer",
                "open_balance": balance, "review_reason": reason, "evidence": evidence,
                "revision": review_version,
                "verified_at": saved["verified_at"] if verified else None,
                "verification_note": saved["note"] if verified else None}

    def account_totals(self, key, invoices):
        fees = sum(row["open_balance"] for row in self.late_fees.get(key, ()))
        name = invoices[0]["name"] if invoices else self.accounts.profiles[key]["name"]
        return {"name": name, "account_key": key,
                "open_balance": sum(row["open_balance"] for row in invoices) + fees,
                "open_invoices": len(invoices), "late_fees": fees + sum(max(row["open_balance"],0) for row in invoices if row["entity_id"] in self.native_fee_ids)}

    def open_accounts(self, *, archived_only=False):
        open_invoices = defaultdict(list)
        review = []
        for entity_id, entry in self.ledger.entries.items():
            if archived_only and entry["source"] == "clone":
                continue
            invoice = self.invoice(entity_id)
            if not invoice:
                continue
            if invoice["review_reason"]:
                review.append(invoice)
            if invoice["open_balance"]:
                open_invoices[invoice["account_key"]].append(invoice)
        keys = dict.fromkeys((*open_invoices, *self.late_fees))
        accounts = [self.account_totals(key, open_invoices.get(key, ())) for key in keys]
        accounts.sort(key=lambda row: (-row["open_balance"], (row["name"] or "").casefold()))
        return accounts, review

    def recent_account_activity(self, cutoff):
        affected, exceptions = set(), []
        if not cutoff or not imported_payments.report_exists(self.db):
            return affected, exceptions
        seen = set()
        for row in self.db.execute("""SELECT * FROM imported_payment_activity
                WHERE payment_date>? AND amount_cents<>0 ORDER BY payment_date DESC, id DESC""", (cutoff,)):
            raw = financials.json_object(row["raw"])
            eid = row["entity_id"]
            if self.ledger.entries.get(eid, {}).get("kind") == "Cancelled":
                continue
            house = (row["kind"] != "Refund" or self.ledger.entries.get(eid, {}).get("house")
                     or "house account" in str(raw.get("Payment Method") or "").casefold()
                     or "house account" in str(raw.get("Order #") or "").casefold())
            if not house or row["source_key"] in seen:
                continue
            seen.add(row["source_key"])
            if eid is not None:
                affected.add(eid)
            reason = None
            if row["requires_review"]:
                reason = "Duplicate imported account activity."
            elif eid is None:
                reason = "Imported account activity could not be matched to a ticket."
            elif ((invoice := self.invoice(eid)) and invoice["verified_at"]
                  and (invoice["open_balance"] or row["kind"] == "Refund" or row["amount_cents"] < 0)):
                saved = self.reviews[eid]
                note = saved["note"]
                note_date = financials.date_text(note[len(STATEMENT_NOTE):]) if note.startswith(STATEMENT_NOTE) else None
                if row["payment_date"] > (note_date or financials.date_text(saved["verified_at"]) or cutoff):
                    reason = "Imported activity is newer than this ticket’s verified balance."
            if reason:
                exceptions.append({"entity_id": eid, "business_date": row["payment_date"],
                                  "account_key": self.accounts.order_accounts.get(eid), "name": raw.get("Sender"),
                                  "increment_id": raw.get("Order #") or row["order_reference"],
                                  "review_reason": reason,
                                  "review_kind": row["kind"], "review_amount": row["amount_cents"] / 100})
        return affected, exceptions

    def review_queues(self, invoices, *, resolved=None):
        cutoff = statement_cutoff(self.db)
        affected, current = self.recent_account_activity(cutoff)
        archive = []
        for invoice in invoices:
            if (invoice["source"] == "clone" or invoice["entity_id"] in self.reviews
                    or invoice["entity_id"] in affected
                    or (cutoff and invoice["business_date"] and invoice["business_date"] > cutoff)):
                current.append(invoice)
            else:
                decision = historical_review.lookup("Historical receivables", invoice["increment_id"],
                                                    invoice["review_reason"], historical_review.receivable_evidence(invoice))
                if not decision:
                    archive.append(invoice)
                elif resolved is not None:
                    resolved.append({**invoice, "resolution_note": decision["explanation"]})
        return current, archive

    def customer_summary(self, key):
        invoices = list(self.account_invoices(key))
        current, archive = self.review_queues(row for row in invoices if row["review_reason"])
        summary = self.account_totals(key, [row for row in invoices if row["open_balance"]])
        summary["current_review_count"] = sum(row["account_key"] == key or
            self.accounts.order_accounts.get(row["entity_id"]) == key for row in current)
        summary["archive_review_count"] = len(archive)
        return financials.public_money(summary), {row["entity_id"]: row for row in invoices}

    def report_overview(self):
        accounts, review = self.open_accounts()
        resolved = []
        current, archive = self.review_queues(review, resolved=resolved)
        resolved_ids = {row["entity_id"] for row in resolved}
        pending = [row for row in review if row["entity_id"] not in resolved_ids]
        return accounts, review, pending, current, archive, resolved

    def report(self, params, *, overview=None):
        accounts, review, pending, current, archive, resolved = self.report_overview() if overview is None else overview
        view = params.get("view")
        rows = {"review": pending, "current": current, "archive": archive, "archive_resolved": resolved}.get(view)
        query = (params.get("q") or "").strip().casefold()
        matching_accounts = {key for key, _ in self.accounts.search(query)} if query else set()
        if rows is None:
            rows = accounts if not query else [row for row in accounts if row["account_key"] in matching_accounts
                                               or query in (row["name"] or "").casefold()]
        else:
            start, end = financials.date_bounds(params)
            rows = sorted((row for row in rows if financials.within(row["business_date"], start, end)
                           and (row["account_key"] in matching_accounts
                                or any(query in str(row.get(field) or "").casefold()
                                       for field in ("name", "increment_id", "review_reason")))),
                          key=lambda row: (row["business_date"] or "", row.get("entity_id") or 0), reverse=True)
        if view not in {"review", "current", "archive", "archive_resolved"}:
            sort = params.get("sort") if params.get("sort") in {"name", "open_balance"} else "open_balance"
            direction = str(params.get("dir") or ("ASC" if sort == "name" else "DESC")).upper()
            direction = direction if direction in {"ASC", "DESC"} else "DESC"
            rows = sorted(rows, key=lambda row: ((row["name"] or "").casefold(), row["account_key"]))
            if sort == "open_balance":
                rows.sort(key=lambda row: row["open_balance"], reverse=direction == "DESC")
            elif direction == "DESC":
                rows.reverse()
            open_rows = []
            for row in rows:
                profile = self.accounts.profiles[row["account_key"]]
                email = profile.get("email")
                open_rows.append(financials.public_money({
                    **row, "email": email if financials.buyer_email(email) else None,
                    "phone": profile.get("phone") or profile.get("phone_cell") or profile.get("phone_home"),
                }))
            report = {"rows": open_rows, "total": len(rows),
                      "page": 1, "pageSize": max(1, len(rows)), "all_accounts": True,
                      "sort": sort, "dir": direction}
        else:
            report = financials.page_rows(rows, params)
        return {**report, "open_accounts": len(accounts), "review_count": len(pending),
                "current_review_count": len(current), "archive_review_count": len(archive),
                "archive_resolved_count": len(resolved),
                "open_invoices": sum(row["open_invoices"] for row in accounts),
                "open_balance": sum(row["open_balance"] for row in accounts) / 100,
                "late_fees": sum(row["late_fees"] for row in accounts) / 100,
                "late_fee_as_of": self.late_fee_as_of,
                "archived_balances_missing": bool(review and not self.reviews and not self.late_fee_as_of
                                                  and any(row["source"] != "clone" for row in review))}

    def account_invoices(self, key):
        for row in self.accounts.orders.get(key, ()):
            if row.get('order_reversal'):
                continue
            invoice = self.invoice(row["entity_id"])
            if invoice is not None:
                yield invoice

    def open_invoices(self, key):
        return sorted((row for row in self.account_invoices(key) if row["open_balance"]),
                      key=lambda row: (row["business_date"] or "", row["entity_id"]))

    def statement(self, key):
        if key not in self.accounts.profiles:
            return []
        return sorted([*self.open_invoices(key), *self.late_fees.get(key, ())],
                      key=lambda row: (row["business_date"] or "", row["entity_id"] or 0))


def collection_accounts(db, *, location=None, company=False, directory=None):
    """One due-list projection for collection and register entry points.

    Collection-only staff see invoices sold at their active location. Account
    review/payment retains its established authorization and allocation rules.
    """
    if not company and location is None:
        return {'rows': [], 'total': 0, 'balance_cents': 0, 'review_count': 0,
                'scope': 'location', 'location_id': None}
    if directory is None:
        report = Receivables(db, financials.OrderLedger(db))
        accounts, review = report.open_accounts()
    else:
        report = directory.due_report(db)
        accounts, review = directory.due_overview(db)[:2]
    in_scope = lambda eid: company or (report.raw_orders.get(eid, {}).get('selling_location_id') or 1) == location
    rows = []
    for account in accounts:
        key = account['account_key']
        profile = report.accounts.profiles.get(key, {})
        if not profile:
            continue
        if company:
            balance = account['open_balance']
            invoice_count = account['open_invoices']
            payable = balance - sum(row['open_balance'] for row in report.late_fees.get(key, ()))
        else:
            invoices = [row for row in report.open_invoices(key) if in_scope(row['entity_id'])]
            invoice_count = len(invoices)
            balance = payable = sum(row['open_balance'] for row in invoices)
        if balance <= 0:
            continue
        rows.append({'account_key': key, 'customer_id': profile.get('customer_id'),
                     'name': account['name'] or 'Customer account', 'company': profile.get('company') or '',
                     'email': profile.get('email') or '', 'phone': profile.get('phone') or '',
                     'balance_cents': balance, 'payable_cents': payable, 'open_invoices': invoice_count})
    rows.sort(key=lambda row: (row['name'].casefold(), row['account_key']))
    return {'rows': rows, 'total': len(rows), 'balance_cents': sum(row['balance_cents'] for row in rows),
            'review_count': sum(in_scope(row['entity_id']) for row in review),
            'scope': 'company' if company else 'location', 'location_id': location}
