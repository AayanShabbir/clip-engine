import os
import sqlite3
from datetime import datetime, timezone

from clip_engine.publish import uploader_config as config

SCHEMA = """CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  clip_path TEXT,
  status TEXT,                -- queued|hosted|buffered|posted|failed
  cloudinary_url TEXT,
  buffer_post_id TEXT,
  created_at TEXT,
  discord_message_id TEXT,
  approved_by TEXT,           -- discord user id of the owner who reacted
  hook TEXT,
  text TEXT
)"""


def connect(path=None):
    con = sqlite3.connect(path or config.DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    # multi-account: stream-clipper rows carry the Buffer TikTok channel to post to
    try:
        con.execute("ALTER TABLE posts ADD COLUMN channel_id TEXT")
    except sqlite3.OperationalError:
        pass
    return con


def add_approved(con, clip_path, message_id, approved_by, hook,
                 channel_id=None, text=None):
    con.execute(
        "INSERT INTO posts (clip_path, status, created_at, discord_message_id,"
        " approved_by, hook, text, channel_id) VALUES (?,?,?,?,?,?,?,?)",
        (clip_path, "queued", datetime.now(timezone.utc).isoformat(), message_id,
         approved_by, hook, text, channel_id))
    con.commit()


def approved_rows(con):
    return con.execute("SELECT * FROM posts WHERE status='queued'").fetchall()


def set_status(con, row_id, status, **extra):
    cols = ", ".join(f"{k}=?" for k in extra)
    args = [status] + list(extra.values()) + [row_id]
    con.execute(f"UPDATE posts SET status=?{', ' + cols if cols else ''} WHERE id=?", args)
    con.commit()
