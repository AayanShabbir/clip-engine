"""Retention sweeper tests: temp dir only, never the live work tree."""
import os
import time

import pytest

from clip_engine import store as state
from clip_engine.ops import retention


NOW = 1_700_000_000.0


@pytest.fixture
def tree(tmp_path):
    work = tmp_path / "work"
    clips = tmp_path / "clips"
    frames = tmp_path / "frames"
    rec = tmp_path / "recordings"
    live = work / "live" / "streamer"
    for d in (work, clips, frames, rec, live):
        d.mkdir(parents=True, exist_ok=True)
    con = state.connect(str(tmp_path / "state.db"))
    return {
        "con": con, "tmp": tmp_path, "work": work, "clips": clips,
        "frames": frames, "rec": rec, "live": live,
    }


def _touch(path, age_s, now=NOW, data=b"x"):
    path.write_bytes(data)
    os.utime(path, (now - age_s, now - age_s))
    return str(path)


def _sweep(t, free=50.0, **kw):
    return retention.sweep(
        con=t["con"], now=NOW,
        work_dir=str(t["work"]),
        clips_dir=str(t["clips"]),
        frames_dir=str(t["frames"]),
        recordings_dir=str(t["rec"]),
        live_dir=str(t["live"]),
        free_gb_fn=lambda: free,
        **kw)


def _insert(con, clip_id, path, status, created="2026-01-01T00:00:00+00:00"):
    con.execute(
        "INSERT INTO posts (clip_id, path, status, created_at)"
        " VALUES (?, ?, ?, ?)", (clip_id, path, status, created))
    con.commit()


def test_work_files_older_than_6h_deleted(tree):
    old = _touch(tree["work"] / "stale.mp4", 7 * 3600)
    new = _touch(tree["work"] / "fresh.mp4", 1 * 3600)
    wd = _touch(tree["work"] / "watchdog.json", 9 * 3600)
    gone = _sweep(tree)
    assert old in gone and not os.path.exists(old)
    assert os.path.exists(new) and os.path.exists(wd)


def test_recordings_older_than_2h_unless_pending(tree):
    stale = _touch(tree["rec"] / "old.ts", 3 * 3600)
    live_old = _touch(tree["live"] / "seg_1.ts", 3 * 3600)
    needed = _touch(tree["rec"] / "keep.ts", 5 * 3600)
    fresh = _touch(tree["rec"] / "new.ts", 30 * 60)
    _insert(tree["con"], "c1", needed, "pending_veto")
    gone = set(_sweep(tree))
    assert stale in gone and live_old in gone
    assert needed not in gone and os.path.exists(needed)
    assert os.path.exists(fresh)


def test_never_touch_ready_pending_buffered(tree):
    ready = _touch(tree["clips"] / "ready.mp4", 10 * 86400)
    pending = _touch(tree["clips"] / "pending.mp4", 10 * 86400)
    buffered = _touch(tree["clips"] / "buffered.mp4", 10 * 86400)
    _insert(tree["con"], "r", ready, "ready")
    _insert(tree["con"], "p", pending, "pending")
    _insert(tree["con"], "b", buffered, "buffered")
    gone = _sweep(tree, free=10.0)   # tight 1-day window would otherwise drop
    assert gone == []
    assert os.path.exists(ready) and os.path.exists(pending) and os.path.exists(buffered)
    # rows themselves unchanged
    rows = {r["clip_id"]: r["status"]
            for r in tree["con"].execute("SELECT clip_id, status FROM posts")}
    assert rows == {"r": "ready", "p": "pending", "b": "buffered"}


def test_rendered_and_frames_3_days_if_posted(tree):
    posted = _touch(tree["clips"] / "sent.mp4", 4 * 86400)
    vetoed = _touch(tree["clips"] / "veto.mp4", 4 * 86400)
    recent = _touch(tree["clips"] / "newsent.mp4", 1 * 86400)
    frame = _touch(tree["frames"] / "sent.mp4.t1.5.png", 4 * 86400)
    _insert(tree["con"], "s", posted, "sent")
    _insert(tree["con"], "v", vetoed, "vetoed")
    _insert(tree["con"], "n", recent, "sent")
    gone = set(_sweep(tree, free=50.0))
    assert posted in gone and vetoed in gone and frame in gone
    assert os.path.exists(recent)


def test_tight_limits_when_free_under_30gb(tree):
    two_day = _touch(tree["clips"] / "oldish.mp4", 2 * 86400)
    _insert(tree["con"], "x", two_day, "sent")
    # plenty of disk: 3-day keep, 2-day file stays
    gone = _sweep(tree, free=40.0)
    assert two_day not in gone and os.path.exists(two_day)
    # under 30 GB: 1-day keep, same file drops
    gone = _sweep(tree, free=10.0)
    assert two_day in gone and not os.path.exists(two_day)
