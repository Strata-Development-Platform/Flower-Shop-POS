#!/usr/bin/env python3
"""Offline Floranext capture, staging and exact account reconciliation (stdlib only)."""
import argparse
from contextlib import closing
import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import uuid

VERSION = "1.0.0"
POLICY = {"accounting_mode": "source_balance_snapshot", "manual_review": "exceptions_only",
          "balance_tolerance_minor_units": 0, "require_complete_account_set": True,
          "allow_balance_override": False, "history_posting": "informational_only"}
FORBIDDEN = {"password", "passwd", "cvv", "cvc", "pan", "cardnumber", "pincode", "timeclockpincode",
             "cookie", "cookies", "apikey", "accesstoken", "refreshtoken", "authorization", "mfasecret"}
MAX_BYTES = 128 * 1024 * 1024


class MigrationError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise MigrationError(message)


def digest(contents):
    return hashlib.sha256(contents).hexdigest()


def file_digest(path):
    checksum = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(block)
    return checksum.hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(parsed.utcoffset() is not None, "Cutoff needs an explicit timezone offset.")
        return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (AttributeError, TypeError, ValueError) as exc:
        raise MigrationError("Invalid timestamp; use an ISO timestamp with timezone.") from exc


def strict_pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON field; repair the input.")
        result[key] = value
    return result


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=strict_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(MigrationError("Nonfinite JSON value.")))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MigrationError("Cannot read JSON input.") from exc


def safe_path(root, relative):
    root = Path(root).resolve()
    require(isinstance(relative, str) and bool(relative), "Missing package-relative path.")
    rel = Path(relative)
    require(not rel.is_absolute() and '..' not in rel.parts and rel.parts, "Unsafe package-relative path.")
    candidate = root / rel
    require(all(not part.is_symlink() for part in [candidate, *candidate.parents] if part != root.parent),
            "Package paths must not contain symlinks.")
    require(candidate.resolve().is_relative_to(root), "Path escapes package.")
    return candidate


def write_json(path, value, *, exclusive=False):
    path = Path(path)
    require(not path.is_symlink(), "Output must not be a symlink.")
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if exclusive:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
    else:
        fd, temp = tempfile.mkstemp(prefix=".migration-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
            os.replace(temp, path)
        finally:
            Path(temp).unlink(missing_ok=True)


def read_bytes(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), "Input must be a regular file, not a symlink.")
    require(path.stat().st_size <= MAX_BYTES, "Input exceeds the 128 MiB per-file limit; split the supported export.")
    return path.read_bytes()


def private_output(path):
    repo = Path(__file__).resolve().parents[2]
    require(not Path(path).resolve().is_relative_to(repo), "Customer run files and outputs must be outside the repository.")


def check_export(value):
    if isinstance(value, dict):
        for key, item in value.items():
            require(re.sub(r'[^a-z0-9]', '', key.casefold()) not in FORBIDDEN,
                    "Export includes a prohibited credential/payment field; redact it before capture.")
            check_export(item)
    elif isinstance(value, list):
        for item in value:
            check_export(item)
    elif isinstance(value, str):
        require(not re.search(r'/key/[a-f0-9]{24,}|Bearer\s+[A-Za-z0-9._-]{16,}', value, re.I),
                "Export contains a session-bearing link or token; redact it before capture.")


def records(path):
    """Preserve every source field. No schema projection or financial posting."""
    path = Path(path)
    if path.suffix.casefold() == ".csv":
        reader = csv.DictReader(io.StringIO(read_bytes(path).decode("utf-8-sig")), strict=True)
        headings = reader.fieldnames or []
        require(headings and all(h and h.strip() for h in headings), "CSV requires nonempty column headings.")
        require(len({h.strip().casefold() for h in headings}) == len(headings), "CSV has duplicate column headings.")
        result = list(reader)
        require(all(None not in row and all(v is not None for v in row.values()) for row in result),
                "CSV rows must have exactly the declared columns.")
    elif path.suffix.casefold() in {".json", ".jsonl"}:
        if path.suffix.casefold() == ".jsonl":
            result = [json.loads(line, object_pairs_hook=strict_pairs) for line in
                      read_bytes(path).decode("utf-8-sig").splitlines() if line.strip()]
        else:
            result = load_json(path)
        require(isinstance(result, list) and all(isinstance(row, dict) for row in result),
                "Record export must contain an array/JSONL stream of objects.")
    else:
        return None
    check_export(result)
    # Reject NaN/Infinity even in unmapped original JSON fields.
    json.dumps(result, allow_nan=False)
    return result


