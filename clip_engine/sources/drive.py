import json, os, shutil, subprocess
from clip_engine import gta_config as config
from clip_engine import gta_db as db

VIDEO_EXT = (".mp4", ".mkv", ".mov")


def list_source(source):
    if os.path.isdir(source):
        return [os.path.join(root, f) for root, _, files in os.walk(source)
                for f in files if f.lower().endswith(VIDEO_EXT)]
    r = subprocess.run(["rclone", "lsjson", "-R", source], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"source unavailable: {source}: {r.stderr.strip()}")
    return [os.path.join(source, e["Path"]) for e in json.loads(r.stdout or "[]")
            if e["Path"].lower().endswith(VIDEO_EXT)]


def ingest(con):
    srcs = list_source(config.SOURCE)
    for s in srcs:
        db.add_job(con, s)
    return srcs


def free_gb():
    return shutil.disk_usage("/home").free / 1e9


def fetch(con, jid, work_dir):
    src = con.execute("SELECT src FROM jobs WHERE id=?", (jid,)).fetchone()[0]
    if free_gb() < config.MIN_FREE_GB:
        raise RuntimeError(f"low disk: {free_gb():.1f}GB < {config.MIN_FREE_GB}GB minimum")
    dst = os.path.join(work_dir, jid + os.path.splitext(src)[1].lower())
    if os.path.exists(src):
        shutil.copy2(src, dst)
    else:
        r = subprocess.run(["rclone", "copyto", src, dst], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"rclone copyto failed: {r.stderr.strip()}")
    return dst
