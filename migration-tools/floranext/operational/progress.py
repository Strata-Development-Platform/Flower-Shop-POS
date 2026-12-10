"""Durable, resumable migration progress: record ledger + batch receipts.

The destination receipts govern restart. This private audit log and its CSV mirror are written
alongside it for human audit. Records are keyed by (area, source_id) so a re-run
updates the same identity instead of duplicating. Treat identifiers and audit records as private shop data.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

from .core import now, require, sha256_text

STATES = {"planned", "pending", "inserted", "updated", "unchanged", "verified", "held", "skipped", "error"}
CLEAN = {"unchanged", "verified"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    tenant TEXT, instance TEXT, revision TEXT, scope TEXT,
    cutoff TEXT, from_day TEXT, through_day TEXT, expected_unique INTEGER,
    started_at TEXT NOT NULL, updated_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running'
);
CREATE TABLE IF NOT EXISTS records (
    area TEXT NOT NULL, source_id TEXT NOT NULL,
    run_id TEXT NOT NULL, parent_source_id TEXT,
    input_hash TEXT, evidence TEXT,
    target_id TEXT, state TEXT NOT NULL, reason TEXT,
    attempts INTEGER NOT NULL DEFAULT 0, batch_no INTEGER,
    observed_at TEXT, updated_at TEXT NOT NULL,
    PRIMARY KEY (area, source_id)
);
CREATE INDEX IF NOT EXISTS idx_records_state ON records(area, state);
CREATE INDEX IF NOT EXISTS idx_records_target ON records(area, target_id);
CREATE TABLE IF NOT EXISTS batches (
    run_id TEXT NOT NULL, batch_no INTEGER NOT NULL,
    area TEXT NOT NULL, revision TEXT,
    first_source_id TEXT, last_source_id TEXT,
    expected INTEGER NOT NULL, inserted INTEGER NOT NULL, updated INTEGER NOT NULL,
    unchanged INTEGER NOT NULL, held INTEGER NOT NULL,
    state TEXT NOT NULL, receipt_sha TEXT NOT NULL, updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, batch_no)
);
"""