def minor(value, scale):
    require(type(value) in {str, int}, "Money requires exact text/integer values, not floats.")
    raw = str(value).strip()
    require(bool(re.fullmatch(r'-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?', raw)),
            "Money must be an exact decimal number; blank, symbols and ambiguous formats are not zero.")
    try:
        units = Decimal(raw.replace(',', '')) * (10 ** scale)
        require(units.is_finite() and units == units.to_integral_value(), "Money has excess fractional precision.")
        require(abs(units) <= 9_000_000_000_000_000, "Money exceeds supported exact integer range.")
        return int(units)
    except InvalidOperation as exc:
        raise MigrationError("Invalid money value.") from exc


def manifest(package):
    private_output(package)
    package = Path(package)
    require(not package.is_symlink(), "Package root must not be a symlink.")
    value = load_json(safe_path(package, "manifest.json"))
    require(value.get("schema_version") == VERSION and value.get("verification_policy") == POLICY,
            "Unsupported package version or weakened verification policy.")
    for field in ("migration_id", "tenant_id", "source_instance_key", "currency", "cutoff_at"):
        require(isinstance(value.get(field), str) and bool(value[field].strip()), "Package metadata is incomplete.")
    require(timestamp(value['cutoff_at']) == value['cutoff_at'], "Package cutoff is not canonical.")
    require(type(value.get('minor_unit_digits')) is int and 0 <= value['minor_unit_digits'] <= 4,
            "Unsupported currency minor-unit precision.")
    require(type(value.get('expected_accounts')) is int and value['expected_accounts'] >= 0,
            "Expected source account count must be known and nonnegative.")
    require(isinstance(value.get('files'), list), "Manifest files must be a list.")
    return value


def initialize(package, tenant, instance, currency, scale, cutoff, expected, business_timezone):
    private_output(package)
    require(tenant.strip() and instance.strip(), "Tenant and source instance are required.")
    require(bool(re.fullmatch(r'[A-Z]{3}', currency)), "Currency must be a three-letter uppercase code.")
    require(type(scale) is int and 0 <= scale <= 4 and type(expected) is int and expected >= 0,
            "Invalid precision or expected account count.")
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        ZoneInfo(business_timezone)
    except ZoneInfoNotFoundError as exc:
        raise MigrationError("Use a valid IANA business timezone.") from exc
    package = Path(package)
    package.mkdir(mode=0o700, parents=True, exist_ok=False)
    result = {"schema_version": VERSION, "migration_id": str(uuid.uuid4()), "source_system": "floranext",
              "tenant_id": tenant, "source_instance_key": instance, "currency": currency,
              "minor_unit_digits": scale, "business_timezone": business_timezone,
              "cutoff_at": timestamp(cutoff), "created_at": now(), "expected_accounts": expected,
              "verification_policy": POLICY, "files": [], "source_balance_snapshot": None}
    write_json(package / "manifest.json", result, exclusive=True)
    return {"status": "initialized", "migration_id": result["migration_id"]}


def capture(package, input_file, kind, complete=False):
    data = manifest(package)
    require(bool(re.fullmatch(r'[a-z][a-z0-9_]{0,63}', kind)), "Use a simple lowercase record kind.")
    raw = read_bytes(input_file)
    parsed = records(input_file)
    checksum = digest(raw)
    existing = next((f for f in data['files'] if f['sha256'] == checksum and f['kind'] == kind), None)
    if existing:
        validate(package, require_balances=False)
        require(existing['coverage_complete'] == bool(complete), "Capture coverage changed; use a fresh capture run.")
        return {"status": "unchanged", "file_id": existing['id']}
    # New raw captures invalidate an old balance claim until normalized again.
    file_id = f"{kind}-{checksum}"
    filename = re.sub(r'[^A-Za-z0-9_.-]', '_', Path(input_file).name)
    relative = f"raw/{file_id}/{filename}"
    dest = safe_path(package, relative)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
    entry = {"id": file_id, "kind": kind, "path": relative, "sha256": checksum, "size_bytes": len(raw),
             "record_count": len(parsed) if parsed is not None else None, "captured_at": now(),
             "coverage_complete": bool(complete)}
    data['files'].append(entry)
    if kind == 'account_balances':
        data['source_balance_snapshot'] = None
    write_json(Path(package) / 'manifest.json', data)
    return {"status": "captured", "file_id": file_id, "record_count": entry['record_count']}


