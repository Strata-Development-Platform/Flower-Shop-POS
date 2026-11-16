-- Phase 3 write-model additions (applied to existing DBs by src/migrate_writes.py,
-- and included in schema.sql for fresh imports).
-- Settings: shop-configurable behavior (user: "7% but adjustable with all other
-- shop settings"). Values are TEXT; booleans as '1'/'0', numbers as decimal strings.

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  label TEXT NOT NULL,          -- UI label
  kind TEXT NOT NULL DEFAULT 'text'  -- text | money | percent | bool | int
);

CREATE TABLE IF NOT EXISTS order_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER NOT NULL REFERENCES orders(entity_id),
  at TEXT NOT NULL,
  actor TEXT NOT NULL,
  kind TEXT NOT NULL,           -- create | correct | status | void_item | note
  snapshot TEXT NOT NULL        -- full JSON of affected order state after the change
);
CREATE INDEX IF NOT EXISTS idx_versions_order ON order_versions(entity_id);

-- Phase 3 write model: cancelled/voided lines are kept and struck through in
-- the UI (user: "listed with a strike through them") — never deleted.
