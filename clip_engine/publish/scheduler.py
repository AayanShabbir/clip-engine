"""Account assignment: round-robin over Buffer TikTok channels with daily caps
and at least 60 minutes between posts on the same channel."""
import json
import os
import sqlite3
from datetime import datetime, timezone

from clip_engine import config


def load_accounts(path=None):
    p = path or config.ACCOUNTS
    return json.load(open(p))["channels"]


def last_post_at(con, channel_id):
    """Most recent timestamp of any post assigned to this channel (or None).
    Posted rows (hosted/buffered/sent) measure from created_at; a stale
    veto_until from their pre-veto phase would otherwise gate spacing for
    +45 min."""
    r = con.execute(
        "SELECT MAX(CASE WHEN status IN ('hosted','buffered','sent')"
        " THEN created_at ELSE COALESCE(veto_until, created_at) END) FROM posts"
        " WHERE channel_id=? AND status IN"
        " ('pending_veto','ready','hosted','buffered','sent')",
        (channel_id,)).fetchone()
    if not r or not r[0]:
        return None
    return datetime.fromisoformat(r[0]).timestamp()


def posts_today(con, channel_id, now=None):
    """Count of posts assigned to channel in the last 24h (cap window).
    'sent' rows count too: they were posted today."""
    now = now if now is not None else datetime.now(timezone.utc).timestamp()
    n = 0
    for r in con.execute(
            "SELECT created_at FROM posts WHERE channel_id=?"
            " AND status IN ('pending_veto','ready','hosted','buffered','sent')",
            (channel_id,)):
        t = datetime.fromisoformat(r[0]).timestamp()
        if t >= now - 86400:
            n += 1
    return n


def pick(con, accounts, now=None):
    """Next eligible account (index, channel) or (None, None) if all capped/too soon."""
    now = now if now is not None else datetime.now(timezone.utc).timestamp()
    for idx, ch in enumerate(accounts):
        if posts_today(con, ch["id"], now) >= ch.get("cap_per_day", 10):
            continue
        last = last_post_at(con, ch["id"])
        if last and (now - last) < config.POST_SPACING_MIN * 60:
            continue
        return idx, ch
    return None, None


def write_row(con, clip, channel_id, account_idx, status="pending_veto"):
    now = datetime.now(timezone.utc)
    until = (datetime.fromtimestamp(now.timestamp() + config.VETO_SECONDS,
                                    timezone.utc).isoformat()
             if status == "pending_veto" else None)
    con.execute(
        "INSERT INTO posts (clip_id, path, streamer, views, comedy, hook, text,"
        " layout, start, end, account_idx, channel_id, status, veto_until, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (clip["clip_id"], clip["path"], clip["streamer"], clip["views"], clip["comedy"],
         clip["hook"], clip["text"], clip["layout"], clip["start"], clip["end"],
         account_idx, channel_id, status,
         until, now.isoformat()))
    con.commit()
    return con.execute("SELECT last_insert_rowid()").fetchone()[0]