def scope(data):
    return {key: data[key] for key in ('tenant_id', 'source_instance_key', 'currency', 'minor_unit_digits', 'cutoff_at')}


def normalize_balances(package, file_id, mapping):
    data = validate(package, require_balances=False)
    entry = next((f for f in data['files'] if f['id'] == file_id), None)
    require(entry is not None and entry['kind'] == 'account_balances', "Select a captured account_balances file.")
    require(entry['coverage_complete'] is True, "Source account report coverage is not complete.")
    require(mapping.get('due_basis') == 'gross_due_including_late_fees',
            "Explicitly confirm the source due column includes outstanding fees and excludes unapplied credits.")
    require(all(isinstance(mapping.get(k), str) and mapping[k] for k in ('account_id', 'due', 'credit')),
            "Map source account ID, gross due and unapplied credit columns explicitly.")
    require(len({mapping[k] for k in ('account_id', 'due', 'credit')}) == 3,
            "Account ID, gross due and credit must map distinct source columns.")
    parsed = records(safe_path(package, entry['path']))
    require(parsed is not None, "Use CSV/JSON/JSONL for balance controls.")
    accounts = []
    for number, raw in enumerate(parsed, 1):
        require(all(mapping[k] in raw for k in ('account_id', 'due', 'credit')), f"Required balance column missing on row {number}.")
        account_id = raw[mapping['account_id']]
        require(type(account_id) in {str, int} and str(account_id).strip(), f"Missing account ID on row {number}.")
        due, credit = (minor(raw[mapping[k]], data['minor_unit_digits']) for k in ('due', 'credit'))
        require(due >= 0 and credit >= 0, f"Due and credit must be separate nonnegative values on row {number}.")
        item = {"account_id": str(account_id).strip(), "due_minor": due, "credit_minor": credit,
                "net_minor": due-credit, "evidence": {"file_id": file_id, "record_number": number}}
        if mapping.get('customer_id'):
            value = raw.get(mapping['customer_id'])
            require(type(value) in {str, int} and str(value).strip(), f"Missing mapped customer ID on row {number}.")
            item['source_customer_id'] = str(value).strip()
        if mapping.get('late_fees'):
            require(mapping['late_fees'] in raw, f"Missing late fee column on row {number}.")
            fee = minor(raw[mapping['late_fees']], data['minor_unit_digits'])
            require(0 <= fee <= due, f"Invalid late fee component on row {number}.")
            item['late_fees_minor'] = fee
        accounts.append(item)
    snapshot = {"schema_version": VERSION, **scope(data), "coverage_complete": True,
                "expected_accounts": data['expected_accounts'], "captured_at": now(),
                "evidence": {"file_id": file_id, "sha256": entry['sha256'], "mapping": mapping},
                "accounts": accounts}
    check_snapshot(snapshot)
    target = safe_path(package, 'normalized/source-balances.json')
    write_json(target, snapshot)
    data['source_balance_snapshot'] = {"path": 'normalized/source-balances.json',
                                       "sha256": digest(target.read_bytes())}
    write_json(Path(package) / 'manifest.json', data)
    return {"status": "normalized", "accounts": len(accounts)}


