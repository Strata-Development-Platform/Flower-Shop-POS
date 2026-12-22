"""Selectable POS data backups. Archives contain data, never executable SQL."""
import base64
from contextlib import closing
from datetime import datetime, timezone
import gzip
import io
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

if __package__:
    from . import backup_schema, order_numbers, proposal_images, shop_branding, staff, statement_email, storefront, cardpointe_sandbox_cleanup, gateway_attempts
else:
    import backup_schema
    import order_numbers
    import proposal_images
    import shop_branding
    import staff
    import statement_email
    import storefront
    import cardpointe_sandbox_cleanup
    import gateway_attempts


CATEGORIES = {
    "records": ("Business and staff records",
                "Orders, customers, payments, reports, deliveries, events, gift cards, timekeeping, locations and archived prints.",
                """staff_accounts locations registers staff_locations staff_display_preferences customers cardpointe_test_accounts
                addresses orders cardpointe_test_account_orders order_items notes payments billing_invoices vendors vendor_invoices audit_log seq order_versions late_fee_assessments late_fee_import_waivers
                report_daily_sales report_sales report_sales_tax search checkout_requests order_intake_drafts gateway_payment_attempts gateway_checkout_history gateway_checkout_resolutions gateway_card_display clover_card_display imported_order_cards stripe_test_terminal_intents stripe_test_reader_actions stripe_test_terminal_cancellations gateway_reversals gateway_refund_intents gateway_collection_refund_intents gateway_collection_void_batches gateway_recovery_drafts cardpointe_pos_checkouts order_card_corrections receipt_dispatches quick_ticket_entries
                invoice_collections invoice_adjustments invoice_tax_reviews order_edit_balances account_collection_requests
                collection_receipts store_credit_entries checkout_refunds refunded_order_removals order_removal_requests order_removal_returns order_reversals customer_account_links customer_order_links customer_merge_history customer_contact_versions receivable_reviews
                imported_payment_activity imported_payment_snapshot payment_detail_repairs imported_late_fees imported_late_fee_snapshot
                imported_order_ids imported_customer_ids deleted_imported_orders order_acknowledgments standing_orders order_taker_preferences
                order_designers pos_users proposals proposal_sections proposal_items proposal_item_recipes proposal_images proposal_payments
                proposal_contracts dispatch_windows dispatch_settings dispatch_routes dispatch_items dispatch_attempts dispatch_notices delivery_assignments delivery_log_proof delivery_log_paper_stops delivery_log_paper delivery_log_delivery_locations delivery_log_report_removals fsn_orders fsn_settlements fsn_order_references fsn_product_images fsn_inbox_images
                wire_out_orders statement_email_requests payment_requests request_payments gift_cards gift_card_redemptions gift_card_issues storefront_sources storefront_reviews storefront_review_optouts storefront_inquiries storefront_history storefront_requests web_order_decisions web_order_product_photos storefront_payment_sessions stripe_test_storefront_sessions
                time_schedules time_profiles time_profile_terms time_rates time_jobs time_cards time_punch_locations time_breaks
                time_corrections time_periods time_exports time_history time_break_policy
                payroll_settings payroll_workers payroll_runs payroll_lines payroll_events payroll_exports""".split()),
    "catalog": ("Catalog and shortcuts", "Products, saved addresses, messages and product shortcuts.",
                "catalog inventory_reservations inventory_reservation_lines inventory_consumed_items shortcut_addresses shortcut_messages shortcut_products".split()),
    "settings": ("Shop settings", "Checkout and delivery defaults, FSN tokens, payment types and terminal printer profiles.",
                 "settings late_fee_policy payment_types terminal_print_profiles delivery_charge_zip delivery_charge_distance fsn_tokens".split()),
    "branding": ("Branding and templates", "Shop logo, contact details, ticket layout, proposal templates, flowers and supplies, and custom archive CSS.",
                 "shop_print_logo proposal_templates proposal_components".split()),
    "galleries": ("Galleries and images", "Gallery descriptions, ordering and image files.",
                  "galleries gallery_images".split()),
    "reference": ("Website and reference content", "Website drafts, published pages and photos, campaigns, feedback and reporting categories.",
                   "cms_pages email_campaigns feedback_messages reporting_categories storefront_photos storefront".split()),
}
LABELS = {key: (label, description) for key, (label, description, _) in CATEGORIES.items()}
BRANDING_KEYS = set(shop_branding.SETTINGS) | {
    "ticket_offset_x_mm", "ticket_offset_y_mm", "ticket_logo_height_mm", "ticket_shop_font", "ticket_shop_size",
    "ticket_ack_font", "ticket_ack_size", "ticket_message_font", "ticket_message_size",
}
PROTECTED_SETTINGS = {"access_mode"}
ACCOUNT_COLUMNS = ["id", "username", "name"]
STAFF_REFERENCES = {
    "cardpointe_test_accounts": {"created_by"},
    "order_removal_requests": {"operator_id", "admin_id"},
    "store_credit_entries": {"staff_id"}, "late_fee_assessments": {"waived_by"}, "late_fee_import_waivers": {"staff_id"},
    "time_profile_terms": ("worker",), "time_rates": ("worker",), "time_jobs": ("worker",),
    "time_cards": ("worker",), "time_corrections": ("worker", "reviewed_by"),
    "time_exports": ("actor",), "time_history": ("actor",),
}
ARCHIVE_FILE = re.compile(r"-?[0-9]{1,20}-(?:invoice|workorder|ticket)\.html\.gz")
MANIFEST = "manifest.json"
FORMAT = "flower-shop-pos-backup-v1"
MAX_UPLOAD = 1024**3
MAX_EXPANDED = 4 * MAX_UPLOAD
MAX_ENTRIES = 100_000
MAX_ROW = 24 * 1024**2
MAX_FILE = 16 * 1024**2


