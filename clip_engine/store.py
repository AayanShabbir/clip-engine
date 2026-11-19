"""SQLite state: seen clips (dedupe) + rendered posts (pending veto / queued)."""
import os
import sqlite3
import time

from clip_engine import config


def connect(path=None):
    con = sqlite3.connect(path or config.STATE_DB, timeout=30)
    con.row_factory = sqlite3.Row
    # four services share one DB file; WAL + busy wait prevent
    # OperationalError: database is locked (seen 2026-11-19 05:19/05:49)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    con.executescript("""
CREATE TABLE IF NOT EXISTS clips (
  id TEXT PRIMARY KEY,
  streamer TEXT,
  title TEXT,
  url TEXT,
  views INTEGER,
  duration REAL,
  listed_at INTEGER,          -- clip timestamp from twitch
  first_seen TEXT,
  category TEXT,
  comedy REAL,
  status TEXT,                -- seen|skip|candidate|rendered|dropped|error
  reason TEXT
);
CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  clip_id TEXT,
  path TEXT,
  streamer TEXT,
  views INTEGER,
  comedy REAL,
  hook TEXT,
  text TEXT,                  -- full caption text for buffer
  layout TEXT,
  start REAL, end REAL,
  account_idx INTEGER,
  channel_id TEXT,
  discord_message_id TEXT,
  status TEXT,                -- pending_veto|dropped|ready|hosted|buffered|failed
  veto_until TEXT,
  created_at TEXT,
  buffer_post_id TEXT
);
""")
    for col in ("cloudinary_url TEXT", "error TEXT"):
        try:
            con.execute(f"ALTER TABLE posts ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    # schema extensions live after CREATE TABLE so fresh DBs get them too
    for stmt in ("ALTER TABLE clips ADD COLUMN processing_at REAL",
                 "ALTER TABLE clips ADD COLUMN nsfw_score REAL",
                 "ALTER TABLE clips ADD COLUMN source TEXT",   # 'live' watcher
                 "ALTER TABLE clips ADD COLUMN spike TEXT"):   # spike stats
        try:
            con.execute(stmt)
        except sqlite3.OperationalError:
            pass
    con.executescript("""
CREATE TABLE IF NOT EXISTS budgets (
  name TEXT NOT NULL,
  day TEXT NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (name, day)
);
CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY,
  value TEXT,
  updated_at REAL
);
""")
    return con


def mark_clips(con, rows, status, reason=None):
    for r in rows:
        con.execute(
            "INSERT OR IGNORE INTO clips (id, streamer, title, url, views, duration,"
            " listed_at, first_seen, category, status, reason, source, spike)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (r["id"], r.get("streamer"), r.get("title"), r.get("url"),
             r.get("views"), r.get("duration"), r.get("listed_at"),
             r.get("first_seen"), r.get("category"), status, reason,
             r.get("source"), r.get("spike")))
    con.commit()


def unseen(con, rows):
    ids = {r["id"] for r in rows}
    if not ids:
        return []
    have = {r[0] for r in con.execute(
        "SELECT id FROM clips WHERE id IN (%s)" % ",".join("?" * len(ids)), tuple(ids))}
    return [r for r in rows if r["id"] not in have]


def claim(con, clip_id):
    """Atomically claim a clip for processing so two workers (service +
    transient unit) can never render the same clip. False if already held."""
    cur = con.execute(
        "UPDATE clips SET status='processing', processing_at=?"
        " WHERE id=? AND status='candidate'",
        (time.time(), clip_id))
    con.commit()
    return cur.rowcount == 1


def reset_stale_claims(con, max_age=3600):
    """Claims abandoned by a killed process (>1h) go back to candidate."""
    con.execute(
        "UPDATE clips SET status='candidate'"
        " WHERE status='processing' AND (processing_at IS NULL"
        " OR processing_at < ?)", (time.time() - max_age,))
    con.commit()


def live_overlap(con, streamer, listed_at, window=60):
    """True if a live-sourced clip of this streamer sits within ±window s of
    the viewer clip's listed_at: never post the same moment twice."""
    r = con.execute(
        "SELECT 1 FROM clips WHERE streamer=? AND source='live'"
        " AND listed_at IS NOT NULL AND ABS(listed_at - ?) <= ? LIMIT 1",
        (streamer, listed_at, window)).fetchone()
    return bool(r)


def viewer_overlap(con, streamer, spike_ts, window=60):
    """True if a viewer clip (source NULL/'viewer') of this streamer sits
    within ±window s of the live spike."""
    r = con.execute(
        "SELECT 1 FROM clips WHERE streamer=?"
        " AND COALESCE(source,'viewer') != 'live'"
        " AND listed_at IS NOT NULL AND ABS(listed_at - ?) <= ? LIMIT 1",
        (streamer, int(spike_ts), window)).fetchone()
    return bool(r)
