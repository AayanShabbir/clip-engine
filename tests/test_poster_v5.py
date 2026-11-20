"""Hosted rows retry createPost; missing legacy uploader db is ignored."""
from datetime import datetime, timezone

from clip_engine import store as state
from clip_engine.publish import queue as scq

NOW = datetime(2026, 11, 18, 16, 0, tzinfo=timezone.utc).timestamp()


def test_missing_uploader_db_does_not_fail(tmp_path, monkeypatch):
    monkeypatch.setattr(scq, "UPLOADER_DB", str(tmp_path / "no-such.db"))
    assert scq._uploader_state("msg1") is None
    con = state.connect(str(tmp_path / "state.db"))
    clip = tmp_path / "c1.mp4"
    clip.write_bytes(b"x")
    con.execute(
        "INSERT INTO posts (clip_id, path, text, hook, streamer, channel_id, status,"
        " created_at, discord_message_id) VALUES"
        " ('clip1', ?, 'hello', 'HOOK', 'alice', 'chA', 'ready', ?, 'msg1')",
        (str(clip), datetime.now(timezone.utc).isoformat()),
    )
    con.commit()
    calls = []
    scq.queue_tick(
        con=con,
        upload=lambda path, pid: "https://res.cloudinary.com/c/video/upload/x.mp4",
        create_post=lambda *a, **k: calls.append(a) or "buf1",
        icons_fn=lambda mid: {"cross": [], "check": []},
        bot_id="999",
        now=NOW,
        channels_fn=lambda: [{"id": "chA", "service": "tiktok", "displayName": "a1"}],
        scheduled_fn=lambda: [],
        edit_msg=lambda mid, content: 200,
    )
    row = dict(con.execute("SELECT * FROM posts WHERE clip_id='clip1'").fetchone())
    assert row["status"] == "buffered" and row["buffer_post_id"] == "buf1"
    assert calls
    con.close()


def test_hosted_row_retries_create_post(tmp_path):
    con = state.connect(str(tmp_path / "state.db"))
    clip = tmp_path / "c1.mp4"
    clip.write_bytes(b"x")
    con.execute(
        "INSERT INTO posts (clip_id, path, text, hook, streamer, channel_id, status,"
        " created_at, discord_message_id, cloudinary_url) VALUES"
        " ('clip1', ?, 'hello', 'HOOK', 'alice', 'chA', 'hosted', ?, 'msg1',"
        " 'https://res.cloudinary.com/c/video/upload/already.mp4')",
        (str(clip), datetime.now(timezone.utc).isoformat()),
    )
    con.commit()
    uploads = []
    posts = []
    scq.queue_tick(
        con=con,
        upload=lambda path, pid: uploads.append(path) or "https://nope",
        create_post=lambda text, ch, url, due_at=None: posts.append(url) or "buf9",
        icons_fn=lambda mid: {"cross": [], "check": []},
        bot_id="999",
        now=NOW,
        channels_fn=lambda: [{"id": "chA", "service": "tiktok", "displayName": "a1"}],
        scheduled_fn=lambda: [],
        edit_msg=lambda mid, content: 200,
    )
    row = dict(con.execute("SELECT * FROM posts WHERE clip_id='clip1'").fetchone())
    assert uploads == []
    assert posts == ["https://res.cloudinary.com/c/video/upload/already.mp4"]
    assert row["status"] == "buffered" and row["buffer_post_id"] == "buf9"
    con.close()
