"""Config: load secrets.env, DRYRUN flag, known constants."""
import os
import re
from urllib.parse import urlparse

SECRETS_PATH = "/home/zapitking/.config/gta-clipper/secrets.env"
# gta-clipper's own db (read-only for us)
CLIPPER_DB = "/home/zapitking/code/gta-clipper/state.db"
DB_PATH = os.path.join(os.path.dirname(__file__), "posts.db")
API = "https://api.buffer.com"


def load_secrets(path=SECRETS_PATH):
    """Parse KEY=VALUE lines into os.environ (like set -a; . file). Never logs values."""
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def cloudinary_conf():
    """CLOUDINARY_URL looks like CLOUDINARY_URL env varapi_key:api_secret@cloud_name."""
    url = os.environ["CLOUDINARY_URL"]
    p = urlparse(url)
    return p.hostname, p.username, p.password


def dryrun():
    return os.environ.get("DRYRUN") == "1"


def approval_channel():
    return os.environ["DISCORD_APPROVAL_CHANNEL"]


# discovered via read-only GraphQL channels query (verified 2026-11-18)
TIKTOK_CHANNEL_ID = os.environ.get("TIKTOK_CHANNEL_ID", "6afd32d7ece6dfde5f052056")
# Buffer org discovered via account { organizations { id } } (2026-11-18)
BUFFER_ORG_ID = os.environ.get("BUFFER_ORG_ID", "6afd323e388d26ff2df26161")
HASHTAGS = "#gta #gta5 #shorts #fyp"


def post_text(hook, credit=None):
    credit = (credit or "").strip()
    return f"{hook} | {credit} {HASHTAGS}" if credit else f"{hook} {HASHTAGS}"


def sanitize(msg):  # keep secrets out of anything we print or log
    out = msg
    for k in ("BUFFER_API_KEY", "DISCORD_BOT_TOKEN"):
        v = os.environ.get(k)
        if v:
            out = out.replace(v, "***")
    _, _, sec = cloudinary_conf() if "CLOUDINARY_URL" in os.environ else (None, None, None)
    if sec:
        out = out.replace(sec, "***")
    return re.sub(r"Bearer [A-Za-z0-9_\-.]+", "Bearer ***", out)
