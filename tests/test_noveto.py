"""No-veto flow tests: 'ready' rows post immediately (no 45-min wait), the
Discord message becomes the [POSTED] FYI log, gate ordering fails one check ->
not posted, and an owner ❌ after posting deletes from Buffer only if unsent."""
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/home/zapitking/code")
sys.path.insert(0, "/home/zapitking/code/stream-clipper")

import pytest

from clip_engine import config
from clip_engine.publish import queue as scq
from clip_engine.ops import run
from clip_engine import store as state

NOW = datetime.now(timezone.utc).timestamp()
NOW_ISO = datetime.now(timezone.utc).isoformat()


@pytest.fixture
def db(tmp_path, monkeypatch):
    con = state.connect(str(tmp_path / "state.db"))
    clip = tmp_path / "clip1.mp4"
    clip.write_bytes(b"x")
    monkeypatch.setattr(scq, "_uploader_state", lambda mid: None)
    yield con, str(clip)
    con.close()


def run_tick(con, calls, edits, icons=None, sched=None):
    scq.queue_tick(
        con=con,
        upload=lambda path, pid: f"https://res.cloudinary.com/c/video/upload/{pid}.mp4",
        create_post=lambda text, ch, url, due_at=None:
            calls.append((text, ch, url, due_at)) or "buf1",
        icons_fn=lambda mid: icons or {"cross": [], "check": []},
        bot_id="999",
        now=NOW,
        channels_fn=lambda: [{"id": "chA", "service": "tiktok",
                              "displayName": "a1"}],
        scheduled_fn=(lambda: sched) if sched is not None else (lambda: []),
        edit_msg=lambda mid, content: edits.append((mid, content)) or 200)


def row(con, clip_id="clip1"):
    return dict(con.execute("SELECT * FROM posts WHERE clip_id=?",
                            (clip_id,)).fetchone())


def test_ready_posts_immediately_no_veto_wait(db):
    """status='ready' rows go straight to Buffer: no icons call, no wait."""
    con, path = db
    con.execute(
        "INSERT INTO posts (clip_id, path, hook, text, streamer, comedy,"
        " channel_id, account_idx, status, created_at, discord_message_id)"
        " VALUES ('clip1', ?, 'Hook', 't', 'chan', 7.0, 'chA', 0,"
        " 'ready', ?, 'msg1')", (path, NOW_ISO))
    con.commit()
    calls, edits = [], []
    run_tick(con, calls, edits)
    r = row(con)
    assert r["status"] == "buffered" and r["buffer_post_id"] == "buf1"
    assert len(calls) == 1
    # FYI log: "[POSTED] hook | streamer | account | Buffer id | dueAt"
    content = edits[0][1]
    assert content.startswith("[POSTED] Hook | chan | account 1 | Buffer buf1")
    assert due_at_in_future(calls[0][3])


def due_at_in_future(due_at):
    from clip_engine.publish import buffer as buffer_post
    return (datetime.fromisoformat(due_at.replace("Z", "+00:00")).timestamp()
            >= NOW + buffer_post.LEAD_MIN * 60 - 1)


def test_pending_veto_still_waits(db):
    """Legacy pending_veto rows keep their veto window (not the new flow)."""
    con, path = db
    con.execute(
        "INSERT INTO posts (clip_id, path, text, channel_id, status,"
        " veto_until, created_at, discord_message_id)"
        " VALUES ('clip1', ?, 't', 'chA', 'pending_veto', ?, ?, 'msg1')",
        (path, (datetime.now(timezone.utc) + timedelta(minutes=45)).isoformat(),
         NOW_ISO))
    con.commit()
    calls, edits = [], []
    run_tick(con, calls, edits)
    assert calls == [] and row(con)["status"] == "pending_veto"


def _buffered(con, path, created=NOW_ISO, status="buffered"):
    con.execute(
        "INSERT INTO posts (clip_id, path, text, channel_id, status,"
        " created_at, discord_message_id, buffer_post_id)"
        " VALUES ('clip1', ?, 't', 'chA', ?, ?, 'msg1', 'buf1')",
        (path, status, created))
    con.commit()


def test_veto_after_post_deletes_unsent(db):
    """Owner ❌ within 30 min, post still scheduled -> deletePost + vetoed."""
    con, path = db
    _buffered(con, path)
    deleted = []
    icons = {"cross": [{"id": "1", "username": "owner"}], "check": []}
    scq.veto_after_post(
        con, lambda mid: icons, "999", NOW, {"buf1": "scheduled"},
        delete_fn=lambda pid: deleted.append(pid) or pid)
    assert deleted == ["buf1"]
    assert row(con)["status"] == "vetoed"


def test_veto_after_post_keeps_sent(db):
    """Post already sent to TikTok: no delete, row stays buffered."""
    con, path = db
    _buffered(con, path)
    deleted = []
    icons = {"cross": [{"id": "1"}], "check": []}
    scq.veto_after_post(
        con, lambda mid: icons, "999", NOW, {"buf1": "sent"},
        delete_fn=lambda pid: deleted.append(pid))
    assert deleted == [] and row(con)["status"] == "buffered"


def test_veto_after_post_window_expires(db):
    """❌ after 30 min: too late, no delete."""
    con, path = db
    _buffered(con, path, created=(datetime.now(timezone.utc)
                                  - timedelta(minutes=40)).isoformat())
    deleted = []
    icons = {"cross": [{"id": "1"}], "check": []}
    scq.veto_after_post(
        con, lambda mid: icons, "999", NOW, {"buf1": "scheduled"},
        delete_fn=lambda pid: deleted.append(pid))
    assert deleted == [] and row(con)["status"] == "buffered"