class BackupError(ValueError):
    pass


def select(values):
    if not values or len(values) > len(CATEGORIES) or any(key not in CATEGORIES for key in values):
        raise BackupError("Choose one or more backup categories.")
    return tuple(key for key in CATEGORIES if key in values)


def tables_for(category):
    tables = CATEGORIES[category][2]
    return [*tables, "branding_settings"] if category == "branding" else tables


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def table_name(entry):
    return "settings" if entry == "branding_settings" else entry


def table_columns(db, table):
    if table == "staff_accounts":
        return ACCOUNT_COLUMNS
    columns = [row[1] for row in db.execute(f"PRAGMA table_info({quoted(table)})")]
    if table == "pos_users":
        columns = [column for column in columns if column != "timeclock_pincode"]
    return ["rowid", *columns] if table == "search" and columns else columns


def settings_clause(entry):
    if table_name(entry) != "settings":
        return "", ()
    keys = sorted(BRANDING_KEYS | (PROTECTED_SETTINGS if entry == "settings" else set()))
    operator = "NOT IN" if entry == "settings" else "IN"
    return f" WHERE key {operator} ({','.join('?' for _ in keys)})", keys


def encode(value):
    if isinstance(value, bytes):
        return {"bytes": base64.b64encode(value).decode("ascii")}
    return value


def decode(value):
    if isinstance(value, dict) and set(value) == {"bytes"}:
        return base64.b64decode(value["bytes"], validate=True)
    if value is None or type(value) in (str, int, float):
        return value
    raise BackupError("The backup contains an invalid database field.")


def read_file(path, root, size_limit):
    path = Path(path)
    if not path.resolve().is_relative_to(Path(root).resolve()) or path.is_symlink() or not path.is_file():
        raise BackupError("A referenced customization file is unavailable or outside the shop data directory.")
    with path.open("rb") as file:
        data = file.read(size_limit + 1)
    if len(data) > size_limit:
        raise BackupError("A customization file is larger than the backup supports.")
    return data


def managed_originals(db):
    return db.execute("SELECT 1 FROM meta WHERE k='backup_originals'").fetchone() is not None


def ensure_print_storage(db):
    db.execute("""CREATE TABLE IF NOT EXISTS backup_print_files (
        kind TEXT NOT NULL, name TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY(kind,name))""")


def stored_print_file(db, kind, name, *, exists=False):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='backup_print_files'").fetchone():
        return None
    column = "1" if exists else "data"
    row = db.execute(f"SELECT {column} FROM backup_print_files WHERE kind=? AND name=?", (kind, name)).fetchone()
    return row[0] if row else None


