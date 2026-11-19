"""Auto-discover GTA VI streamers via Twitch GQL, merge into watchlist."""
import json
import os
import urllib.request

from clip_engine import config

GQL_URL = "https://gql.twitch.tv/gql"
GQL_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
QUERY = ('query { game(name: "Grand Theft Auto VI") { viewersCount '
         'streams(first: 100) { edges { node { broadcaster { login } '
         'viewersCount language title } } } } }')
MIN_VIEWERS = 3000
KICK_URL = "https://kick.com/api/v2/categories/grand-theft-auto-vi"


def gql_streams():
    req = urllib.request.Request(
        GQL_URL, data=json.dumps([{"query": QUERY}]).encode(),
        headers={"Client-Id": GQL_CLIENT_ID, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read())
    nodes = d[0]["data"]["game"]["streams"]["edges"]
    out = []
    for e in nodes:
        n = e["node"]
        out.append({"login": n["broadcaster"]["login"],
                    "viewers": n["viewersCount"], "language": n["language"],
                    "title": n["title"] or ""})
    return out


def kick_streams():
    """Kick discovery; Cloudflare/404 blocks it -> 'kick blocked', Twitch-only."""
    try:
        req = urllib.request.Request(
            KICK_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read())
        return d
    except Exception as e:
        print(f"[sc] kick blocked ({e.__class__.__name__}); Twitch-only",
              flush=True)
        return None


def eligible(streams):
    out = []
    for s in streams:
        if (s["language"] == "EN" and s["viewers"] >= MIN_VIEWERS
                and "early access" not in s["title"].lower()):
            out.append(s)
    out.sort(key=lambda s: -s["viewers"])
    return out


def update_watchlist(path=None, now=None):
    """Campaign streamers first, then auto-discovered top EN streams. Respects exclude.txt."""
    path = path or config.WATCHLIST
    excl = os.path.join(os.path.dirname(path), "exclude.txt")
    excluded = set()
    if os.path.exists(excl):
        excluded = {l.strip().lower() for l in open(excl)
                    if l.strip() and not l.startswith("#")}
    campaign = [l.strip() for l in open(path)
                if l.strip() and not l.startswith("#")]
    streams = gql_streams()
    kick_streams()
    auto = [s["login"] for s in eligible(streams)
            if s["login"] not in excluded]
    merged = []
    for login in campaign + [a for a in auto if a not in campaign]:
        if login.lower() not in excluded and login not in merged:
            merged.append(login)
    with open(path, "w") as f:
        f.write("# campaign streamers (always) + auto-discovered GTA VI EN >= 3000 viewers\n")
        f.writelines(login + "\n" for login in merged)
    print(f"[sc] discover: {len(streams)} live GTA VI streams, "
          f"{len(auto)} eligible; watchlist {len(campaign)}->"
          f"{len(merged)} streamers", flush=True)
    return merged
