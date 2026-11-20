"""2-min queue step: expired/un-vetoed veto rows -> Cloudinary -> Buffer.

Own systemd loop (sc-queue.service) so posting never waits behind the 30-min
render tick. Decision logic is sc.veto; hosting/posting reuses the uploader
package. Dedupe: if the uploader service already moved this clip (it polls
veto reactions and posts too), mirror its result instead of posting twice.

Every post gets an explicit dueAt (mode customScheduled) from next_slot(): the
next free time >= now+10min, >= 60min after the channel's last scheduled/sent
Buffer post, inside 10:00-02:00 America/New_York, under the per-account daily
cap. Buffer's own queue slots are ~1/day, which is why we never use addToQueue.
"""
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from clip_engine.publish import scheduler as assign
from clip_engine import config
from clip_engine import store as state
from clip_engine.publish import veto
from clip_engine.publish import buffer as buffer_post
from clip_engine.publish import hosting as cloudinary_up
from clip_engine.publish import uploader_config as up_config
from clip_engine.publish import discord_poll
from clip_engine.publish import veto_poll as up_veto

UPLOADER_DB = None  # legacy uploader db is not a runtime dependency


def now_ts():
    return datetime.now(timezone.utc).timestamp()


def publish_dryrun():
    return os.environ.get("PUBLISH_DRYRUN") == "1" or up_config.dryrun()


def _uploader_state(msg_id):
    """Legacy uploader mirror. Always None: that database is not required."""
    return None


def next_slot(now, taken, cap=None, lead=None, spacing=None, tz=None):
    """Shared dueAt picker (uploader/buffer_post.py) — kept as an alias so
    sc-side callers and tests use one implementation."""
    return buffer_post.next_slot(now, taken, cap=cap, lead=lead,
                                 spacing=spacing, tz=tz)


def sync_accounts(channels_fn=None, con=None, now=None):
    """Buffer TikTok channels (cached 6h), merged with accounts.json (names +
    caps): a new account added in Buffer needs no code change."""
    try:
        known = {a["id"]: a for a in assign.load_accounts()}
    except Exception as e:
        print(f"[scq] accounts.json unreadable: {e.__class__.__name__}", flush=True)
        known = {}
    try:
        if channels_fn is not None:
            chans = channels_fn()
        elif publish_dryrun():
            chans = None
        else:
            chans = buffer_post.cached_channels(
                config.BUFFER_ORG_ID, con=con, now=now)
    except Exception as e:
        print(f"[scq] Buffer channels query failed: {e.__class__.__name__}",
              flush=True)
        chans = None
    if chans:
        accounts = [dict(id=c["id"], name=c.get("displayName"))
                    for c in chans if c.get("service") == "tiktok"]
    else:
        accounts = [dict(id=i, name=a.get("name")) for i, a in known.items()]
    for a in accounts:
        a["cap_per_day"] = known.get(a["id"], {}).get(
            "cap_per_day", config.DAILY_CAP_PER_ACCOUNT)
    return accounts


def _taken_by_channel(posts):
    out = {}
    for p in posts:
        due = p.get("dueAt")
        if due:
            out.setdefault(p.get("channelId"), []).append(
                datetime.fromisoformat(due.replace("Z", "+00:00")))
    return out


