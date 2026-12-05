-- Flower-Shp-POS schema v1 (Phase 1) — 2026-11-10
-- The archive is authoritative: `source='archive'` rows are never destructively
-- edited by the clone. Light writes are additive + audit-logged (see audit_log).

PRAGMA journal_mode = WAL;

CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);

CREATE TABLE orders (
  entity_id      INTEGER PRIMARY KEY,          -- grid (authoritative for ids/status)
  increment_id   TEXT,                         -- keeps channel suffix, e.g. 1000012733-FSN-Web
  channel_suffix TEXT,                         -- HA | PU-HA | FSN-Web | FSN-In | Wire Out(-HA) | PU | Web-HA | NULL(plain)
  status         TEXT,                         -- grid/Magento status (processing, closed, ...)
  detail_status  TEXT,                         -- detail-page shop status (Order Received, Wire Out, ...)
  created_at     TEXT,                         -- 'YYYY-MM-DD HH:MM:SS' (server tz as archived)
  updated_at     TEXT,
  order_date_disp TEXT,                        -- detail display date
  delivery_date  TEXT,                         -- grid 'YYYY-MM-DD 00:00:00'
  delivery_date_disp TEXT,                     -- detail display
  delivery_status INTEGER, delivery_type INTEGER,
  order_type_code INTEGER,                     -- grid numeric code
  order_type     TEXT,                          -- detail label 'Phone / Delivery' etc.
  customer_id    INTEGER,                       -- NULL for guests
  customer_group TEXT,
  customer_name  TEXT, customer_email TEXT,
  guest_email_key TEXT,                         -- lower(strip(email)) when customer_id is NULL
  billing_name   TEXT, shipping_name TEXT,
  billing_addr_raw  TEXT, shipping_addr_raw TEXT,
  shipping_information TEXT,
  store_name     TEXT, currency TEXT,
  payment_method TEXT,                          -- grid (fsn, stripe, ...)
  payment_method_print TEXT,                    -- detail/print label
  house_account_due_date TEXT,                   -- explicit Net 30 billing for new orders
  print_status   INTEGER,
  fsn_type       TEXT, fsn_id TEXT, fsn_number TEXT, fsn_status TEXT,
  event INTEGER, event_reminder_status INTEGER, event_reminder_email_sent INTEGER,
  event_reminder_sms_status INTEGER, event_reminder_sms_send_date TEXT,
  employee       TEXT, designer TEXT, occasion TEXT,
  ticket_printed TEXT, printed_on TEXT,
  has_ticket INTEGER, has_invoice INTEGER, has_workorder INTEGER,
  delivery_instructions TEXT, card_message TEXT,
  sender_lines   TEXT,   -- JSON array
  sender_email   TEXT, sender_text TEXT,
  recipient_lines TEXT,  -- JSON array
  recipient_email TEXT, recipient_text TEXT,
  cash_amount    TEXT,
  subtotal       REAL, delivery_charge REAL, cc_fee REAL, tax REAL,
  wire_out_fee   REAL, pos_discount REAL, grand_total REAL,
  base_grand_total REAL, total_paid REAL, total_refunded REAL,
  actions_view_href TEXT,                       -- original Imported admin URL
  -- report-sales-tax join (authoritative tax record; detail-page totals.Tax
  -- went zero/missing in the 2022-2024 invoice format)
  report_tax_rate TEXT,               -- 'Default - 7%' | 'FSN' | 'Tax Rate Removed' | 'Tax Exempt'
  tax_reported REAL, tips REAL, gift_card REAL, product_markup REAL,
  nontaxable_delivery REAL, product_total_reported REAL,
  grand_total_reported REAL,
  source         TEXT NOT NULL DEFAULT 'archive'
);
CREATE INDEX idx_orders_created ON orders(created_at);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_orders_guestkey ON orders(guest_email_key);
CREATE INDEX idx_orders_status ON orders(status);
CREATE INDEX idx_orders_delivery ON orders(delivery_date);

CREATE TABLE order_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER NOT NULL REFERENCES orders(entity_id),
  line_no INTEGER,
  name TEXT, variant TEXT, category TEXT, sku TEXT, product_id TEXT,
  qty REAL, price REAL, subtotal REAL, tax REAL, discount REAL,
  row_total REAL, catalog_price REAL,
  voided INTEGER NOT NULL DEFAULT 0,   -- cancelled lines: kept, struck through in UI
  source TEXT NOT NULL DEFAULT 'archive'
);
CREATE INDEX idx_items_order ON order_items(entity_id);
CREATE INDEX idx_items_sku ON order_items(sku);