def check_snapshot(value):
    require(isinstance(value, dict) and value.get('schema_version') == VERSION, "Unsupported balance snapshot.")
    require(value.get('coverage_complete') is True, "Balance coverage must be complete.")
    require(type(value.get('expected_accounts')) is int and value['expected_accounts'] >= 0,
            "Snapshot needs an independently established account count.")
    for key in ('tenant_id', 'source_instance_key', 'currency', 'cutoff_at'):
        require(isinstance(value.get(key), str) and value[key].strip(), "Snapshot scope is missing.")
    require(bool(re.fullmatch(r'[A-Z]{3}', value['currency'])), "Invalid snapshot currency.")
    require(type(value.get('minor_unit_digits')) is int and 0 <= value['minor_unit_digits'] <= 4,
            "Invalid snapshot currency precision.")
    require(timestamp(value['cutoff_at']) == value['cutoff_at'], "Snapshot cutoff is not canonical.")
    require(bool(value.get('evidence')), "Snapshot must identify its source evidence.")
    rows = value.get('accounts')
    require(isinstance(rows, list) and len(rows) == value['expected_accounts'], "Snapshot account count differs from its control.")
    ids = set()
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get('account_id'), str) and row['account_id'].strip(), "Missing account ID.")
        require(row['account_id'] not in ids, "Duplicate account identity; no automatic merge.")
        ids.add(row['account_id'])
        if 'source_customer_ids' in row:
            require(isinstance(row['source_customer_ids'], list) and all(isinstance(cid, str) and cid.strip()
                    for cid in row['source_customer_ids']), "Source customer identities must be a list of nonempty strings.")
        require(not row.get('unresolved_balance'), "Target has an unresolved balance; cannot declare exact parity.")
        for key in ('due_minor', 'credit_minor', 'net_minor'):
            require(type(row.get(key)) is int, "Balance values must be integer minor units.")
        require(row['due_minor'] >= 0 and row['credit_minor'] >= 0, "Due and credit must be nonnegative.")
        require(row['net_minor'] == row['due_minor']-row['credit_minor'], "Net balance is inconsistent.")
        if 'late_fees_minor' in row:
            require(type(row['late_fees_minor']) is int and 0 <= row['late_fees_minor'] <= row['due_minor'],
                    "Invalid fee component.")
    return value


def validate(package, require_balances=True):
    data = manifest(package)
    file_ids, paths = set(), set()
    for entry in data['files']:
        require(isinstance(entry, dict) and isinstance(entry.get('id'), str), "Invalid capture entry.")
        require(entry['id'] not in file_ids and entry.get('path') not in paths, "Duplicate captured file entry.")
        file_ids.add(entry['id']); paths.add(entry.get('path'))
        source = safe_path(package, entry.get('path', ''))
        content = read_bytes(source)
        require(len(content) == entry.get('size_bytes') and digest(content) == entry.get('sha256'),
                "Captured file changed or is incomplete; recapture rather than accepting stale evidence.")
        parsed = records(source)
        require((len(parsed) if parsed is not None else None) == entry.get('record_count'), "Captured record count changed.")
    balances = data.get('source_balance_snapshot')
    if require_balances:
        require(isinstance(balances, dict), "Normalize a complete source account balance report first.")
    if balances:
        source = safe_path(package, balances['path'])
        require(digest(read_bytes(source)) == balances['sha256'], "Normalized source balance evidence changed.")
        snapshot = check_snapshot(load_json(source))
        require(scope(snapshot) == scope(data) and snapshot['expected_accounts'] == data['expected_accounts'],
                "Balance snapshot scope/count differs from the package.")
        evidence = snapshot['evidence']
        entry = next((f for f in data['files'] if f['id'] == evidence.get('file_id')), None)
        require(entry is not None and entry['kind'] == 'account_balances' and entry['coverage_complete'] is True
                and entry['sha256'] == evidence.get('sha256'), "Balance snapshot has no complete captured source control.")
    return data


