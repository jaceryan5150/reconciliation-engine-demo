"""SQLite DDL. Ten tables. The raw layer is immutable and append-only."""

from __future__ import annotations

DDL = """
PRAGMA journal_mode = MEMORY;
PRAGMA synchronous  = OFF;

CREATE TABLE IF NOT EXISTS raw_rows (
  raw_id        INTEGER PRIMARY KEY,
  source        TEXT NOT NULL,
  source_id     TEXT NOT NULL,
  batch_id      TEXT,
  week          INTEGER NOT NULL,
  ingested_at   TEXT NOT NULL,
  content_hash  TEXT NOT NULL,
  dup_key       TEXT NOT NULL,
  payload_json  TEXT NOT NULL,
  UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS ix_raw_hash ON raw_rows (source, content_hash);
CREATE INDEX IF NOT EXISTS ix_raw_dupkey ON raw_rows (source, dup_key);

CREATE TABLE IF NOT EXISTS loads (
  load_key      TEXT PRIMARY KEY,
  week          INTEGER NOT NULL,
  status        TEXT NOT NULL,
  site_id       TEXT, driver_id TEXT, truck_id TEXT, customer_id TEXT,
  ticket_no     TEXT,
  confidence    REAL NOT NULL,
  ambiguous     INTEGER NOT NULL DEFAULT 0,
  first_seen    TEXT, last_touched TEXT
);
CREATE INDEX IF NOT EXISTS ix_loads_week ON loads (week);
CREATE INDEX IF NOT EXISTS ix_loads_ticket ON loads (ticket_no);

CREATE TABLE IF NOT EXISTS load_links (
  load_key TEXT NOT NULL,
  raw_id   INTEGER NOT NULL,
  method   TEXT NOT NULL,
  score    REAL NOT NULL,
  PRIMARY KEY (load_key, raw_id)
);
CREATE INDEX IF NOT EXISTS ix_links_raw ON load_links (raw_id);

CREATE TABLE IF NOT EXISTS aliases (
  alias_id     INTEGER PRIMARY KEY,
  kind         TEXT NOT NULL,
  surface      TEXT NOT NULL,
  entity_id    TEXT NOT NULL,
  source       TEXT NOT NULL,     -- '*' = global; else source-scoped
  origin       TEXT NOT NULL,
  learned_week INTEGER NOT NULL,
  hit_count    INTEGER NOT NULL DEFAULT 0,
  -- A surface MAY map to more than one entity. That is what "ambiguous" means,
  -- and a UNIQUE(kind, surface, source) here would silently swallow the second
  -- mapping and make a genuine collision structurally undetectable.
  UNIQUE (kind, surface, entity_id, source)
);
CREATE INDEX IF NOT EXISTS ix_alias_lookup ON aliases (kind, surface, source);

CREATE TABLE IF NOT EXISTS discrepancies (
  disc_id      INTEGER PRIMARY KEY,
  load_key     TEXT NOT NULL,
  detector     TEXT NOT NULL,
  detail_hash  TEXT NOT NULL,
  severity     INTEGER NOT NULL,
  detail_json  TEXT NOT NULL,
  blocks_gate  INTEGER NOT NULL,
  suggested    TEXT NOT NULL,
  opened_week  INTEGER NOT NULL,
  status       TEXT NOT NULL,
  resolved_week INTEGER,
  resolution   TEXT,
  UNIQUE (load_key, detector, detail_hash)
);
CREATE INDEX IF NOT EXISTS ix_disc_load ON discrepancies (load_key, status);

CREATE TABLE IF NOT EXISTS human_touches (
  touch_id  INTEGER PRIMARY KEY,
  load_key  TEXT NOT NULL,
  week      INTEGER NOT NULL,
  reason    TEXT NOT NULL,
  produced_alias INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_touch ON human_touches (load_key, week);

CREATE TABLE IF NOT EXISTS sor_ledger (
  load_key TEXT PRIMARY KEY, week INTEGER NOT NULL,
  cleared_at TEXT NOT NULL, amount_usd REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS photos (
  load_key TEXT PRIMARY KEY, photo_sha256 TEXT, verified INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS run_metrics (
  run_id TEXT, volume INTEGER, week INTEGER,
  loads_total INTEGER, auto_resolved INTEGER, human_touches INTEGER,
  aliases_total INTEGER, aliases_learned_this_week INTEGER,
  promoted INTEGER, cleared INTEGER, held INTEGER,
  false_promotes INTEGER, false_holds INTEGER,
  wall_ms REAL
);

CREATE TABLE IF NOT EXISTS good_catches (
  catch_id INTEGER PRIMARY KEY, week INTEGER NOT NULL, kind TEXT NOT NULL,
  load_key TEXT, narrative TEXT NOT NULL, dollars_at_risk REAL NOT NULL DEFAULT 0.0
);
"""