class Progress:
    def __init__(self, package, run_id):
        self.root = Path(package) / "progress"
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.path = self.root / "ledger.sqlite"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(_SCHEMA)
        self.run_id = run_id
        self.records_csv = self.root / "records.csv"
        self.batches_csv = self.root / "batches.csv"

    def close(self):
        try:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            self.db.close()

    def begin_run(
        self, *, tenant, instance, revision, scope, cutoff, from_day=None, through_day=None, expected_unique=0
    ):
        existing = self.db.execute("SELECT 1 FROM runs WHERE run_id=?", (self.run_id,)).fetchone()
        stamp = now()
        if existing is None:
            self.db.execute(
                "INSERT INTO runs(run_id,tenant,instance,revision,scope,cutoff,from_day,through_day,"
                "expected_unique,started_at,updated_at,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,'running')",
                (
                    self.run_id,
                    tenant,
                    instance,
                    revision,
                    scope,
                    cutoff,
                    from_day,
                    through_day,
                    int(expected_unique),
                    stamp,
                    stamp,
                ),
            )
        else:
            self.db.execute(
                "UPDATE runs SET updated_at=?, cutoff=?,expected_unique=?,status='running' WHERE run_id=?",
                (stamp, cutoff, expected_unique, self.run_id),
            )
        return {"run_id": self.run_id, "package": str(self.root.parent)}

    def finish_run(self, status):
        self.db.execute("UPDATE runs SET status=?, updated_at=? WHERE run_id=?", (status, now(), self.run_id))

    # ---- record ledger -----------------------------------------------------
    def get(self, area, source_id):
        row = self.db.execute(
            "SELECT * FROM records WHERE area=? AND source_id=?", (area, str(source_id))
        ).fetchone()
        return dict(row) if row else None

    def state(self, area, source_id):
        row = self.get(area, source_id)
        return row["state"] if row else None

    def put(
        self,
        area,
        source_id,
        *,
        parent_source_id=None,
        input_hash=None,
        evidence=None,
        target_id=None,
        state="pending",
        reason=None,
        batch_no=None,
    ):
        require(state in STATES, f"Unknown record state: {state}")
        stamp = now()
        prior = self.get(area, source_id)
        attempts = (prior["attempts"] if prior else 0) + 1
        if prior is not None:
            input_hash = input_hash if input_hash is not None else prior["input_hash"]
            evidence = evidence if evidence is not None else prior["evidence"]
            parent_source_id = parent_source_id if parent_source_id is not None else prior["parent_source_id"]
            target_id = target_id if target_id is not None else prior["target_id"]
        self.db.execute(
            "INSERT INTO records(area,source_id,run_id,parent_source_id,input_hash,evidence,target_id,"
            "state,reason,attempts,batch_no,observed_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(area,source_id) DO UPDATE SET run_id=excluded.run_id,parent_source_id=excluded.parent_source_id,"
            "input_hash=excluded.input_hash,evidence=excluded.evidence,target_id=excluded.target_id,state=excluded.state,"
            "reason=excluded.reason,attempts=excluded.attempts,batch_no=excluded.batch_no,"
            "observed_at=excluded.observed_at,updated_at=excluded.updated_at",
            (
                area,
                str(source_id),
                self.run_id,
                _opt(parent_source_id),
                input_hash,
                evidence,
                _opt(target_id),
                state,
                reason,
                attempts,
                batch_no,
                stamp,
                stamp,
            ),
        )
        self._append_records_csv(
            area, source_id, parent_source_id, input_hash, evidence, target_id, state, reason, batch_no, stamp
        )

    def pending(self, area):
        rows = self.db.execute(
            "SELECT source_id FROM records WHERE area=? AND state NOT IN ('unchanged','verified','skipped')",
            (area,),
        ).fetchall()
        return [r[0] for r in rows]

    def set_state(self, area, source_id, state, *, target_id=None, reason=None, batch_no=None):
        prior = self.get(area, source_id)
        require(prior is not None, f"Record not tracked: {area}/{source_id}")
        self.put(
            area,
            source_id,
            parent_source_id=prior["parent_source_id"],
            input_hash=prior["input_hash"],
            evidence=prior["evidence"],
            target_id=target_id if target_id is not None else prior["target_id"],
            state=state,
            reason=reason,
            batch_no=batch_no,
        )

    # ---- batch receipts ----------------------------------------------------
    def receipt(
        self,
        batch_no,
        *,
        area,
        revision,
        first_source_id,
        last_source_id,
        expected,
        inserted,
        updated,
        unchanged,
        held,
        state,
    ):
        stamp = now()
        proof = {
            "run_id": self.run_id,
            "batch": batch_no,
            "area": area,
            "first": first_source_id,
            "last": last_source_id,
            "expected": expected,
            "inserted": inserted,
            "updated": updated,
            "unchanged": unchanged,
            "held": held,
            "at": stamp,
        }
        receipt_sha = sha256_text(json.dumps(proof, sort_keys=True))
        self.db.execute(
            "INSERT INTO batches(run_id,batch_no,area,revision,first_source_id,last_source_id,"
            "expected,inserted,updated,unchanged,held,state,receipt_sha,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                self.run_id,
                batch_no,
                area,
                revision,
                _opt(first_source_id),
                _opt(last_source_id),
                expected,
                inserted,
                updated,
                unchanged,
                held,
                state,
                receipt_sha,
                stamp,
            ),
        )
        self._append_batches_csv(
            batch_no,
            area,
            revision,
            first_source_id,
            last_source_id,
            expected,
            inserted,
            updated,
            unchanged,
            held,
            state,
            receipt_sha,
            stamp,
        )
        return receipt_sha

    # ---- resume / status ---------------------------------------------------
    def next_batch(self):
        return self.db.execute(
            "SELECT coalesce(max(batch_no),0)+1 FROM batches WHERE run_id=?", (self.run_id,)
        ).fetchone()[0]

    def last_batch(self, area):
        row = self.db.execute(
            "SELECT * FROM batches WHERE run_id=? AND area=? AND state='ok' ORDER BY batch_no DESC LIMIT 1",
            (self.run_id, area),
        ).fetchone()
        return dict(row) if row else None

    def counts(self):
        rows = self.db.execute(
            "SELECT area, state, count(*) AS n FROM records GROUP BY area, state"
        ).fetchall()
        result = {}
        for row in rows:
            result.setdefault(row["area"], {})[row["state"]] = row["n"]
        return result

    def run_row(self):
        row = self.db.execute("SELECT * FROM runs WHERE run_id=?", (self.run_id,)).fetchone()
        return dict(row) if row else None

    # ---- CSV audit mirrors (best effort; SQLite stays authoritative) ------
    def _append(self, path, heading, row):
        try:
            new = not path.exists()
            with path.open("a", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                if new:
                    writer.writerow(heading)
                writer.writerow(row)
        except OSError:
            pass

    def _append_records_csv(
        self, area, source_id, parent, input_hash, evidence, target_id, state, reason, batch, at
    ):
        self._append(
            self.records_csv,
            [
                "area",
                "source_id",
                "parent_id",
                "observed_at",
                "input_hash",
                "evidence",
                "batch",
                "target_id",
                "state",
                "reason",
            ],
            [
                area,
                source_id,
                _opt(parent),
                at,
                input_hash,
                evidence,
                batch,
                _opt(target_id),
                state,
                reason or "",
            ],
        )

    def _append_batches_csv(
        self, batch, area, revision, first, last, expected, inserted, updated, unchanged, held, state, sha, at
    ):
        self._append(
            self.batches_csv,
            [
                "run",
                "batch",
                "revision",
                "area",
                "first_boundary",
                "last_boundary",
                "expected_unique",
                "inserted",
                "updated",
                "unchanged",
                "held",
                "state",
                "receipt_sha",
                "updated_at",
            ],
            [
                self.run_id,
                batch,
                revision,
                area,
                _opt(first),
                _opt(last),
                expected,
                inserted,
                updated,
                unchanged,
                held,
                state,
                sha,
                at,
            ],
        )


def _opt(value):
    return None if value is None else str(value)
