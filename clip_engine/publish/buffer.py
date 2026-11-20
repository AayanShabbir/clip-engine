"""Buffer createPost via GraphQL. Docs: developers.buffer.com/examples/create-video-post
- POST https://api.buffer.com, Authorization: Bearer, JSON {query}
- assets: [{video: {url, metadata: {thumbnailOffset}}}]; url must be public HTTPS
- always select PostActionSuccess and MutationError

Call budget (ops.budgets): 600/24h, 150/15min. Channel list cached 6h;
scheduled/sent posts mirrored at most every 30 min; non-essential calls are
skipped when x-ratelimit-remaining < 60; 429 sleeps until retry-after.
"""
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from clip_engine.publish import uploader_config as config
from clip_engine.ops import budgets

# shared scheduling policy (sc/queue.py and uploader main.py both use it)
POST_TZ = "America/New_York"
POST_WINDOW_START, POST_WINDOW_END = 9, 2    # 09:00-02:00 local (owner decision)
LEAD_MIN = 10                  # dueAt >= now + 10 min
SPACING_MIN = 90               # default; POST_SPACING_MIN env overrides in next_slot
DAILY_CAP = int(os.environ.get("DAILY_CAP_PER_ACCOUNT", "10"))

_urlopen = urllib.request.urlopen
_sleep = time.sleep

MUTATION = """mutation CreatePost {
  createPost(input: {text: %(text)s channelId: %(channelId)s
    schedulingType: automatic mode: %(mode)s%(dueAt)s
    assets: [{video: {url: %(url)s metadata: {thumbnailOffset: 2000}}}] }
  ) { ... on PostActionSuccess { post { id text dueAt } }
      ... on MutationError { message } } }"""

EDIT_MUTATION = """mutation EditPost {
  editPost(input: {id: %(postId)s dueAt: %(dueAt)s
    mode: customScheduled schedulingType: automatic})
  { ... on PostActionSuccess { post { id status dueAt } }
      ... on MutationError { message } } }"""

POSTS_QUERY = """query {
  posts(first: %(first)s, after: %(after)s, input: {organizationId: %(orgId)s
    filter: {channelIds: %(channelIds)s status: [scheduled, sent]}})
  { edges { cursor node { id text status dueAt channelId } }
    pageInfo { hasNextPage endCursor } } }"""


def build_payload(text, channel_id, video_url, due_at=None):
    q = MUTATION % {"text": json.dumps(text),
                    "channelId": json.dumps(channel_id),
                    "url": json.dumps(video_url),
                    # explicit dueAt -> customScheduled; None -> Buffer's queue
                    "mode": "customScheduled" if due_at else "addToQueue",
                    "dueAt": (", dueAt: " + json.dumps(due_at)) if due_at else ""}
    return {"query": q}


def render_request(payload):
    return {"method": "POST", "url": config.API,
            "headers": {"Content-Type": "application/json",
                        "Authorization": "Bearer ***"},
            "body": payload}


def send(payload):
    budgets.prepare_send(sleeper=_sleep)
    req = urllib.request.Request(config.API, data=json.dumps(payload).encode(), headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + config.require_secret("BUFFER_API_KEY")})
    last_err = None
    for attempt in range(2):
        try:
            with _urlopen(req, timeout=120) as r:
                budgets.note_headers(getattr(r, "headers", None))
                try:
                    budgets.increment()
                except Exception:
                    pass
                return json.load(r)
        except urllib.error.HTTPError as e:
            budgets.note_headers(getattr(e, "headers", None))
            try:
                budgets.increment()
            except Exception:
                pass
            if e.code == 429 and attempt == 0:
                wait = budgets.RATE.get("retry_after") or 1
                _sleep(max(0, int(wait)))
                last_err = e
                continue
            raise
    if last_err:
        raise last_err
    raise RuntimeError("buffer send failed")


def create_post(text, channel_id, video_url, due_at=None, dryrun=False):
    payload = build_payload(text, channel_id, video_url, due_at=due_at)
    if dryrun:
        print("[buffer] DRYRUN would send:")
        print(json.dumps(render_request(payload), indent=2))
        return None
    data = send(payload)
    if data.get("data", {}).get("createPost", {}).get("post"):
        return data["data"]["createPost"]["post"]["id"]
    raise RuntimeError("createPost failed: " + json.dumps(data.get("errors", data)))


def channels(organization_id):
    """Read-only channels query (not gated by DRYRUN). Uncached primitive."""
    q = ('query { channels(input: {organizationId: "%s"}) { id service displayName } }'
         % organization_id)
    data = send({"query": q})
    return data.get("data", {}).get("channels")


def cached_channels(organization_id, con=None, now=None, force=False):
    """TikTok channel list, cached 6h. Skipped when remaining < 60 (stale ok)."""
    con = con or budgets.connection()
    now = time.time() if now is None else now
    hit = budgets.cache_get_json(con, "buffer.channels", budgets.CHANNELS_TTL_S, now=now)
    if hit is not None and not force:
        return hit
    stale = None
    row = budgets.kv_get(con, "buffer.channels")
    if row and row["value"]:
        try:
            stale = json.loads(row["value"])
        except (TypeError, ValueError):
            stale = None
    if not force and stale is not None and budgets.remaining_low():
        return stale
    data = channels(organization_id)
    if data is not None:
        budgets.cache_set_json(con, "buffer.channels", data, now=now)
    return data if data is not None else stale


