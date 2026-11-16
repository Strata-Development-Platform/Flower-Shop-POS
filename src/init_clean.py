"""Create a new isolated POS database."""
import argparse
import os
from pathlib import Path
import sqlite3
from contextlib import closing
from . import sample_data


def initialize(path, sample=False, *, demo=False):
    path = Path(path).resolve()
    root = Path(__file__).resolve().parent
    # Exclusive creation prevents accidental replacement of a shop database.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    try:
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript((root / "schema.sql").read_text())
            db.executescript((root / "schema_writes.sql").read_text())
            db.executescript((root / "schema_reference.sql").read_text())
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("INSERT INTO seq(name,next) VALUES ('entity_id',1),('increment_id',1)")
            if demo:
                db.execute("INSERT INTO meta(k,v) VALUES ('demo','1')")
                db.execute("INSERT INTO settings(key,value,label,kind) VALUES ('access_mode','https','Network access','text')")
            if sample or demo:
                db.row_factory = sqlite3.Row
                db.execute("INSERT INTO meta(k,v) VALUES ('sample','1')")
                sample_data.seed(db)
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("Database integrity check failed")
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", help="New database path; must not already exist")
    parser.add_argument("--sample", action="store_true", help="Populate a fictional practice shop")
    parser.add_argument("--demo", action="store_true", help="Create a database reserved for the read-only HTTPS demo")
    args = parser.parse_args()
    print(initialize(args.database, sample=args.sample, demo=args.demo))
