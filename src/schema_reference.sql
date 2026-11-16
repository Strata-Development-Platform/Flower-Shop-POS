-- Empty tables for optional shop reference data.
CREATE TABLE IF NOT EXISTS delivery_charge_zip (
  pk INTEGER PRIMARY KEY, dest_zip TEXT, price TEXT, cost TEXT, tax_rate TEXT,
  condition_name TEXT, condition_value TEXT, status TEXT, zone TEXT, source TEXT DEFAULT 'live-capture'
);
CREATE TABLE IF NOT EXISTS delivery_charge_distance (
  pk INTEGER PRIMARY KEY, dest_country_id TEXT, dest_region_id TEXT, charge_type TEXT, source TEXT DEFAULT 'live-capture'
);
CREATE TABLE IF NOT EXISTS pos_users (
  entity_id INTEGER PRIMARY KEY, name TEXT, email TEXT, telephone TEXT,
  is_driver_only INTEGER, timeclock_pincode TEXT, status INTEGER, source TEXT DEFAULT 'live-capture'
);
CREATE TABLE IF NOT EXISTS shortcut_messages (
  entity_id INTEGER PRIMARY KEY, message TEXT, specific_date TEXT, status INTEGER,
  source TEXT DEFAULT 'live-capture'
);
CREATE TABLE IF NOT EXISTS shortcut_products (
  entity_id INTEGER PRIMARY KEY, description TEXT, product_category TEXT, status INTEGER,
  source TEXT DEFAULT 'live-capture'
);
CREATE TABLE IF NOT EXISTS reporting_categories (
  entity_id INTEGER PRIMARY KEY, name TEXT, status INTEGER, image TEXT,
  source TEXT DEFAULT 'live-capture'
);
CREATE TABLE IF NOT EXISTS email_campaigns (
  entity_id INTEGER PRIMARY KEY, name TEXT, status TEXT, subject TEXT, preheader TEXT,
  content TEXT, emails_sent INTEGER, captured_at TEXT, source TEXT DEFAULT 'live-capture'
);

CREATE TABLE IF NOT EXISTS cms_pages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  slug TEXT NOT NULL UNIQUE,
  content TEXT NOT NULL DEFAULT '',
  updated_at TEXT,
  updated_by TEXT
);

CREATE TABLE IF NOT EXISTS feedback_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_name TEXT, customer_email TEXT, message TEXT,
            status TEXT DEFAULT 'new', source TEXT DEFAULT 'clone', created_at TEXT);

CREATE TABLE IF NOT EXISTS galleries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE, description TEXT,
            status TEXT DEFAULT 'active', source TEXT DEFAULT 'clone', created_at TEXT);

CREATE TABLE IF NOT EXISTS gallery_images (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        gallery_id INTEGER, name TEXT, path TEXT,
        sort INTEGER DEFAULT 0, source TEXT DEFAULT 'clone', created_at TEXT);

CREATE TABLE IF NOT EXISTS gift_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE, amount REAL, balance REAL,
            recipient TEXT, purchaser TEXT, notes TEXT,
            status TEXT DEFAULT 'active', source TEXT DEFAULT 'clone', created_at TEXT);
