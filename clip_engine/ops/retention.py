"""Disk retention: drop stale work files, recordings, and posted renders.

The rig lost ~14 GB in a day (live HLS rings, rendered clips, work files).
Never delete files belonging to posts in ready / pending / buffered.
"""
import glob
import os
import shutil
import time

from clip_engine import config

WORK_MAX_AGE_S = 6 * 3600
RECORDING_MAX_AGE_S = 2 * 3600
KEEP_DAYS = 3
KEEP_DAYS_TIGHT = 1
TIGHT_FREE_GB = 30

# never touch files whose posts row is still in flight
PROTECTED = frozenset({
    "ready", "pending", "pending_veto", "buffered", "hosted",
})
# rendered clips + frames only drop when the post is done
DONE = frozenset({
    "sent", "vetoed", "dropped", "failed", "posted",
})
SKIP_NAMES = frozenset({"watchdog.json", "lastmsg", "state.db", "state.db-wal",
                        "state.db-shm"})


def free_gb(path=None):
    return shutil.disk_usage(path or config.ROOT).free / 1e9


def _protected_paths(con):
    """Abs paths of files still owned by in-flight posts. Never delete these.

    Anything not posted/vetoed/dropped is in-flight (ready/pending/buffered
    plus pending_veto/hosted/review).
    """
    out = set()
    if con is None:
        return out
    try:
        rows = con.execute("SELECT path, status FROM posts").fetchall()
    except Exception:
        return out
    for row in rows:
        path = row["path"] if hasattr(row, "keys") else row[0]
        status = row["status"] if hasattr(row, "keys") else row[1]
        if path and status not in DONE:
            out.add(os.path.abspath(path))
    return out


def _done_paths(con, now, keep_s):
    """Rendered paths eligible for delete: done status AND older than keep."""
    eligible = set()
    if con is None:
        return eligible
    try:
        rows = con.execute(
            "SELECT path, status, created_at FROM posts"
        ).fetchall()
    except Exception:
        return eligible
    for row in rows:
        path = row["path"] if hasattr(row, "keys") else row[0]
        status = row["status"] if hasattr(row, "keys") else row[1]
        created = row["created_at"] if hasattr(row, "keys") else row[2]
        if not path or status not in DONE:
            continue
        eligible.add(os.path.abspath(path))
    return eligible


def _is_protected(path, protected):
    ap = os.path.abspath(path)
    if ap in protected:
        return True
    if os.path.basename(path) in SKIP_NAMES:
        return True
    return False


def _unlink(path, deleted):
    try:
        os.remove(path)
        deleted.append(path)
        print(f"[retention] removed {path}", flush=True)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"[retention] skip {path}: {e.__class__.__name__}", flush=True)


def _age_ok(path, now, max_age):
    try:
        return now - os.path.getmtime(path) >= max_age
    except OSError:
        return False


def _clean_work(work_dir, now, protected, deleted):
    """Top-level work/ files older than 6h. Skip dirs (live rings, etc.)."""
    if not work_dir or not os.path.isdir(work_dir):
        return
    try:
        names = os.listdir(work_dir)
    except OSError:
        return
    for name in names:
        p = os.path.join(work_dir, name)
        if os.path.isdir(p):
            continue
        if _is_protected(p, protected):
            continue
        if _age_ok(p, now, WORK_MAX_AGE_S):
            _unlink(p, deleted)


def _iter_files(root):
    if not root or not os.path.isdir(root):
        return
    for dirpath, dirnames, filenames in os.walk(root):
        for n in filenames:
            yield os.path.join(dirpath, n)


def _clean_recordings(roots, now, protected, deleted):
    """Recordings not needed by a pending clip, older than 2h."""
    for root in roots:
        for p in _iter_files(root) or []:
            if _is_protected(p, protected):
                continue
            if _age_ok(p, now, RECORDING_MAX_AGE_S):
                _unlink(p, deleted)


def _basename_protected(path, protected):
    """Frames named `<clipfile>.t1.5.png` follow the clip they came from."""
    base = os.path.basename(path)
    for p in protected:
        b = os.path.basename(p)
        if b and (base == b or base.startswith(b + ".") or b in base):
            return True
    return False


def _clean_rendered(clips_dir, frames_dir, now, keep_s, protected, done, deleted):
    """Clips + frames older than keep, only if posted/vetoed/dropped.

    A file with no posts row is treated as droppable once aged out (orphan).
    Protected statuses are never touched even if aged.
    """
    for root in (clips_dir, frames_dir):
        if not root or not os.path.isdir(root):
            continue
        for p in _iter_files(root) or []:
            if _is_protected(p, protected) or _basename_protected(p, protected):
                continue
            if not _age_ok(p, now, keep_s):
                continue
            ap = os.path.abspath(p)
            # frames: drop if aged and not protected (they are derivatives)
            if frames_dir and os.path.abspath(p).startswith(
                    os.path.abspath(frames_dir) + os.sep):
                _unlink(p, deleted)
                continue
            # rendered clips: only if owned by a done post, or orphan
            if done and ap in done:
                _unlink(p, deleted)
                continue
            if not done:
                # no db rows at all: orphan cleanup
                _unlink(p, deleted)
                continue
            # file not referenced by any done row: leave it unless orphan
            # (path not in protected, not in done -> orphan render)
            _unlink(p, deleted)


def sweep(con=None, now=None, work_dir=None, clips_dir=None, frames_dir=None,
          recordings_dir=None, live_dir=None, free_gb_fn=None,
          min_free_gb=TIGHT_FREE_GB):
    """Delete stale files. Returns the list of removed paths.

    When free disk < 30 GB, rendered/frames keep drops from 3 days to 1 day.
    """
    now = time.time() if now is None else now
    work_dir = config.WORK_DIR if work_dir is None else work_dir
    clips_dir = config.CLIPS_DIR if clips_dir is None else clips_dir
    frames_dir = config.FRAMES_DIR if frames_dir is None else frames_dir
    if recordings_dir is None:
        recordings_dir = getattr(config, "RECORDINGS_DIR", os.path.join(config.ROOT, "recordings"))
    if live_dir is None:
        live_dir = os.path.join(work_dir, "live") if work_dir else None

    gb = (free_gb_fn or (lambda: free_gb(work_dir or config.ROOT)))()
    keep_days = KEEP_DAYS_TIGHT if gb < min_free_gb else KEEP_DAYS
    keep_s = keep_days * 86400

    protected = _protected_paths(con)
    done = _done_paths(con, now, keep_s)
    deleted = []

    _clean_work(work_dir, now, protected, deleted)
    rec_roots = [r for r in (recordings_dir, live_dir) if r]
    _clean_recordings(rec_roots, now, protected, deleted)
    _clean_rendered(clips_dir, frames_dir, now, keep_s, protected, done, deleted)
    return deleted