CREATE TABLE notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER REFERENCES orders(entity_id),  -- NULL => non-order note (Phase 3 internal notes)
  ts TEXT, kind TEXT, text TEXT,
  actor TEXT NOT NULL DEFAULT 'archive',
  source TEXT NOT NULL DEFAULT 'archive'
);
CREATE INDEX idx_notes_order ON notes(entity_id);

CREATE TABLE payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER NOT NULL REFERENCES orders(entity_id),
  method TEXT,                 -- 'online', 'cash', 'recorded' (Phase 3)
  paid_at TEXT,                -- UTC receipt time; old checkout rows use the order date
  amount REAL, raw TEXT,       -- raw keeps e.g. 'Captured amount of $74.89 online'
  note TEXT,
  source TEXT NOT NULL DEFAULT 'archive'
);
CREATE INDEX idx_payments_order ON payments(entity_id);

CREATE TABLE customers (
  customer_id INTEGER PRIMARY KEY,
  name TEXT, email TEXT, grp TEXT,
  phone TEXT, zip TEXT, state TEXT, country TEXT,
  street TEXT, city TEXT, company TEXT,
  since TEXT, confirmed TEXT, account_lock TEXT, gender TEXT, fax TEXT, dob TEXT,
  billing_raw TEXT, shipping_raw TEXT,
  vat TEXT,
  source TEXT NOT NULL DEFAULT 'archive'
);
CREATE INDEX idx_customers_email ON customers(email);
CREATE INDEX idx_customers_name ON customers(name);

CREATE TABLE addresses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_kind TEXT,             -- 'order' | 'customer'
  owner_id TEXT,               -- entity_id as text, or customer_id
  kind TEXT,                   -- 'billing' | 'shipping' | 'customer_default'
  raw TEXT, street TEXT, city TEXT, state TEXT, zip TEXT
);
CREATE INDEX idx_addr_owner ON addresses(owner_kind, owner_id);

CREATE TABLE billing_invoices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  number TEXT, date TEXT, description TEXT, status TEXT,
  currency TEXT, subtotal REAL, tax REAL, total REAL,
  amount_paid REAL, amount_refunded REAL, amount_due REAL,
  closed INTEGER, customer_account TEXT,
  lines TEXT,                  -- JSON: line items
  raw TEXT                     -- full original JSON (archive authoritative)
);

CREATE TABLE catalog (
  fn_id TEXT, sku TEXT PRIMARY KEY, name TEXT, price REAL, cost REAL,
  subtype TEXT, category TEXT, stock_status TEXT NOT NULL DEFAULT 'untracked', stock_quantity INTEGER,
  inventory_token TEXT
);

-- report CSVs: original columns kept as TEXT + parsed REAL mirrors for money cols
CREATE TABLE report_daily_sales (rowid INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT);
CREATE TABLE report_sales      (rowid INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT);
CREATE TABLE report_sales_tax  (rowid INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT);

CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL, actor TEXT NOT NULL,
  tbl TEXT NOT NULL, row_id TEXT NOT NULL,
  field TEXT, old TEXT, new TEXT
);
CREATE INDEX idx_audit_row ON audit_log(tbl, row_id);

CREATE TABLE seq (name TEXT PRIMARY KEY, next INTEGER);   -- id continuators (Phase 3)

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  label TEXT NOT NULL,               -- UI label
  kind TEXT NOT NULL DEFAULT 'text'  -- text | money | percent | bool | int
);

CREATE TABLE IF NOT EXISTS order_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER NOT NULL REFERENCES orders(entity_id),
  at TEXT NOT NULL,
  actor TEXT NOT NULL,
  kind TEXT NOT NULL,           -- create | correct | status | void_item | note
  snapshot TEXT NOT NULL        -- JSON of affected order state after the change
);
CREATE INDEX idx_versions_order ON order_versions(entity_id);

-- Phase 3 write model (see src/schema_writes.sql for the applied additions):
-- settings + order_versions tables and order_items.voided are appended here so
-- fresh imports match migrated databases.

-- Global search (FTS5). rowid = orders.entity_id; rebuilt fully by the importer.
CREATE VIRTUAL TABLE search USING fts5(
  order_ref, customer, email, phone, recipient, items, notes, card_message, payments
);

-- Convenience views
CREATE VIEW customer_stats AS
  SELECT c.customer_id, COUNT(o.entity_id) AS order_count,
         COALESCE(SUM(o.grand_total),0) AS lifetime_value,
         MAX(o.created_at) AS last_order_at
  FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id
  GROUP BY c.customer_id;

CREATE VIEW guest_stats AS
  SELECT guest_email_key AS email_key, MAX(customer_email) AS email,
         COUNT(*) AS order_count, COALESCE(SUM(grand_total),0) AS lifetime_value,
         MAX(created_at) AS last_order_at
  FROM orders WHERE customer_id IS NULL AND guest_email_key IS NOT NULL
  GROUP BY guest_email_key;

