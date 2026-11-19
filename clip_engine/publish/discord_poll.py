"""Poll ✅ reactions on the approval channel. Owner reaction (any user that is
not our bot) approves the clip posted in that message."""
import json
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request

from clip_engine.publish import uploader_config as config
from clip_engine.publish import uploader_db as db

API = "https://discord.com/api/v10"
CHECK = "✅"


def _get(url, token):
    req = urllib.request.Request(url, headers={
        "Authorization": "Bot " + token, "User-Agent": "uploader/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 429:  # discord rate limit: back off per Retry-After, retry twice
            retry_after = float(e.headers.get("Retry-After", 2))
            for _ in range(2):
                time.sleep(retry_after)
                try:
                    with urllib.request.urlopen(req, timeout=30) as r:
                        return json.load(r)
                except urllib.error.HTTPError as e2:
                    if e2.code != 429:
                        raise
                    retry_after = float(e2.headers.get("Retry-After", 2))
            return []  # still limited: treat as no reactions this round
        raise


def http_get_reactions(url, token):
    """Reaction user list for a message URL (veto_poll injectable fetcher)."""
    return _get(url, token)


def now_ts():
    import time
    return time.time()


def bot_user_id(token):
    return _get(API + "/users/@me", token)["id"]


def parse_reactions(users, bot_id):
    """Return the approving owner's 'id username' or None if only the bot reacted."""
    users = users or []
    humans = [u for u in users if str(u.get("id")) != str(bot_id)]
    if not humans:
        return None
    u = humans[0]
    return f"{u['id']} {u.get('username', '')}"


def fetch_owner_check(msg_id, channel, token, bot_id):
    users = _get(f"{API}/channels/{channel}/messages/{msg_id}/reactions/"
                 f"{urllib.parse.quote(CHECK)}?limit=50", token)
    return parse_reactions(users, bot_id)


def poll(con=None, messages=None):
    """Check every gta-clipper clip that has a discord message id and is not
    already queued here. messages: optional fixture list of
    {id, owner_check: [user,...]} for testing (skips Discord HTTP)."""
    import os
    config.load_secrets()
    token = config.require_secret("DISCORD_BOT_TOKEN")
    channel = config.approval_channel()
    con = con or db.connect()
    bot_id = bot_user_id(token)
    seen = {r["discord_message_id"] for r in
            con.execute("SELECT discord_message_id FROM posts")}
    added = []
    if messages is not None:
        for m in messages:
            who = parse_reactions(m.get("owner_check"), bot_id)
            if who and m["id"] not in seen:
                db.add_approved(con, m.get("clip_path", ""), m["id"], who,
                                m.get("hook", ""))
                added.append((m["id"], who))
    else:
        clips = sqlite3.connect(f"file:{config.CLIPPER_DB}?mode=ro", uri=True)
        clips.row_factory = sqlite3.Row
        for c in clips.execute(
                "SELECT id, path, hook, discord_message_id FROM clips"
                " WHERE discord_message_id IS NOT NULL AND status='made'"):
            if c["discord_message_id"] in seen:
                continue
            try:
                who = fetch_owner_check(c["discord_message_id"], channel, token, bot_id)
            except urllib.error.HTTPError as e:
                print(f"[poll] msg {c['discord_message_id']} HTTP {e.code}")
                continue
            if who:
                db.add_approved(con, c["path"], c["discord_message_id"], who, c["hook"])
                print(f"[poll] approved clip {c['id']} by {who}")
                added.append((c["discord_message_id"], who))
    return added