def original_files(db, root):
    mapped = bool(table_columns(db, "imported_order_ids"))
    join = "LEFT JOIN imported_order_ids i ON i.entity_id=o.entity_id" if mapped else ""
    key = "coalesce(i.source_id,o.entity_id)" if mapped else "o.entity_id"
    ids = {str(row[0]) for row in db.execute(f"SELECT {key} FROM orders o {join} WHERE o.source IS NOT 'clone'")}
    if managed_originals(db):
        for name, data in db.execute("SELECT name,data FROM backup_print_files WHERE kind='original'"):
            if ARCHIVE_FILE.fullmatch(name) and name.rsplit("-", 1)[0] in ids:
                yield name, data
    elif root.is_dir():
        for path in root.iterdir():
            if ARCHIVE_FILE.fullmatch(path.name) and path.name.rsplit("-", 1)[0] in ids:
                yield path.name, read_file(path, root, MAX_FILE)


def backed_up_row(db, row, table, columns, gallery_root, sample_assets):
    row = list(row)
    if table == "gallery_images":
        path, data = columns.index("path"), columns.index("backup_data")
        if row[data] is None:
            original = Path(row[path] or "")
            root = sample_assets if original.resolve().is_relative_to(sample_assets.resolve()) else gallery_root
            row[data] = read_file(original, root, proposal_images.MAX_IMAGE_BYTES)
        row[path] = ""
    if table == "statement_email_requests":
        result = columns.index("result")
        if row[result] is not None:
            key = row[columns.index("request_key")]
            # Capture the outcomes, without copying queued message bodies or worker leases.
            row[result] = json.dumps(statement_email.batch_result(db, key, row[result], backup=True))
    return json.dumps([encode(value) for value in row], ensure_ascii=True, allow_nan=False).encode() + b"\n"


def create(db, destination, categories, gallery_root, sample_assets, print_root, css_path):
    manifest = {"format": FORMAT, "created_at": datetime.now(timezone.utc).isoformat(), "categories": {}}
    expanded = 0
    db.execute("BEGIN")
    with ZipFile(destination, "w", compression=ZIP_DEFLATED, compresslevel=4) as archive:
        for category in categories:
            section = {"tables": {}, "files": []}
            manifest["categories"][category] = section
            for entry in tables_for(category):
                table = table_name(entry)
                columns = table_columns(db, table)
                if not columns:
                    continue
                clause, params = settings_clause(entry)
                if entry == "staff_locations":
                    clause, params = " WHERE substr(grant_name,1,8)<>'payroll_'", ()
                projection = ",".join(map(quoted, columns))
                rows = 0
                with archive.open(f"data/{entry}.jsonl", "w", force_zip64=True) as member:
                    for row in db.execute(f"SELECT {projection} FROM {quoted(table)}{clause}", params):
                        encoded = backed_up_row(db, row, table, columns, gallery_root, sample_assets)
                        expanded += len(encoded)
                        if len(encoded) > MAX_ROW or expanded > MAX_EXPANDED:
                            raise BackupError("This selection is too large. Back up fewer categories at a time.")
                        member.write(encoded)
                        rows += 1
                section["tables"][entry] = {"columns": columns, "rows": rows}
            if category == "records":
                for name, data in original_files(db, print_root):
                    member = f"original/{name}"
                    expanded += len(data)
                    if expanded > MAX_EXPANDED or len(section["files"]) > MAX_ENTRIES - 100:
                        raise BackupError("The original print archive is too large for this backup.")
                    archive.writestr(member, data)
                    section["files"].append(member)
            if category == "branding":
                css = stored_print_file(db, "css", "layout")
                if css is None and css_path.exists():
                    css = read_file(css_path, css_path.parent, MAX_FILE)
                if css is not None:
                    archive.writestr("branding/archived-print.css", css)
                    section["files"].append("branding/archived-print.css")
        archive.writestr(MANIFEST, json.dumps(manifest))
    if destination.stat().st_size > MAX_UPLOAD:
        raise BackupError("This selection exceeds the 1 GiB backup limit. Back up fewer categories at a time.")


