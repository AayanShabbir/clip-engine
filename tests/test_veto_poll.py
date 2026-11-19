"""veto_poll glue: ❌ drops, ✅ fast-tracks, deadline pass auto-queues to posts.db."""
import sys
import os
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/home/zapitking/code")
sys.path.insert(0, "/home/zapitking/code/stream-clipper")

import pytest

from clip_engine.publish import veto_poll
from clip_engine.publish import scheduler as assign
from clip_engine import store as state

SC_DB = None
UP_DB = None


@pytest.fixture
def dbs(tmp_path, monkeypatch):
    global SC_DB, UP_DB
    SC_DB = str(tmp_path / "state.db")
    UP_DB = str(tmp_path / "posts.db")
    sc_con = state.connect(SC_DB)
    from clip_engine.publish import uploader_db as db
    up_con = db.connect(UP_DB)
    # pending_veto row whose deadline already passed
    past = (datetime.now(timezone.utc) - timedelta(minutes=50)).isoformat()
    sc_con.execute(
        "INSERT INTO posts (clip_id, path, hook, text, channel_id, status,"
        " veto_until, created_at, discord_message_id)"
        " VALUES ('clip1','/c/clip1.mp4','HOOK','t1','chA','pending_veto',?,?,?)",
        (past, past, "msg1"))
    sc_con.commit()
    monkeypatch.setattr(veto_poll, "_bot_id", lambda: "999")
    yield sc_con, up_con
    sc_con.close()
    up_con.close()


def test_deadline_pass_queues_with_channel_and_text(dbs):
    sc_con, up_con = dbs
    queued = veto_poll.poll_veto(sc_con=sc_con, up_con=up_con,
                                 messages={"msg1": {"cross": [], "check": []}})
    assert queued == ["clip1"]
    row = dict(up_con.execute("SELECT * FROM posts").fetchone())
    assert row["status"] == "queued" and row["channel_id"] == "chA"
    assert row["text"] == "t1" and row["clip_path"] == "/c/clip1.mp4"
    assert dict(sc_con.execute("SELECT status FROM posts WHERE clip_id='clip1'"
                               ).fetchone())["status"] == "ready"


def test_cross_drops_within_window(dbs):
    sc_con, up_con = dbs
    sc_con.execute("UPDATE posts SET veto_until=? WHERE clip_id='clip1'",
                   ((datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),))
    sc_con.commit()
    queued = veto_poll.poll_veto(sc_con=sc_con, up_con=up_con,
                                 messages={"msg1": {"cross": [{"id": "1", "username": "o"}],
                                                    "check": []}})
    assert queued == []
    assert dict(sc_con.execute("SELECT status FROM posts WHERE clip_id='clip1'"
                               ).fetchone())["status"] == "dropped"
    assert up_con.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0


def test_check_fast_tracks_before_deadline(dbs):
    sc_con, up_con = dbs
    sc_con.execute("UPDATE posts SET veto_until=? WHERE clip_id='clip1'",
                   ((datetime.now(timezone.utc) + timedelta(minutes=40)).isoformat(),))
    sc_con.commit()
    queued = veto_poll.poll_veto(sc_con=sc_con, up_con=up_con,
                                 messages={"msg1": {"cross": [],
                                                    "check": [{"id": "1", "username": "o"}]}})
    assert queued == ["clip1"]
    assert "✅" in dict(up_con.execute("SELECT approved_by FROM posts"
                                      ).fetchone())["approved_by"]


def test_pending_veto_untouched_while_waiting(dbs):
    sc_con, up_con = dbs
    sc_con.execute("UPDATE posts SET veto_until=? WHERE clip_id='clip1'",
                   ((datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(),))
    sc_con.commit()
    assert veto_poll.poll_veto(sc_con=sc_con, up_con=up_con,
                               messages={"msg1": {"cross": [], "check": []}}) == []
    assert up_con.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