def reconcile(package, target, crosswalk=None):
    data = validate(package)
    source = check_snapshot(load_json(safe_path(package, data['source_balance_snapshot']['path'])))
    target = check_snapshot(target)
    require(scope(source) == scope(target), "Target tenant, instance, cutoff, currency or precision differs from source.")
    src = {r['account_id']: r for r in source['accounts']}
    dst = {r['account_id']: r for r in target['accounts']}
    if crosswalk is None:
        # Auto-match ONLY explicit imported-source customer identities, never names/amounts.
        by_customer = {}
        for row in target['accounts']:
            for cid in row.get('source_customer_ids', []):
                require(isinstance(cid, str) and cid not in by_customer, "Ambiguous target source-customer mapping.")
                by_customer[cid] = row['account_id']
        links = {sid: by_customer.get(row.get('source_customer_id')) for sid, row in src.items()}
    else:
        require(isinstance(crosswalk, list), "Crosswalk must be an array of source/target account IDs.")
        links = {}
        for row in crosswalk:
            require(isinstance(row, dict) and isinstance(row.get('source_account_id'), str)
                    and isinstance(row.get('target_account_id'), str), "Invalid crosswalk row.")
            sid = row['source_account_id']
            require(sid in src and sid not in links, "Crosswalk has unknown or duplicate source account.")
            links[sid] = row['target_account_id']
    assigned = [value for value in links.values() if value is not None]
    require(len(assigned) == len(set(assigned)), "Multiple source accounts map to the same target account.")
    rows, exceptions = [], []
    for sid, original in src.items():
        tid = links.get(sid)
        actual = dst.get(tid)
        issues = []
        differences = {}
        if actual is None:
            issues.append('missing_or_ambiguous_account_mapping')
        else:
            for field in ('due_minor', 'credit_minor', 'net_minor', 'late_fees_minor'):
                if field == 'late_fees_minor' and field not in original and field not in actual:
                    continue
                if field not in original or field not in actual:
                    issues.append('missing_component:'+field)
                else:
                    differences[field] = actual[field]-original[field]
                    if differences[field] != 0:
                        issues.append('balance_difference:'+field)
        row = {'source_account_id': sid, 'target_account_id': tid, 'source': original,
               'target': actual, 'differences': differences, 'status': 'exception' if issues else 'passed', 'reasons': issues}
        rows.append(row)
        if issues:
            exceptions.append(row)
    extra = sorted(set(dst)-set(assigned))
    for tid in extra:
        exceptions.append({'target_account_id': tid, 'status': 'exception', 'reasons': ['unexpected_target_account']})
    totals = {side: {field: sum(row[field] for row in values.values())
                     for field in ('due_minor', 'credit_minor', 'net_minor')}
              for side, values in (('source', src), ('target', dst))}
    return {'schema_version': VERSION, 'migration_id': data['migration_id'], **scope(data),
            'source_manifest_sha256': digest((Path(package)/'manifest.json').read_bytes()),
            'target_snapshot_sha256': digest(json.dumps(target, sort_keys=True, separators=(',', ':')).encode()),
            'created_at': now(), 'status': 'blocked' if exceptions else 'passed',
            'balance_tolerance_minor_units': 0, 'passed_accounts': sum(r['status']=='passed' for r in rows),
            'source_accounts': len(src), 'target_accounts': len(dst), 'totals': totals,
            'accounts': rows, 'exceptions': exceptions}