def _due_str(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


DELETE_MUTATION = """mutation DeletePost {
  deletePost(input: {id: %(postId)s})
  { ... on DeletePostSuccess { id } ... on MutationError { message } } }"""


def delete_buffer_post(post_id):
    """Delete a scheduled (not yet sent) Buffer post (developers.buffer.com:
    deletePost takes only the id)."""
    data = buffer_post.send(
        {"query": DELETE_MUTATION % {"postId": json.dumps(str(post_id))}})
    d = (data.get("data") or {}).get("deletePost") or {}
    if d.get("id"):
        return str(d["id"])
    raise RuntimeError("deletePost failed: " + json.dumps(data.get("errors", data)))


def veto_after_post(con, icons_fn, bot_id, now, sched_status,
                    delete_fn=None, window=1800):
    """Owner ❌ on a [POSTED] message within 30 min deletes the Buffer post —
    only while Buffer still holds it unsent (status 'scheduled'; a sent post
    or one absent from the scheduled/sent query is left alone)."""
    delete_fn = delete_fn or delete_buffer_post
    for row in con.execute(
            "SELECT * FROM posts WHERE status='buffered'"
            " AND buffer_post_id IS NOT NULL AND discord_message_id IS NOT NULL"
            ).fetchall():
        try:
            created = datetime.fromisoformat(row["created_at"]).timestamp()
        except (TypeError, ValueError):
            continue
        if now - created > window:
            continue
        icons = icons_fn(row["discord_message_id"])
        humans = [u for u in (icons.get("cross") or [])
                  if str(u.get("id")) != str(bot_id)]
        if not humans:
            continue
        status = sched_status.get(str(row["buffer_post_id"]))
        if status != "scheduled":
            print(f"[scq] {row['clip_id']} ❌ after post but buffer "
                  f"{row['buffer_post_id']} not scheduled ({status}); keeping",
                  flush=True)
            continue
        delete_fn(str(row["buffer_post_id"]))
        con.execute("UPDATE posts SET status='vetoed' WHERE id=?", (row["id"],))
        con.commit()
        print(f"[scq] {row['clip_id']} vetoed after post; buffer "
              f"{row['buffer_post_id']} deleted", flush=True)


def _host_and_post(con, row, upload, create_post, due, edit_msg=None):
    url = row["cloudinary_url"] if row["status"] == "hosted" and row["cloudinary_url"] else None
    if not url:
        path = row["path"]
        if not path or not os.path.exists(path):
            raise FileNotFoundError(f"clip file missing: {path}")
        url = upload(path, os.path.splitext(os.path.basename(path))[0])
        # 'hosted' checkpoint first: a crash after create_post cannot lose the URL
        con.execute("UPDATE posts SET status='hosted', cloudinary_url=? WHERE id=?",
                    (url, row["id"]))
        con.commit()
    pid = create_post(row["text"], row["channel_id"], url, due_at=_due_str(due))
    if not pid:
        print(f"[scq] PUBLISH_DRYRUN would createPost clip={row['clip_id']} "
              f"streamer={row['streamer']} hook={row['hook']!r} "
              f"dueAt={_due_str(due)} channel={row['channel_id']} "
              f"text={row['text']!r} url={url}", flush=True)
        con.execute("UPDATE posts SET status='dryrun', buffer_post_id=NULL, "
                    "cloudinary_url=? WHERE id=?", (url, row["id"]))
        con.commit()
        return
    con.execute("UPDATE posts SET status='buffered', buffer_post_id=?,"
                " cloudinary_url=? WHERE id=?", (str(pid), url, row["id"]))
    con.commit()
    print(f"[scq] buffered {row['clip_id']} -> buffer {pid} dueAt {due.isoformat()}",
          flush=True)
    if edit_msg and row["discord_message_id"]:
        # FYI log for the owner: ❌ on this message within 30 min deletes the
        # post from Buffer while it is still unsent (veto_after_post)
        try:
            edit_msg(row["discord_message_id"],
                     f"[POSTED] {row['hook']} | {row['streamer']} | account "
                     f"{(row['account_idx'] or 0) + 1} | Buffer {pid} | dueAt "
                     f"{due.isoformat()}")
        except Exception as e:
            print(f"[scq] [POSTED] edit failed {row['clip_id']}: "
                  f"{e.__class__.__name__}", flush=True)


def _promote_review(con, accounts, now, edit_msg):
    """Cap-full review rows (safety-gated) become queueable: newest/highest
    scored first, when a channel has cap+spacing room. Fresh 45-min veto
    window from promotion; NSFW-failed clips (clips.reason='nsfw') and vetoed
    rows are never selected."""
    rows = con.execute(
        "SELECT p.* FROM posts p LEFT JOIN clips c ON c.id = p.clip_id"
        " WHERE p.status='review' AND COALESCE(c.reason,'') != 'nsfw'"
        " ORDER BY p.created_at DESC, p.comedy DESC").fetchall()
    promoted = 0
    for row in rows:
        if not row["discord_message_id"]:
            continue
        idx, ch = assign.pick(con, accounts, now=now)
        if idx is None or ch is None:
            break                      # every channel capped or too soon
        until = datetime.fromtimestamp(now + config.VETO_SECONDS,
                                       timezone.utc).isoformat()
        con.execute("UPDATE posts SET status='pending_veto', channel_id=?,"
                    " account_idx=?, veto_until=? WHERE id=?",
                    (ch["id"], idx, until, row["id"]))
        con.commit()
        loc = datetime.fromtimestamp(now + config.VETO_SECONDS,
                                     timezone.utc).astimezone(
                                         ZoneInfo(buffer_post.POST_TZ))
        try:
            edit_msg(row["discord_message_id"],
                     f"queued for {loc:%-I:%M %p} ET")
        except Exception as e:
            print(f"[scq] message edit failed {row['clip_id']}: "
                  f"{e.__class__.__name__}", flush=True)
        promoted += 1
        print(f"[scq] promoted review {row['clip_id']} -> {ch['name']}, "
              f"veto window {until}", flush=True)
    return promoted


def _process_row(con, row, taken, accounts, upload, create_post, icons_fn,
                 bot_id, now, edit_msg=None):
    seen = _uploader_state(row["discord_message_id"]) if row["discord_message_id"] else None
    if seen == "inflight":            # uploader is hosting/posting; check next tick
        return False
    if isinstance(seen, tuple):       # already on Buffer: mirror into our row
        st, c_url, b_id = seen
        con.execute("UPDATE posts SET status=?, cloudinary_url=?, buffer_post_id=?"
                    " WHERE id=?", (st, c_url, str(b_id), row["id"]))
        con.commit()
        print(f"[scq] {row['clip_id']} already buffered in uploader; mirrored",
              flush=True)
        return True
    if row["status"] == "hosted":
        cap = next((a["cap_per_day"] for a in accounts
                    if a["id"] == row["channel_id"]), config.DAILY_CAP_PER_ACCOUNT)
        slot = next_slot(now, taken.get(row["channel_id"], []), cap)
        if slot is None:
            return False
        _host_and_post(con, row, upload, create_post, slot, edit_msg)
        taken.setdefault(row["channel_id"], []).append(slot)
        return True
    if row["status"] == "pending_veto":
        if not row["discord_message_id"]:
            return False
        icons = icons_fn(row["discord_message_id"])
        deadline = datetime.fromisoformat(row["veto_until"]).timestamp()
        d = veto.veto_decision(icons, now, deadline, bot_id)
        if d == "drop":
            con.execute("UPDATE posts SET status='vetoed' WHERE id=?", (row["id"],))
            con.commit()
            print(f"[scq] vetoed {row['clip_id']} (owner ❌)", flush=True)
            return True
        if d == "wait":
            return False
    if not row["channel_id"]:
        return False                  # no channel assigned yet (review rows)
    cap = next((a["cap_per_day"] for a in accounts
                if a["id"] == row["channel_id"]), config.DAILY_CAP_PER_ACCOUNT)
    slot = next_slot(now, taken.get(row["channel_id"], []), cap)
    if slot is None:
        return False                  # cap disabled: retry next tick
    _host_and_post(con, row, upload, create_post, slot, edit_msg)
    taken.setdefault(row["channel_id"], []).append(slot)
    return True


def queue_tick(con=None, upload=None, create_post=None, icons_fn=None,
               bot_id=None, now=None, channels_fn=None, scheduled_fn=None,
               edit_msg=None):
    """One pass over pending_veto/ready rows (dueAt from Buffer state), then
    promote cap-full review rows. Returns handled clip ids."""
    con = con or state.connect()
    dry = publish_dryrun()
    if upload is None:
        if dry:
            def upload(path, pid):
                print(f"[scq] PUBLISH_DRYRUN would upload {path} as {pid}", flush=True)
                return f"https://res.cloudinary.com/dryrun/video/upload/{pid}.mp4"
        else:
            upload = cloudinary_up.upload
    if create_post is None:
        def create_post(text, channel_id, video_url, due_at=None):
            return buffer_post.create_post(
                text, channel_id, video_url, due_at=due_at, dryrun=dry)
    now = now if now is not None else now_ts()
    bot_id = bot_id or up_veto._bot_id()
    edit_msg = edit_msg or post_discord_edit
    if icons_fn is None:
        def icons_fn(msg_id):
            return veto.fetch_icons(
                msg_id, os.environ["DISCORD_APPROVAL_CHANNEL"],
                os.environ["DISCORD_BOT_TOKEN"], bot_id,
                discord_poll.http_get_reactions)
    accounts = sync_accounts(channels_fn, con=con, now=now)
    taken = {}
    if scheduled_fn is None:
        if dry:
            scheduled_fn = lambda: []
        else:
            ch_ids = [a["id"] for a in accounts]
            def _default_scheduled():
                return buffer_post.cached_scheduled_posts(
                    config.BUFFER_ORG_ID, ch_ids, con=con, now=now)
            scheduled_fn = _default_scheduled
    sched = []
    try:
        sched = scheduled_fn() or []
        taken = _taken_by_channel(sched)
    except Exception as e:
        print(f"[scq] Buffer posts query failed: {e.__class__.__name__}",
              flush=True)
    sched_status = {p["id"]: p.get("status") for p in sched if p.get("id")}
    # Buffer already SENT these: mirror into our rows so slots free up again
    # (a stale 'buffered' row would block the render pick forever)
    for p in sched:
        if p.get("status") == "sent" and p.get("id"):
            con.execute("UPDATE posts SET status='sent'"
                        " WHERE status='buffered' AND buffer_post_id=?",
                        (str(p["id"]),))
    con.commit()
    handled = []
    for row in con.execute("SELECT * FROM posts WHERE status IN"
                           " ('pending_veto','ready','hosted') ORDER BY id").fetchall():
        try:
            if _process_row(con, row, taken, accounts, upload, create_post,
                            icons_fn, bot_id, now, edit_msg):
                handled.append(row["clip_id"])
        except Exception as e:
            transient = e.__class__.__name__ in (
                "HTTPError", "URLError", "TimeoutError", "BudgetExceeded")
            print(f"[scq] {row['clip_id']} {'retry' if transient else 'failed'}: "
                  f"{e.__class__.__name__}: {up_config.sanitize(str(e))[:150]}",
                  flush=True)
            if transient:
                continue
            con.execute("UPDATE posts SET status='failed', error=? WHERE id=?",
                        (e.__class__.__name__, row["id"]))
            con.commit()
    try:
        veto_after_post(con, icons_fn, bot_id, now, sched_status)
    except Exception as e:
        print(f"[scq] veto-after-post failed: {e.__class__.__name__}: "
              f"{str(e)[:150]}", flush=True)
    try:
        _promote_review(con, accounts, now, edit_msg)
    except Exception as e:
        print(f"[scq] review promotion failed: {e.__class__.__name__}: "
              f"{str(e)[:200]}", flush=True)
    try:
        from clip_engine.ops import budgets as ops_budgets
        ops_budgets.log_tick(con, now=now)
    except Exception as e:
        print(f"[scq] budget log failed: {e.__class__.__name__}", flush=True)
    return handled


def post_discord_edit(msg_id, content):
    from clip_engine.publish import discord as post_discord
    return post_discord.edit_message(msg_id, content)


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("once", "--once"):
        print(f"[scq] once: {queue_tick()}", flush=True)
        return
    print("[scq] queue loop started", flush=True)
    while True:
        try:
            queue_tick()
        except Exception as e:
            print(f"[scq] tick failed: {e.__class__.__name__}: {str(e)[:200]}",
                  flush=True)
        time.sleep(120)


if __name__ == "__main__":
    main()
