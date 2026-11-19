"""stream-clipper veto timer: auto-approve after 45 min, drop on ❌.

Reads stream-clipper's state.db posts with status='pending_veto', checks the
✅/❌ reactions on the approval message, and on 'queue' inserts the row into
posts.db so the normal upload path (Cloudinary + Buffer) takes it.
sc.veto holds the pure logic and the reaction HTTP; this module is the glue.
"""
import os
import sys

from clip_engine.publish import uploader_db as db
from clip_engine.publish import discord_poll

SC_ROOT = "/home/zapitking/code/stream-clipper"


def _sc():
    if SC_ROOT not in sys.path:
        sys.path.insert(0, SC_ROOT)
    from clip_engine import store as state
    from clip_engine.publish import veto
    return state, veto


def poll_veto(sc_con=None, up_con=None, messages=None):
    """messages: fixture {message_id: {'cross': [...], 'check': [...]}} for tests."""
    state, veto = _sc()
    own_sc = sc_con is None
    own_up = up_con is None
    sc_con = sc_con or state.connect()
    up_con = up_con or db.connect()
    from datetime import datetime, timezone
    now = discord_poll.now_ts()
    bot_id = _bot_id()
    queued = []
    for r in sc_con.execute(
            "SELECT * FROM posts WHERE status='pending_veto'").fetchall():
        if not r["discord_message_id"]:
            continue
        if messages is not None:
            icons = messages.get(r["discord_message_id"], {})
        else:
            icons = veto.fetch_icons(
                r["discord_message_id"], os.environ["DISCORD_APPROVAL_CHANNEL"],
                os.environ["DISCORD_BOT_TOKEN"], bot_id,
                discord_poll.http_get_reactions)
        from datetime import datetime, timezone
        deadline = datetime.fromisoformat(r["veto_until"]).timestamp()
        d = veto.veto_decision(icons, now, deadline, bot_id)
        if d == "drop":
            sc_con.execute("UPDATE posts SET status='dropped' WHERE id=?",
                           (r["id"],))
            print(f"[veto] dropped {r['clip_id']} (owner ❌)")
        elif d == "queue":
            who = "owner ✅" if icons.get("check") else "auto-45min"
            db.add_approved(up_con, r["path"], r["discord_message_id"], who,
                            r["hook"], channel_id=r["channel_id"], text=r["text"])
            sc_con.execute("UPDATE posts SET status='ready' WHERE id=?",
                           (r["id"],))
            queued.append(r["clip_id"])
            print(f"[veto] queued {r['clip_id']} -> channel {r['channel_id']} ({who})")
    sc_con.commit()
    if own_sc:
        sc_con.close()
    if own_up:
        up_con.close()
    return queued


def _bot_id():
    import json
    import urllib.request
    from clip_engine.publish import uploader_config as config
    req = urllib.request.Request(
        discord_poll.API + "/users/@me",
        headers={"Authorization": "Bot " + os.environ["DISCORD_BOT_TOKEN"],
                 "User-Agent": "uploader/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["id"]