def read_manifest(archive):
    entries = archive.infolist()
    sizes = {entry.filename: entry.file_size for entry in entries}
    if (len(sizes) != len(entries) or len(sizes) > MAX_ENTRIES or sum(sizes.values()) > MAX_EXPANDED
            or not 0 < sizes.get(MANIFEST, 0) <= 16 * 1024**2):
        raise BackupError("The backup is incomplete or exceeds the size limits.")
    manifest = json.loads(archive.read(MANIFEST))
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError("This is not a supported Flower Shop POS backup.")
    categories = manifest.get("categories")
    if not isinstance(categories, dict):
        raise BackupError("The backup does not contain a category list.")
    select(list(categories))
    datetime.fromisoformat(manifest["created_at"])
    expected = {MANIFEST}
    for category, section in categories.items():
        if (not isinstance(section, dict) or set(section) != {"tables", "files"}
                or not isinstance(section["tables"], dict) or not isinstance(section["files"], list)):
            raise BackupError("The backup contains an invalid category.")
        required = set(tables_for(category)).difference(backup_schema.OPTIONAL)
        if not required.issubset(section["tables"]):
            raise BackupError("The backup is missing required tables for a selected category.")
        for entry, details in section["tables"].items():
            if entry not in tables_for(category) or not isinstance(details, dict) or set(details) != {"columns", "rows"}:
                raise BackupError("The backup contains an unsupported table.")
            columns, rows = details["columns"], details["rows"]
            if (type(rows) is not int or rows < 0 or not isinstance(columns, list) or not columns
                    or len(columns) > 256 or any(not isinstance(col, str) or len(col) > 128 for col in columns)
                    or len(set(columns)) != len(columns)):
                raise BackupError("The backup contains invalid table metadata.")
            expected.add(f"data/{entry}.jsonl")
        for name in section["files"]:
            correct = isinstance(name, str) and (
                category == "records" and name.startswith("original/") and ARCHIVE_FILE.fullmatch(name[9:])
                or category == "branding" and name == "branding/archived-print.css")
            if not correct or name in expected or sizes.get(name, MAX_FILE + 1) > MAX_FILE:
                raise BackupError("The backup contains an invalid customization file.")
            expected.add(name)
    if expected != sizes.keys():
        raise BackupError("The backup is missing files or contains unexpected files.")
    return manifest


def preview(manifest):
    return {"created_at": manifest["created_at"], "categories": [
        {"id": key, "label": LABELS[key][0], "description": LABELS[key][1],
         "tables": len(section["tables"]), "files": len(section["files"])}
        for key, section in manifest["categories"].items()
    ]}


def rows_from(archive, entry, details):
    count = 0
    with archive.open(f"data/{entry}.jsonl") as member:
        while line := member.readline(MAX_ROW + 1):
            if len(line) > MAX_ROW or count >= details["rows"]:
                raise BackupError("A backup table exceeds its declared limits.")
            row = json.loads(line)
            if not isinstance(row, list) or len(row) != len(details["columns"]):
                raise BackupError("The backup contains an invalid database row.")
            count += 1
            yield [decode(value) for value in row]
    if count != details["rows"]:
        raise BackupError("A backup table has missing rows.")


def restore_accounts(db, archive, details):
    ids = {}
    matched = set()
    if details["columns"] != ACCOUNT_COLUMNS:
        raise BackupError("The backup has unsupported staff fields.")
    for old_id, username, name in rows_from(archive, "staff_accounts", details):
        username, name = staff.validate_identity(username, name)
        existing = db.execute("SELECT id FROM staff_accounts WHERE username=?", (username,)).fetchone()
        if existing is None and staff.login_identifier_taken(db, username, None):
            raise BackupError("A username in the backup is already used as a login email on this POS.")
        local_id = existing[0] if existing else db.execute(
            "INSERT INTO staff_accounts(username,name,password_hash,active,must_change_password) VALUES (?,?,'disabled',0,1)",
            (username, name)).lastrowid
        if type(old_id) is not int or old_id <= 0 or old_id in ids or local_id in matched:
            raise BackupError("The backup has duplicate or invalid staff identifiers.")
        matched.add(local_id)
        ids[old_id] = local_id
    return ids


