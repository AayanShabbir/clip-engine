"""Friends Drive / local folder source through the main clips pipeline."""
import hashlib
import json
import os
import shutil
import subprocess
import time

from clip_engine import config
from clip_engine import store as state

SOURCE = os.environ.get("CLIPPER_SOURCE", "gdrive:GTA6 Clips")
VIDEO_EXT = (".mp4", ".mkv", ".mov")


def list_source(source=None):
    source = source or SOURCE
    if os.path.isdir(source):
        return [os.path.join(r, f) for r, _, files in os.walk(source)
                for f in files if f.lower().endswith(VIDEO_EXT)]
    r = subprocess.run(["rclone", "lsjson", "-R", source],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"source unavailable: {source}: {r.stderr.strip()}")
    return [os.path.join(source, e["Path"]) for e in json.loads(r.stdout or "[]")
            if e["Path"].lower().endswith(VIDEO_EXT)]


def fetch_to_work(src, clip_id):
    os.makedirs(config.WORK_DIR, exist_ok=True)
    dst = os.path.join(config.WORK_DIR, clip_id + os.path.splitext(src)[1].lower())
    if os.path.exists(src):
        shutil.copy2(src, dst)
        return dst
    r = subprocess.run(["rclone", "copyto", src, dst],
                       capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(dst):
        raise RuntimeError(f"rclone copyto failed: {r.stderr.strip()}")
    return dst


def ingest(con=None, source=None):
    """Insert Drive files as candidate clips in the main state.db."""
    con = con or state.connect()
    rows = []
    now = int(time.time())
    for s in list_source(source):
        cid = "drive_" + hashlib.sha1(s.encode()).hexdigest()[:16]
        rows.append({
            "id": cid, "streamer": "friends", "title": os.path.basename(s),
            "url": s, "views": 0, "listed_at": now,
            "category": "Grand Theft Auto VI", "source": "drive",
        })
    if rows:
        state.mark_clips(con, rows, "candidate")
    return rows