def edit_post(post_id, due_at):
    """Move a scheduled post to a new dueAt (ISO 8601 UTC). The post was
    created addToQueue: dueAt alone is ignored, the mode must switch too."""
    q = EDIT_MUTATION % {"postId": json.dumps(post_id), "dueAt": json.dumps(due_at)}
    data = send({"query": q})
    p = data.get("data", {}).get("editPost", {}).get("post")
    if p:
        return p
    raise RuntimeError("editPost failed: " + json.dumps(data.get("errors", data)))


def scheduled_posts(organization_id, channel_ids, first=50):
    """Scheduled + sent posts for these channels: the taken dueAt slots.

    Pages until hasNextPage is false. A truncated page raises so the tick
    skips instead of scheduling from an incomplete set.
    """
    out, after = [], None
    while True:
        q = POSTS_QUERY % {"first": first, "after": json.dumps(after),
                           "orgId": json.dumps(organization_id),
                           "channelIds": json.dumps(channel_ids)}
        data = send({"query": q})
        conn = (data.get("data") or {}).get("posts") or {}
        edges = conn.get("edges") or []
        out.extend(e["node"] for e in edges if e.get("node"))
        info = conn.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return out
        after = info.get("endCursor")
        if not after and edges:
            after = edges[-1].get("cursor")
        if not after:
            raise RuntimeError("truncated scheduled posts page")


def cached_scheduled_posts(organization_id, channel_ids, first=50,
                           con=None, now=None, force=False):
    """Mirror sent/scheduled posts at most every 30 min.

    Skipped (stale cache) when remaining < 60. Empty cache still fetches once
    so dueAt has something to work with.
    """
    con = con or budgets.connection()
    now = time.time() if now is None else now
    key = "buffer.scheduled_posts:" + ",".join(sorted(channel_ids or []))
    hit = budgets.cache_get_json(con, key, budgets.MIRROR_INTERVAL_S, now=now)
    if hit is not None and not force:
        return hit
    stale = None
    row = budgets.kv_get(con, key)
    if row and row["value"]:
        try:
            stale = json.loads(row["value"])
        except (TypeError, ValueError):
            stale = None
    if not force and stale is not None and budgets.remaining_low():
        return stale
    data = scheduled_posts(organization_id, channel_ids, first=first)
    if data is not None:
        budgets.cache_set_json(con, key, data, now=now)
    return data if data is not None else (stale or [])


def next_slot(now, taken, cap=None, lead=None, spacing=None, tz=None):
    """Earliest dueAt (aware UTC datetime) for one post on a channel.

    taken: existing scheduled/sent dueAt datetimes on that channel (Buffer).
    Rules: >= now+lead, >= spacing after every taken slot, inside the
    10:00-02:00 local window, and the rolling-24h cap must not be exceeded
    (full day -> jump to the next window start). None only if cap <= 0.
    """
    cap = DAILY_CAP if cap is None else cap
    lead = LEAD_MIN if lead is None else lead
    if spacing is None:
        spacing = int(os.environ.get("POST_SPACING_MIN", str(SPACING_MIN)))
    if cap <= 0:
        return None
    tzobj = ZoneInfo(tz or POST_TZ)
    t = datetime.fromtimestamp(now + lead * 60, timezone.utc)
    while True:
        if taken:
            t = max(t, max(taken) + timedelta(minutes=spacing))
        loc = t.astimezone(tzobj)
        if not (loc.hour >= POST_WINDOW_START or loc.hour < POST_WINDOW_END):
            # 02:00-10:00 local is quiet hours: move to that day's 10:00
            t = loc.replace(hour=POST_WINDOW_START, minute=0, second=0,
                            microsecond=0).astimezone(timezone.utc)
            continue
        n = sum(1 for x in taken if t - timedelta(hours=24) < x <= t)
        if n >= cap:
            t = (loc + timedelta(days=1)).replace(
                hour=POST_WINDOW_START, minute=0, second=0, microsecond=0
                ).astimezone(timezone.utc)
            continue
        return t


def due_for_channel(channel_id, cap=None, now=None, extra_taken=()):
    """Explicit dueAt (ISO string) for the next post on channel_id, picked
    from Buffer's scheduled+sent posts. Shared by sc.queue and uploader."""
    if now is None:
        now = datetime.now(timezone.utc).timestamp()
    taken = list(extra_taken)
    for p in cached_scheduled_posts(config.BUFFER_ORG_ID, [channel_id], now=now) or []:
        due = p.get("dueAt")
        if due:
            taken.append(datetime.fromisoformat(due.replace("Z", "+00:00")))
    slot = next_slot(now, taken, cap=cap)
    return slot.strftime("%Y-%m-%dT%H:%M:%S.000Z") if slot else None