def restore_rows(db, archive, entry, details, staff_ids):
    table = table_name(entry)
    input_columns = details["columns"]
    # Older product backups included reference PINs. Accept their schema and discard the PINs.
    columns = [column for column in input_columns if table != "pos_users" or column != "timeclock_pincode"]
    expected = table_columns(db, table)
    # These additions have safe unknown defaults. Never synthesize phone labels,
    # cash received, or the gateway identity of an older website quote.
    additions = {
        'gateway_card_display': {'brand'},
        'clover_card_display': {'brand'},
        'catalog': {'recipe'},
        'order_items': {'recipe'},
        'customers': {'phone_home', 'phone_cell', 'attention', 'billing_custom', 'tax_exempt', 'tax_exempt_id'},
        'orders': {'sender_phone_home', 'sender_phone_cell', 'tax_exempt_id'},
        'payments': {'cash_received_cents', 'cash_tender_cents', 'cash_change_cents'},
        'proposal_payments': {'cash_received_cents', 'cash_tender_cents', 'cash_change_cents'},
        'wire_out_orders': {'house_send_approval', 'recovery_hold', 'cancellation_verification'},
        'standing_orders': {'anchor_day', 'schedule_config', 'schedule_activity'},
        'storefront_payment_sessions': {'gateway_site', 'gateway_merchant'},
    }
    compatible = set(columns) <= set(expected) and set(expected) - set(columns) <= additions.get(table, set())
    if not compatible:
        # Early archive imports had a reference-only gift-card table. An empty
        # one has no financial data to migrate; validate the member rather than
        # blocking an otherwise compatible records backup. Nonempty legacy
        # cards still require an explicit migration, never invented balances.
        if (table == "gift_cards" and details["rows"] == 0
                and set(columns) == {"id", "name", "description", "status", "created_at"}):
            list(rows_from(archive, entry, details))
            return 0
        raise BackupError(f"The {table.replace('_', ' ')} table differs from this POS version.")
    names = ",".join(map(quoted, columns))
    params = ",".join("?" for _ in columns)
    linked = set(STAFF_REFERENCES.get(table, ()))
    linked.update(row[3] for row in db.execute(f"PRAGMA foreign_key_list({quoted(table)})") if row[2] == "staff_accounts")
    indexes = [columns.index(col) for col in linked]
    positions = [input_columns.index(column) for column in columns]
    email_needs_review = 0
    for values in rows_from(archive, entry, details):
        row = [values[index] for index in positions]
        if table == "staff_locations" and row[columns.index("grant_name")] in staff.PAYROLL_PERMISSIONS:
            continue
        if table == "payroll_runs":
            index = columns.index("snapshot")
            snapshot = json.loads(row[index])
            for worker in snapshot.get("workers", ()):
                worker["worker"] = staff_ids[worker["worker"]]
                for line in worker["lines"]:
                    line["worker"] = staff_ids[line["worker"]]
                    line["actor"] = staff_ids[line["actor"]]
            row[index] = json.dumps(snapshot, sort_keys=True)
        for index in indexes:
            value = row[index]
            if value is not None:
                if value not in staff_ids:
                    raise BackupError("A restored record identifies a staff member missing from the backup.")
                row[index] = staff_ids[value]
        if table == "settings":
            key = row[columns.index("key")]
            if key in PROTECTED_SETTINGS or (key in BRANDING_KEYS) != (entry == "branding_settings"):
                raise BackupError("The backup includes settings outside the selected category.")
        if table == "gallery_images":
            row[columns.index("path")] = ""
            index = columns.index("backup_data")
            if not isinstance(row[index], bytes):
                raise BackupError("A gallery image is missing its file.")
            _, row[index] = proposal_images.clean_image(base64.b64encode(row[index]).decode("ascii"))
        if table == "shop_print_logo":
            data = row[columns.index("data")]
            if not isinstance(data, bytes) or len(data) > shop_branding.LOGO_MAX_BYTES:
                raise BackupError("The backup contains an invalid shop logo.")
            row[columns.index("mime")] = shop_branding.logo_type(data)
        if table == "statement_email_requests":
            index = columns.index("result")
            if row[index] is not None:
                result = json.loads(row[index])
                if not isinstance(result, dict) or any(
                    not isinstance(result.get(field, []), list) or
                    any(not isinstance(key, str) for key in result.get(field, []))
                    for field in ("queued", "held", "sent", "uncertain", "failed", "skipped", "not_attempted")
                ):
                    raise BackupError("The backup contains invalid email batch outcomes.")
                if result.get("queued"):
                    result["held"] = list(dict.fromkeys(result.get("held", []) + result["queued"]))
                    result["queued"] = []
                if result.get("held") or result.get("uncertain"):
                    result["issue"] = ("Email delivery needs review after restoring a backup. "
                                       "Verify delivery before previewing and sending again.")
                    email_needs_review += len(result.get("held", [])) + len(result.get("uncertain", []))
                row[index] = json.dumps(result)
        db.execute(f"INSERT INTO {quoted(table)} ({names}) VALUES ({params})", row)
    return email_needs_review


