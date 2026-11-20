"""Twitch clip ingest: GQL listing of last-24h clips per watchlist streamer,
filter + dedupe. yt-dlp is used only for downloading."""
import calendar
import json
import math
import os
import subprocess
import time
import urllib.request

from clip_engine import config
from clip_engine.sources.twitch_discover import GQL_CLIENT_ID
from clip_engine.sources.twitch_discover import GQL_URL

# top-20 last-24h clips per user, sorted by views (GQL default order);
# adding sort: VIEWS_DESC to criteria returns 'service error' — leave it out
CLIPS_QUERY = ('query {{ user(login: "{login}") {{ clips(first: 20, '
               'criteria: {{period: LAST_DAY}}) {{ edges {{ node {{ id slug title '
               'viewCount durationSeconds createdAt game {{ name }} }} }} }} }} }}')


def read_watchlist(path=None):
    p = path or config.WATCHLIST
    if not os.path.exists(p):
        return []
    return [l.strip() for l in open(p) if l.strip() and not l.startswith("#")]


def list_clip_lines(streamer, timeout=120):
    """Flat listing lines 'id|url|title|views|duration|timestamp' (24h range)."""
    url = f"https://www.twitch.tv/{streamer}/clips?filter=clips&range=24hr"
    fmt = "%(id)s|%(url)s|%(title)s|%(view_count)s|%(duration)s|%(timestamp)s"
    r = subprocess.run(["yt-dlp", "--no-warnings", "--flat-playlist", "--print", fmt, url],
                       capture_output=True, text=True, timeout=timeout)
    return [l for l in r.stdout.splitlines() if l.count("|") >= 5]


def parse_lines(lines, streamer, now=None):
    now = now if now is not None else time.time()
    out = []
    for l in lines:
        parts = l.split("|", 5)
        if len(parts) < 6:
            continue
        cid, url, title, views, dur, ts = parts
        try:
            views = int(views) if views != "NA" else None
            dur = float(dur) if dur != "NA" else None
            ts = int(float(ts)) if ts != "NA" else None
        except ValueError:
            continue
        out.append({"id": cid, "streamer": streamer, "title": title, "url": url,
                    "views": views, "duration": dur, "listed_at": ts,
                    "first_seen": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))})
    return out


def gql_batch(body, timeout=60):
    """One GQL POST with a JSON array of queries (batched users)."""
    req = urllib.request.Request(
        GQL_URL, data=json.dumps(body).encode(),
        headers={"Client-Id": GQL_CLIENT_ID, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def parse_gql(data, streamers, now=None):
    """Parse a batch GQL response into clip rows (same shape as parse_lines)."""
    now = now if now is not None else time.time()
    out = []
    for s, res in zip(streamers, data):
        try:
            edges = res["data"]["user"]["clips"]["edges"]
        except (KeyError, TypeError, IndexError):
            continue
        for e in edges:
            n = e["node"]
            try:
                ts = int(calendar.timegm(
                    time.strptime(n["createdAt"], "%Y-%m-%dT%H:%M:%SZ")))
            except (KeyError, ValueError, TypeError):
                continue
            game = (n.get("game") or {}).get("name")
            out.append({"id": str(n["id"]), "streamer": s, "title": n.get("title"),
                        "url": f"https://clips.twitch.tv/{n['slug']}",
                        "views": n.get("viewCount"), "duration": n.get("durationSeconds"),
                        "listed_at": ts, "category": game,
                        "first_seen": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))})
    return out


def gql_clip_rows(streamers, batch=10):
    """Top-20 last-24h clips per streamer, users batched ~10 per POST."""
    out = []
    for i in range(0, len(streamers), batch):
        chunk = streamers[i:i + batch]
        body = [{"query": CLIPS_QUERY.format(login=s)} for s in chunk]
        try:
            data = gql_batch(body)
        except Exception as e:
            print(f"[sc] gql batch {chunk[0]}+{len(chunk)} failed: "
                  f"{e.__class__.__name__}: {str(e)[:120]}", flush=True)
            continue
        out.extend(parse_gql(data, chunk))
    return out


def is_gta_vi_name(name):
    return bool(name and "grand theft auto vi" in name.lower())


def rank_score(row, campaign):
    """Rank key: live chat-spike clips first (a confirmed laugh moment beats
    any view count), then views, 1.5x for campaign streamers in watchlist.txt."""
    try:
        if row["source"] == "live":
            return float("inf")
    except (KeyError, IndexError):        # sqlite3.Row / dict without source
        pass
    views = row["views"] or 0
    if row["streamer"] in campaign:
        return views * 1.5
    return views


def rank_candidates(rows, campaign):
    return sorted(rows, key=lambda r: -rank_score(r, campaign))


def filter_basic(rows, now=None):
    """Duration 8-60s and listed within last 24h. Returns (ok, dropped[(row, reason)])."""
    now = now if now is not None else time.time()
    ok, dropped = [], []
    for r in rows:
        dur = r.get("duration")
        ts = r.get("listed_at")
        if dur is None or dur < config.MIN_DUR or dur > config.MAX_DUR:
            dropped.append((r, f"duration {dur}"))
        elif ts is None or ts < now - 86400:
            dropped.append((r, f"older than 24h ({ts})"))
        else:
            ok.append(r)
    return ok, dropped


def clip_category(url, timeout=90):
    """Full metadata for one clip; returns categories list (may be [])."""
    r = subprocess.run(["yt-dlp", "-J", "--no-warnings", url],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        return None
    try:
        d = json.loads(r.stdout)
    except json.JSONDecodeError:
        return None
    return d.get("categories") or []


def is_gta_vi(cats):
    return any(c and "grand theft auto vi" in c.lower() for c in cats)


def comedy_score(transcript, views=None):
    """LLM comedy score 0-10 + content flags on a whisper transcript.
    v3: anchored scale — the vague 'rate this 0-10' prompt made the model
    never exceed 6 (207 clips scored, max 6.0), which starves the owner's
    comedy >= 7 bar entirely."""
    from clip_engine.pick import comedy as llm
    from clip_engine.safety import masks
    base = {"comedy": None, "slurs": True, "sexual": True}
    j = llm.ask_json(
        "Score this Twitch clip transcript as a funny moment for a viral "
        "TikTok clip page.\n"
        "Scale: 9-10 insanely funny (chat dying, instant replay, viral on its "
        "own); 7-8 genuinely hilarious, stands alone with no context; 5-6 "
        "mildly amusing; 0-4 not funny. Judge how hard the moment LANDS, not "
        "how much is said - short explosive reactions score high. Use the "
        "full range.\n"
        "Answer JSON only: {\"comedy\": <0-10 may be a decimal like 7.5>, "
        "\"slurs\": true/false (slurs or hate speech), "
        "\"sexual\": true/false (sexual content), "
        "\"has_speech\": true/false (any spoken words at all)}.\n"
        f"Transcript: {transcript[:900]}", fallback=None)
    if j and isinstance(j.get("comedy"), (int, float)):
        base["comedy"] = max(0.0, min(10.0, float(j["comedy"])))
        base["slurs"] = bool(j.get("slurs", False)) or masks.has_slur(transcript)
        base["sexual"] = bool(j.get("sexual"))
        base["has_speech"] = bool(j.get("has_speech", True))
        return base
    return {"comedy": None, "slurs": True, "sexual": True}


def total_score(views, comedy):
    if not views:
        views = 1
    return math.log10(max(views, 1)) + comedy