def test_veto_after_post_ignores_bot_and_non_cross(db):
    con, path = db
    _buffered(con, path)
    deleted = []
    scq.veto_after_post(   # bot's own ❌ placeholder doesn't count
        con, lambda mid: {"cross": [{"id": "999"}], "check": []},
        "999", NOW, {"buf1": "scheduled"},
        delete_fn=lambda pid: deleted.append(pid))
    assert deleted == []
    scq.veto_after_post(   # no reaction at all
        con, lambda mid: {"cross": [], "check": []},
        "999", NOW, {"buf1": "scheduled"},
        delete_fn=lambda pid: deleted.append(pid))
    assert deleted == []


# ---- gate ordering: fails one check -> not posted -------------------------

WORDS = [{"start": 0.0, "end": 1.0, "word": "yo", "prob": 0.9},
         {"start": 1.0, "end": 2.0, "word": "that", "prob": 0.9},
         {"start": 2.0, "end": 3.0, "word": "was", "prob": 0.9},
         {"start": 3.0, "end": 4.0, "word": "crazy", "prob": 0.9}]
META = {"language": "en", "language_probability": 0.95}
CLIP = {"id": "v1", "streamer": "chan", "title": "t", "url": "http://x",
        "views": 100, "duration": 30.0, "listed_at": int(NOW),
        "category": "Grand Theft Auto VI"}


@pytest.fixture
def pipeline(tmp_path, monkeypatch, db):
    """Fakes for every step of process_one around a real tiny src file."""
    con, path = db
    src = tmp_path / "src.mp4"
    src.write_bytes(b"x")
    con.execute("INSERT INTO clips (id, streamer, listed_at, status)"
                " VALUES ('v1', 'chan', ?, 'candidate')", (int(NOW),))
    con.commit()
    monkeypatch.setattr(config, "CLIPS_DIR", str(tmp_path))
    monkeypatch.setattr(config, "FRAMES_DIR", str(tmp_path))
    monkeypatch.setattr(config, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(run.nsfw, "gate", lambda media: ("ok", 0.1, "detail"))
    monkeypatch.setattr(run.tr, "transcribe",
                        lambda media: (WORDS, [], "cpu", META))
    monkeypatch.setattr(run.tr, "has_speech", lambda words, segs: True)
    monkeypatch.setattr(run.tr, "is_english", lambda meta: True)
    monkeypatch.setattr(run.ingest, "comedy_score",
                        lambda text, views=None: {"comedy": 7.0,
                                                  "slurs": False,
                                                  "sexual": False})
    monkeypatch.setattr(run, "masks_has_slur", lambda text: False)
    monkeypatch.setattr(run.tr, "trim_window", lambda words, dur: (0.0, 10.0))
    monkeypatch.setattr(run.qa, "moment_gate", lambda src: (True, False))
    monkeypatch.setattr(run.qa, "gate",
                        lambda out: (True, [], "PASS"))
    monkeypatch.setattr(run.facecam, "require_face",
                        lambda s, m: {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2})
    monkeypatch.setattr(run.edit, "render",
                        lambda *a, **k: open(a[1], "wb").write(b"v"))
    monkeypatch.setattr(run.llm, "hook_for",
                        lambda text, streamer=None: {
                            "hook": "HOOK", "post_caption": "t",
                            "candidates": ["HOOK"]})
    monkeypatch.setattr(run, "probe", lambda out: ("10.0", "1000"))
    monkeypatch.setattr(run, "caption_frame", lambda out, t=1.5: None)
    monkeypatch.setattr(run.post_discord, "post_for_review",
                        lambda mp4, content: (200, "msg1"))
    monkeypatch.setattr(run.assign, "pick",
                        lambda con, accounts, now=None:
                        (0, {"id": "chA", "name": "a1", "cap_per_day": 3}))
    return con, src


def test_gate_pass_posts_as_ready_no_veto(pipeline, tmp_path):
    con, src = pipeline
    ok = run.process_one(con, dict(CLIP), [{"id": "chA", "name": "a1",
                                            "cap_per_day": 3}], src=str(src))
    assert ok
    r = dict(con.execute("SELECT * FROM posts WHERE clip_id='v1'").fetchone())
    assert r["status"] == "ready" and r["veto_until"] is None
    assert r["channel_id"] == "chA" and r["buffer_post_id"] is None
    c = dict(con.execute("SELECT * FROM clips WHERE id='v1'").fetchone())
    assert c["status"] == "rendered"


def test_gate_low_comedy_not_posted(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.ingest, "comedy_score",
                        lambda text, views=None: {"comedy": 4.0, "slurs": False,
                                                  "sexual": False})
    assert not run.process_one(con, dict(CLIP), [], src=str(src))
    c = dict(con.execute("SELECT * FROM clips WHERE id='v1'").fetchone())
    assert c["status"] == "dropped" and c["reason"].startswith("comedy")
    assert con.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0


def test_gate_nsfw_not_posted(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.nsfw, "gate", lambda media: ("drop", 0.9, "nsfw"))
    assert not run.process_one(con, dict(CLIP), [], src=str(src))
    assert con.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0


def test_gate_not_english_not_posted(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.tr, "is_english", lambda meta: False)
    assert not run.process_one(con, dict(CLIP), [], src=str(src))
    assert con.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0


def test_gate_slur_not_posted(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.ingest, "comedy_score",
                        lambda text, views=None: {"comedy": 8.0, "slurs": True,
                                                  "sexual": False})
    assert not run.process_one(con, dict(CLIP), [], src=str(src))
    assert con.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