def restore_files(db, archive, manifest, categories):
    if {"records", "branding"}.intersection(categories):
        ensure_print_storage(db)
    if "records" in categories:
        db.execute("DELETE FROM backup_print_files WHERE kind='original'")
        db.execute("INSERT OR IGNORE INTO meta(k,v) VALUES ('backup_originals','1')")
        for member in manifest["categories"]["records"]["files"]:
            data = archive.read(member)
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as archived:
                if len(archived.read(8 * 1024**2 + 1)) > 8 * 1024**2:
                    raise BackupError("An original print exceeds the print viewer's size limit.")
            db.execute("INSERT INTO backup_print_files VALUES ('original',?,?)", (member[9:], data))
    if "branding" in categories:
        files = manifest["categories"]["branding"]["files"]
        css = archive.read(files[0]) if files else b""
        css.decode("utf-8")
        db.execute("INSERT OR REPLACE INTO backup_print_files VALUES ('css','layout',?)", (css,))


def restore(db, archive, manifest, categories, audit, actor):
    if not set(categories).issubset(manifest["categories"]):
        raise BackupError("The backup does not include the selected categories.")
    db.execute("PRAGMA defer_foreign_keys=ON")
    if "records" in categories:
        tables=manifest['categories']['records']['tables']
        if ('cardpointe_test_accounts' in tables)!=('cardpointe_test_account_orders' in tables):
            raise BackupError('Sandbox test account and order evidence must be restored together.')
        if table_columns(db,'cardpointe_test_account_orders') and db.execute('''SELECT 1 FROM cardpointe_test_account_orders t
                LEFT JOIN refunded_order_removals r ON r.entity_id=t.entity_id WHERE r.entity_id IS NULL LIMIT 1''').fetchone():
            raise BackupError('Remove outstanding sandbox test orders before restoring records.')
        # Restoring older records cannot establish whether external funds moved.
        # Never overwrite existing production payment evidence through generic restore.
        if table_columns(db, "gateway_checkout_resolutions") and db.execute(
                "SELECT 1 FROM gateway_checkout_resolutions LIMIT 1").fetchone():
            raise BackupError("Preserve CardPointe resolution history before restoring records.")
        if table_columns(db, "gateway_checkout_history") and db.execute(
                "SELECT 1 FROM gateway_checkout_history WHERE rejected_at IS NOT NULL OR interrupted_at IS NOT NULL LIMIT 1").fetchone():
            raise BackupError("Existing gateway transactions require processor reconciliation before restoring records.")
        if table_columns(db, "gateway_payment_attempts") and db.execute(
                "SELECT 1 FROM gateway_payment_attempts WHERE environment='production' OR status IN ('sending','uncertain','review') LIMIT 1").fetchone():
            raise BackupError("Existing gateway transactions require processor reconciliation before restoring records.")
        if table_columns(db,"gateway_reversals") and db.execute("SELECT 1 FROM gateway_reversals LIMIT 1").fetchone():
            raise BackupError("Reversal evidence must be preserved and reconciled before restoring records.")
        if table_columns(db,"stripe_test_reader_actions") and db.execute("SELECT 1 FROM stripe_test_reader_actions LIMIT 1").fetchone():
            raise BackupError("Stripe test reader evidence must be preserved before restoring records.")
        if table_columns(db,"stripe_test_terminal_intents") and db.execute("SELECT 1 FROM stripe_test_terminal_intents LIMIT 1").fetchone():
            raise BackupError("Stripe test terminal evidence must be preserved before restoring records.")
        if table_columns(db,"stripe_test_terminal_cancellations") and db.execute("SELECT 1 FROM stripe_test_terminal_cancellations LIMIT 1").fetchone():
            raise BackupError("Stripe test cancellation evidence must be preserved before restoring records.")
        if table_columns(db,"stripe_test_storefront_sessions") and db.execute("SELECT 1 FROM stripe_test_storefront_sessions LIMIT 1").fetchone():
            raise BackupError("Stripe test storefront evidence must be preserved before restoring records.")
        if table_columns(db,"gateway_collection_refund_intents") and db.execute("SELECT 1 FROM gateway_collection_refund_intents LIMIT 1").fetchone():
            raise BackupError("Production collection refund evidence must be preserved before restoring records.")
        if table_columns(db,"gateway_collection_void_batches") and db.execute("SELECT 1 FROM gateway_collection_void_batches LIMIT 1").fetchone():
            raise BackupError("Production collection void evidence must be preserved before restoring records.")
        if table_columns(db,"cardpointe_pos_checkouts") and db.execute("""SELECT 1 FROM cardpointe_pos_checkouts p
                LEFT JOIN gateway_payment_attempts g ON g.checkout_key=p.checkout_key
                WHERE g.id IS NULL OR p.environment='production'
                OR g.status IN ('pending','sending','uncertain','review','approved') LIMIT 1""").fetchone():
            raise BackupError("Existing POS payment identity evidence must be preserved before restoring records.")
        if table_columns(db,"gateway_recovery_drafts") and db.execute("""SELECT 1 FROM gateway_recovery_drafts d
                LEFT JOIN gateway_payment_attempts g ON g.checkout_key=d.checkout_key
                WHERE g.id IS NULL OR g.environment='production'
                OR g.status IN ('pending','sending','uncertain','review','approved') LIMIT 1""").fetchone():
            raise BackupError("Existing payment recovery drafts must be preserved before restoring records.")
        if table_columns(db,"gateway_refund_intents") and db.execute("SELECT 1 FROM gateway_refund_intents LIMIT 1").fetchone():
            raise BackupError("Production refund evidence must be preserved before restoring records.")
        previous_sequences = dict(db.execute("SELECT name,next FROM seq"))
        for table in ("wire_out_delivery_reads", "wire_out_deliveries"):
            if table_columns(db, table):
                db.execute(f"DELETE FROM {table}")
        for table in ("staff_sessions", "delivery_log_sessions", "delivery_log_locations", "time_challenges"):
            db.execute(f"DELETE FROM {table}")
    if "settings" in categories:
        db.execute("DELETE FROM terminal_print_jobs")
        db.execute("DELETE FROM terminal_print_devices")
    suppressions = []
    if "records" in categories and table_columns(db, "storefront_review_optouts"):
        suppressions = db.execute("SELECT * FROM storefront_review_optouts").fetchall()
    staff_ids = {}
    email_needs_review = 0
    for category in categories:
        section = manifest["categories"][category]["tables"]
        if category == "records":
            staff_ids = restore_accounts(db, archive, section["staff_accounts"])
        for entry in reversed(tables_for(category)):
            table = table_name(entry)
            if table == "staff_accounts":
                continue
            if table in {"fsn_tokens", "storefront", "storefront_photos", "storefront_history", "storefront_inquiries"} and entry not in section:
                continue
            if not table_columns(db, table) and entry in section and table in backup_schema.OPTIONAL:
                db.execute(backup_schema.OPTIONAL[table])
            if table_columns(db, table):
                clause, params = settings_clause(entry)
                db.execute(f"DELETE FROM {quoted(table)}{clause}", params)
        for entry, details in section.items():
            if entry != "staff_accounts":
                email_needs_review += restore_rows(db, archive, entry, details, staff_ids)
        if "storefront" in section:
            storefront.set_activation(db, False)
    if "records" in categories:
        if table_columns(db, "storefront_review_optouts"):
            db.executemany("INSERT OR IGNORE INTO storefront_review_optouts VALUES (?,?)", suppressions)
        if table_columns(db, "storefront_reviews"):
            db.execute("""UPDATE storefront_reviews SET state='restore hold', destination=''
                       WHERE state IN ('waiting','scheduled','claimed')""")
        if table_columns(db, "storefront_sources"):
            db.execute("UPDATE storefront_sources SET consent=''")
        if table_columns(db, "storefront_codes"):
            db.execute("DELETE FROM storefront_codes")
        # A historical backup cannot prove whether a relay was sent afterwards.
        # Preserve sent/uncertain evidence and require verification before any replay.
        if table_columns(db, "wire_out_orders") and "auto_send" in table_columns(db, "wire_out_orders"):
            db.execute("UPDATE wire_out_orders SET auto_send=0 WHERE state='ready'")
            if 'house_send_approval' in table_columns(db,'wire_out_orders'):
                db.execute("UPDATE wire_out_orders SET house_send_approval=NULL WHERE state='ready'")
        if table_columns(db, "gateway_payment_attempts"):
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS gateway_checkout_active ON gateway_payment_attempts(checkout_key) WHERE status <> 'declined'")
            db.execute(gateway_attempts.STAFF_PENDING_INDEX)
            # Pending restored attempts may have been sent after the backup.
            db.execute("UPDATE gateway_payment_attempts SET status='uncertain' WHERE status IN ('pending','sending')")
            if db.execute("""SELECT 1 FROM gateway_payment_attempts g WHERE status='posted'
                AND NOT EXISTS (SELECT 1 FROM payments p WHERE g.ledger_key='payments:' || p.id)
                AND NOT EXISTS (SELECT 1 FROM proposal_payments p
                    WHERE g.ledger_key='proposal_payments:' || p.id AND p.request_id=g.checkout_key)
                AND NOT EXISTS (SELECT 1 FROM account_collection_requests a
                    WHERE g.ledger_key='account:' || a.request_key AND EXISTS
                    (SELECT 1 FROM invoice_collections c WHERE c.account_request_key=a.request_key)) LIMIT 1""").fetchone():
                raise BackupError("Restored gateway transactions have missing native payment records.")
        if table_columns(db,'cardpointe_environment') and cardpointe_sandbox_cleanup.mode(db)=='production':
            if cardpointe_sandbox_cleanup.blockers(db):
                raise BackupError('Select sandbox mode before restoring records with unresolved sandbox activity.')
        if table_columns(db,"gateway_reversals"):
            db.execute("UPDATE gateway_reversals SET status='uncertain' WHERE status='sending'")
        if table_columns(db,"stripe_test_reader_actions"):
            db.execute("UPDATE stripe_test_reader_actions SET status='uncertain' WHERE status='sending'")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS stripe_test_reader_active ON stripe_test_reader_actions(account_id,reader_id) WHERE status <> 'verified'")
        if table_columns(db,"stripe_test_terminal_cancellations"):
            db.execute("UPDATE stripe_test_terminal_cancellations SET reader_state='uncertain' WHERE reader_state='sending'")
            db.execute("UPDATE stripe_test_terminal_cancellations SET intent_state='uncertain' WHERE intent_state='sending'")
        if table_columns(db,"gateway_refund_intents"):
            db.execute("UPDATE gateway_refund_intents SET status='uncertain' WHERE status='sending'")
        if table_columns(db,"payment_requests"):
            db.execute("UPDATE payment_requests SET state='cancelled' WHERE state<>'paid'")
        if table_columns(db,"payment_request_settings"):
            db.execute("UPDATE payment_request_settings SET enabled=0")
        if table_columns(db,"storefront_payment_sessions"):
            db.execute("UPDATE storefront_payment_sessions SET expires=0")
        if table_columns(db,"gateway_collection_refund_intents"):
            db.execute("UPDATE gateway_collection_refund_intents SET status='uncertain' WHERE status='sending'")
        if table_columns(db,"gateway_collection_void_batches"):
            db.execute("UPDATE gateway_collection_void_batches SET status='uncertain' WHERE status='sending'")
        for name, minimum in previous_sequences.items():
            order_numbers.advance_sequence(db, name, minimum)
        order_numbers.advance_sequences(db)
    restore_files(db, archive, manifest, categories)
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise BackupError("The selected records have broken links. The restore was rolled back.")
    audit(db, "backup", "restore", "categories", manifest["created_at"], ", ".join(categories), actor=actor)
    return email_needs_review

