"""Watchdog: services active, chat liveness, render heartbeat, Buffer failures.

sc-watchdog.timer fires sc-watchdog.service every 10 min. Each run checks that
stream-clipper, sc-queue, sc-live and uploader are active, that sc-live saw
chat messages in the last 10 min, that at least one clip was rendered in the
last 3 h (required only during 12:00-03:00 New York), and that Buffer posts
are not failing. A dead service is restarted once before it counts as broken.
On a state CHANGE only (ok->broken or broken->ok) one "[WATCHDOG]" message is
posted to #clip-approvals. Last state lives in work/watchdog.json.
"""
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from clip_engine import config
from clip_engine import store as state

SERVICES = tuple(
    s.strip() for s in os.environ.get(
        "CLIP_ENGINE_WATCH_SERVICES",
        "clip-live,clip-worker,clip-publisher",
    ).split(",") if s.strip()
)
CHAT_SERVICES = ("sc-live", "clip-live")
HEARTBEAT = os.path.join(config.WORK_DIR, "live", "lastmsg")
STATE_FILE = os.path.join(config.WORK_DIR, "watchdog.json")
CHAT_IDLE_MAX = 600            # sc-live must have seen chat within 10 min
RENDER_WINDOW_H = 3
POST_TZ = "America/New_York"
# 12:00-03:00 local: renders are only expected inside this window
RENDER_HOURS = frozenset(range(12, 24)) | {0, 1, 2}


def is_active(service):
    r = subprocess.run(["systemctl", "--user", "is-active", service],
                       capture_output=True, text=True)
    return r.stdout.strip() == "active"


def restart(service):
    return subprocess.run(["systemctl", "--user", "restart", service],
                          capture_output=True, text=True).returncode == 0


def chat_alive(now=None):
    try:
        return now - float(open(HEARTBEAT).read().strip()) < CHAT_IDLE_MAX
    except (OSError, ValueError):
        return False


def ny_hour(now):
    return datetime.fromtimestamp(now, ZoneInfo(POST_TZ)).hour


def rendered_recently(con, now):
    """Any posts row created in the last 3 h (rows are written right after a
    successful render -> implies a render happened)."""
    cutoff = now - RENDER_WINDOW_H * 3600
    for (created,) in con.execute(
            "SELECT created_at FROM posts WHERE status IN"
            " ('pending_veto','ready','review','hosted','buffered')"):
        try:
            if datetime.fromisoformat(created).timestamp() >= cutoff:
                return True
        except (TypeError, ValueError):
            continue
    return False


def buffer_failing(con, now, window=3600):
    for (created,) in con.execute(
            "SELECT created_at FROM posts WHERE status='failed'"):
        try:
            if datetime.fromisoformat(created).timestamp() >= now - window:
                return True
        except (TypeError, ValueError):
            continue
    return False


def check(con, now, dead, chat_fn=chat_alive,
          rendered_fn=rendered_recently, failing_fn=buffer_failing):
    """(broken list) given the still-dead services after restart attempts."""
    broken = [f"{s} down" for s in dead]
    live = [s for s in SERVICES if s in CHAT_SERVICES]
    if live and not chat_fn(now):
        broken.append(f"{live[0]}: no chat messages in 10 min")
    if ny_hour(now) in RENDER_HOURS and not rendered_fn(con, now):
        broken.append("no clip rendered in 3h")
    if failing_fn(con, now):
        broken.append("Buffer posts failing")
    return broken


def _load_state():
    try:
        return json.load(open(STATE_FILE))
    except Exception:
        return {"status": "ok", "restarted": []}


def run_check(now=None, con=None, active_fn=is_active, chat_fn=chat_alive,
              rendered_fn=rendered_recently, failing_fn=buffer_failing,
              restart_fn=restart, post=None):
    """One watchdog pass. Restarts a dead service once; posts to Discord only
    when the status changed. Returns (status, detail)."""
    now = now if now is not None else time.time()
    con = con or state.connect()
    st = _load_state()
    dead = [s for s in SERVICES if not active_fn(s)]
    restarted = []
    for s in dead:
        if s in st["restarted"]:
            continue                     # already tried once: broken now
        restart_fn(s)
        st["restarted"].append(s)
        restarted.append(s)
    still_dead = [s for s in SERVICES if not active_fn(s)]
    broken = check(con, now, still_dead, chat_fn, rendered_fn, failing_fn)
    status = "broken" if broken else "ok"
    detail = "; ".join(broken) if broken else (
        "restarted " + ",".join(restarted) if restarted else "all ok")
    prev_reasons = set(st.get("reasons") or [])
    new_reasons = set(broken) - prev_reasons
    recovered = st.get("status") == "broken" and status == "ok"
    if new_reasons or recovered:
        try:
            (post or _post_discord)(
                f"[WATCHDOG] {status.upper()}: {detail}")
        except Exception as e:
            print(f"[sc-watchdog] alert failed: {e.__class__.__name__}",
                  flush=True)
    st["status"] = status
    st["reasons"] = list(broken)
    st["restarted"] = [s for s in (st.get("restarted") or []) if s in still_dead]
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(st, f)
    print(f"[sc-watchdog] {status}: {detail}", flush=True)
    return status, detail


def _post_discord(content):
    from clip_engine.publish import discord as post_discord
    channel = post_discord._env("DISCORD_APPROVAL_CHANNEL")
    token = post_discord._env("DISCORD_BOT_TOKEN")
    import urllib.request
    r = urllib.request.Request(
        f"{post_discord.API}/channels/{channel}/messages",
        data=json.dumps({"content": content}).encode(),
        headers={"Authorization": "Bot " + token,
                 "Content-Type": "application/json",
                 "User-Agent": "stream-clipper/1.0"})
    status, _ = post_discord._request(r)
    print(f"[sc-watchdog] discord -> HTTP {status}", flush=True)
    return status


def main():
    run_check()
    try:
        from clip_engine.ops import retention
        n = retention.sweep()
        print(f"[sc-watchdog] retention: removed {len(n)} files", flush=True)
    except Exception as e:
        print(f"[sc-watchdog] retention failed: {e.__class__.__name__}: {e}",
              flush=True)


if __name__ == "__main__":
    main()