def stage(package, output):
    """Create a NEW preservation archive, never a POS operational database."""
    data = validate(package)
    private_output(output)
    output = Path(output)
    require(not output.exists() and not output.is_symlink(), "Staging output must be a new file.")
    require(not output.resolve().is_relative_to(Path(package).resolve()), "Staging archive must be outside its source package.")
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.floranext-stage-', dir=output.parent)
    os.close(fd)
    temp = Path(name)
    try:
        with closing(sqlite3.connect(temp)) as db:
            db.executescript('''CREATE TABLE migration_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE source_files (id TEXT PRIMARY KEY, kind TEXT, path TEXT, sha256 TEXT, bytes BLOB);
                CREATE TABLE source_records (file_id TEXT, row_number INTEGER, kind TEXT, original_json TEXT,
                    PRIMARY KEY(file_id,row_number));
                CREATE TABLE opening_balance_evidence (source_account_id TEXT PRIMARY KEY, record_json TEXT);''')
            db.execute('INSERT INTO migration_meta VALUES (?,?)', ('archive_kind', 'floranext_preservation_not_pos_database'))
            db.execute('INSERT INTO migration_meta VALUES (?,?)', ('manifest', json.dumps(data)))
            for item in data['files']:
                source = safe_path(package, item['path'])
                content = read_bytes(source)
                require(digest(content) == item['sha256'], "Capture changed during staging.")
                db.execute('INSERT INTO source_files VALUES (?,?,?,?,?)',
                           (item['id'], item['kind'], item['path'], item['sha256'], content))
                for i, row in enumerate(records(source) or [], 1):
                    db.execute('INSERT INTO source_records VALUES (?,?,?,?)',
                               (item['id'], i, item['kind'], json.dumps(row, ensure_ascii=False)))
            snap = load_json(safe_path(package, data['source_balance_snapshot']['path']))
            for row in snap['accounts']:
                db.execute('INSERT INTO opening_balance_evidence VALUES (?,?)', (row['account_id'], json.dumps(row)))
            db.commit()
            require(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', "Staging integrity check failed.")
        # Hard-link publication is atomic and refuses an existing target, even after a race.
        os.link(temp, output)
    finally:
        temp.unlink(missing_ok=True)
    return {'status': 'staged', 'archive_kind': 'preservation_not_operational_pos', 'files': len(data['files'])}


def export_pos(package, database, confirmed_currency=None):
    """Read the POS's actual ledger on a consistent read-only SQLite transaction."""
    data = validate(package)
    require(data['minor_unit_digits'] == 2, 'This POS balance adapter supports two-decimal currencies only.')
    require(confirmed_currency == data['currency'], 'Explicitly confirm the target business currency; never infer it from source labels.')
    repo = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(repo))
    from app import financials, receivables, customer_accounts
    database = Path(database).resolve(strict=True)
    require(not any(Path(str(database)+suffix).exists() for suffix in ('-wal', '-journal')),
            'Use a frozen standalone SQLite backup without WAL or journal sidecars.')
    before_hash = file_digest(database)
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        ledger = financials.OrderLedger(db)
        currencies = {str(row[0]).upper() for row in db.execute("SELECT DISTINCT currency FROM orders WHERE currency IS NOT NULL AND trim(currency)<>''")}
        require(not currencies or currencies == {confirmed_currency}, 'Stored POS order currencies differ from the confirmed currency.')
        report = receivables.Receivables(db, ledger)
        source_ids = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='imported_customer_ids'").fetchone():
            for source_id, target_id in db.execute('SELECT source_id,customer_id FROM imported_customer_ids'):
                primary = report.accounts.aliases.get(target_id, target_id)
                source_ids.setdefault(customer_accounts.account_key(primary), []).append(str(source_id))
        accounts = []
        linked = set(report.accounts.order_accounts)
        # Unlinked financial invoices cannot disappear from the balance denominator.
        require(all(eid in linked for eid, row in ledger.entries.items()
                    if row['included'] and row['house'] and row['kind']=='Invoice'),
                'POS contains unlinked account invoices; resolve identity before reconciliation.')
        for key, profile in report.accounts.profiles.items():
            invoices = list(report.account_invoices(key))
            require(all(row['open_balance'] is not None and not row['review_reason'] for row in invoices),
                    'POS contains unresolved receivable balances; do not assume missing amounts are zero.')
            total = report.account_totals(key, [row for row in invoices if row['open_balance']])
            due = total['open_balance']
            # Same signed-entry/alias sum as store_credit.balance, without importing
            # its staff/auth write dependencies into this read-only offline tool.
            credit = 0
            customer_id = profile.get('customer_id')
            if customer_id is not None and db.execute("SELECT 1 FROM sqlite_master WHERE name='store_credit_entries'").fetchone():
                ids = [customer_id, *(alias for alias, primary in report.accounts.aliases.items() if primary == customer_id)]
                credit = db.execute('SELECT coalesce(sum(cents),0) FROM store_credit_entries '
                                    'WHERE customer_id IN (SELECT value FROM json_each(?))',
                                    (json.dumps(ids),)).fetchone()[0]
            require(due >= 0 and credit >= 0, 'Negative operational balance needs explicit credit reconciliation.')
            accounts.append({'account_id': key, 'source_customer_ids': source_ids.get(key, []),
                             'due_minor': due, 'credit_minor': credit, 'net_minor': due-credit,
                             'late_fees_minor': total['late_fees']})
    require(file_digest(database) == before_hash, 'Frozen database changed during export; repeat from a new backup.')
    result = {'schema_version': VERSION, **scope(data), 'coverage_complete': True,
              'expected_accounts': len(accounts), 'captured_at': now(),
              'evidence': {'adapter': 'Flower Shop POS Receivables/OrderLedger/store_credit',
                           'basis': 'operator_attested_frozen_cutoff_copy',
                           'confirmed_currency': confirmed_currency,
                           'database_sha256': before_hash}, 'accounts': accounts}
    return check_snapshot(result)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in ('import-plan', 'apply', 'verify', 'status', 'rollback', 'acquire'):
        from operational import main as operational_main
        return operational_main(argv)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    init = sub.add_parser('init', help='Create a private run package outside the repository')
    init.add_argument('package', type=Path)
    for name in ('tenant', 'instance', 'currency', 'cutoff', 'business-timezone'):
        init.add_argument('--'+name, required=True)
    init.add_argument('--minor-unit-digits', type=int, required=True)
    init.add_argument('--expected-accounts', type=int, required=True)
    add = sub.add_parser('capture', help='Preserve a supported export without dropping fields')
    add.add_argument('package', type=Path); add.add_argument('file', type=Path)
    add.add_argument('--kind', required=True); add.add_argument('--complete', action='store_true')
    bal = sub.add_parser('balances', help='Normalize authoritative source balance controls')
    bal.add_argument('package', type=Path); bal.add_argument('--file-id', required=True)
    bal.add_argument('--mapping', type=Path, required=True)
    for name in ('validate', 'stage', 'reconcile', 'export-pos-balances'):
        cmd = sub.add_parser(name)
        cmd.add_argument('package', type=Path)
        if name != 'validate': cmd.add_argument('--output', type=Path, required=True)
        if name == 'reconcile':
            cmd.add_argument('--target', type=Path, required=True)
            cmd.add_argument('--crosswalk', type=Path)
        if name == 'export-pos-balances':
            cmd.add_argument('--database', type=Path, required=True)
            cmd.add_argument('--confirm-frozen-cutoff-copy', action='store_true', required=True)
            cmd.add_argument('--confirm-target-currency', required=True)
    args = parser.parse_args(argv)
    previous_mask = os.umask(0o077)
    try:
        if getattr(args, 'output', None) is not None:
            private_output(args.output)
        if args.command == 'init':
            result = initialize(args.package, args.tenant, args.instance, args.currency, args.minor_unit_digits,
                                args.cutoff, args.expected_accounts, args.business_timezone)
        elif args.command == 'capture': result = capture(args.package, args.file, args.kind, args.complete)
        elif args.command == 'balances': result = normalize_balances(args.package, args.file_id, load_json(args.mapping))
        elif args.command == 'validate':
            data = validate(args.package)
            result = {'status': 'valid_source_package', 'files': len(data['files']), 'target_parity': 'not_checked'}
        elif args.command == 'stage': result = stage(args.package, args.output)
        elif args.command == 'reconcile':
            result = reconcile(args.package, load_json(args.target), load_json(args.crosswalk) if args.crosswalk else None)
            write_json(args.output, result, exclusive=True)
        else:
            result = export_pos(args.package, args.database, args.confirm_target_currency)
            write_json(args.output, result, exclusive=True)
        print(json.dumps({key: value for key, value in result.items() if key not in {'accounts','exceptions','evidence'}}, indent=2))
        return 2 if result.get('status') == 'blocked' else 0
    except MigrationError as exc:
        print(f'Migration stopped: {exc}', file=sys.stderr)
        return 1
    except (OSError, UnicodeError, csv.Error, sqlite3.Error, json.JSONDecodeError, ValueError, KeyError, TypeError):
        # No raw values, file contents or customer identifiers in terminal error output.
        print('Migration command stopped. Input, identity, coverage, policy or integrity validation failed. '
              'Check the documented contract and rerun against private files; no production changes were made.', file=sys.stderr)
        return 1
    finally:
        os.umask(previous_mask)


if __name__ == '__main__':
    raise SystemExit(main())
