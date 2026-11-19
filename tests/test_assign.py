"""Account assignment: caps, 60-min spacing, round-robin, veto row fields."""
from datetime import datetime, timedelta, timezone

import clip_engine.publish.scheduler as assign
from clip_engine import config
from clip_engine import store as state

A = [{"id": "ch1", "cap_per_day": 2}, {"id": "ch2", "cap_per_day": 2}]


def mkcon(tmp_path):
    return state.connect(str(tmp_path / "state.db"))


def add_row(con, channel_id, minutes_ago, status="ready"):
    t = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    con.execute(
        "INSERT INTO posts (clip_id, path, channel_id, status, created_at, veto_until)"
        " VALUES (?,?,?,?,?,?)",
        (f"c{channel_id}{minutes_ago}", f"/p/{channel_id}{minutes_ago}.mp4",
         channel_id, status, t.isoformat(), t.isoformat()))
    con.commit()


def test_first_pick_round_robin_order(tmp_path):
    con = mkcon(tmp_path)
    idx, ch = assign.pick(con, A)
    assert (idx, ch["id"]) == (0, "ch1")
    con.close()


def test_respects_60min_spacing(tmp_path):
    con = mkcon(tmp_path)
    add_row(con, "ch1", 30)                      # 30 min ago: too soon
    idx, ch = assign.pick(con, A)
    assert ch["id"] == "ch2"                     # falls through to next account
    add_row(con, "ch2", 30)                      # both too soon
    assert assign.pick(con, A) == (None, None)
    con.close()


def test_respects_daily_cap(tmp_path):
    con = mkcon(tmp_path)
    add_row(con, "ch1", 200, status="buffered")   # in window, spaced out
    add_row(con, "ch1", 150, status="buffered")   # cap 2 reached for ch1
    idx, ch = assign.pick(con, A)
    assert ch["id"] == "ch2"
    add_row(con, "ch2", 200, status="buffered")
    add_row(con, "ch2", 150, status="buffered")
    assert assign.pick(con, A) == (None, None)  # all capped
    con.close()


def test_dropped_rows_do_not_count(tmp_path):
    con = mkcon(tmp_path)
    add_row(con, "ch1", 200, status="dropped")
    add_row(con, "ch1", 150, status="dropped")
    idx, ch = assign.pick(con, A)
    assert ch["id"] == "ch1" and idx == 0
    con.close()


def test_write_row_sets_pending_veto_and_veto_until(tmp_path):
    con = mkcon(tmp_path)
    clip = {"clip_id": "abc", "path": "/x.mp4", "streamer": "lacy", "views": 100,
            "comedy": 7.0, "hook": "HOOK", "text": "t", "layout": "split",
            "start": 1.0, "end": 20.0}
    row_id = assign.write_row(con, clip, "ch9", 0)
    r = dict(con.execute("SELECT * FROM posts WHERE id=?", (row_id,)).fetchone())
    assert r["status"] == "pending_veto" and r["channel_id"] == "ch9"
    until = datetime.fromisoformat(r["veto_until"])
    assert abs((until - datetime.now(timezone.utc)).total_seconds()
               - config.VETO_SECONDS) < 5
    con.close()
