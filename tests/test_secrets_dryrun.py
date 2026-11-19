"""clip_engine secrets loading + PUBLISH_DRYRUN. Never touches a real secrets file."""
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from clip_engine.publish import uploader_config as config
from clip_engine.publish import discord_poll
from clip_engine.publish import queue as scq
from clip_engine.publish import buffer as buffer_post
from clip_engine import store as state


REACTS_OWNER_BOT = [
    {"id": "111", "username": "owner", "avatar": None},
    {"id": "999", "username": "gta-clipper", "bot": True},
]
MSG_FIXTURE = [
    {"id": "1572491969375244298", "owner_check": REACTS_OWNER_BOT},
]


def test_load_secrets_missing_file_ok(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIP_ENGINE_SECRETS", str(tmp_path / "missing.env"))
    config.load_secrets()  # must not raise


def test_load_secrets_from_env_path(tmp_path, monkeypatch):
    p = tmp_path / "secrets.env"
    p.write_text('CLIP_ENGINE_TEST_ONLY="abc"\n')
    monkeypatch.setenv("CLIP_ENGINE_SECRETS", str(p))
    monkeypatch.delenv("CLIP_ENGINE_TEST_ONLY", raising=False)
    config.load_secrets()
    assert os.environ["CLIP_ENGINE_TEST_ONLY"] == "abc"
    monkeypatch.delenv("CLIP_ENGINE_TEST_ONLY", raising=False)


def test_require_secret_clear_error(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIP_ENGINE_SECRETS", str(tmp_path / "missing.env"))
    monkeypatch.delenv("BUFFER_API_KEY", raising=False)
    config.load_secrets()
    with pytest.raises(RuntimeError, match="BUFFER_API_KEY"):
        config.require_secret("BUFFER_API_KEY")


def test_poller_fixture_never_opens_real_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIP_ENGINE_SECRETS", str(tmp_path / "no-such.env"))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "posts.db"))
    monkeypatch.setattr(discord_poll, "bot_user_id", lambda token: "999")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "x")
    monkeypatch.setenv("DISCORD_APPROVAL_CHANNEL", "x")
    opened = []
    real_open = open

    def guard(path, *a, **k):
        opened.append(str(path))
        if "secrets.env" in str(path) and "no-such" not in str(path):
            raise AssertionError(f"test opened real secrets file: {path}")
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", guard)
    from clip_engine.publish import uploader_db as db
    con = db.connect()
    added = discord_poll.poll(con=con, messages=MSG_FIXTURE)
    assert added == [("1572491969375244298", "111 owner")]
    assert all("gta-clipper" not in p for p in opened)


def test_publish_dryrun_never_calls_buffer_send(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PUBLISH_DRYRUN", "1")
    monkeypatch.setenv("POST_SPACING_MIN", "60")
    monkeypatch.delenv("DRYRUN", raising=False)
    con = state.connect(str(tmp_path / "state.db"))
    clip = tmp_path / "c1.mp4"
    clip.write_bytes(b"x")
    now_iso = datetime.now(timezone.utc).isoformat()
    con.execute(
        "INSERT INTO posts (clip_id, path, text, hook, streamer, channel_id, status,"
        " created_at, discord_message_id) VALUES"
        " ('clip1', ?, 'hello world', 'HOOK', 'alice', 'chA', 'ready', ?, 'msg1')",
        (str(clip), now_iso),
    )
    con.commit()
    monkeypatch.setattr(scq, "_uploader_state", lambda mid: None)

    def boom(*a, **k):
        raise AssertionError("network send attempted under PUBLISH_DRYRUN")

    monkeypatch.setattr(buffer_post, "send", boom)
    monkeypatch.setattr(buffer_post, "cached_channels", boom)
    monkeypatch.setattr(buffer_post, "cached_scheduled_posts", boom)

    handled = scq.queue_tick(
        con=con,
        icons_fn=lambda mid: {"cross": [], "check": []},
        bot_id="999",
        now=datetime.now(timezone.utc).timestamp(),
        channels_fn=lambda: [{"id": "chA", "service": "tiktok", "displayName": "a1"}],
        edit_msg=lambda mid, content: 200,
    )
    assert handled == ["clip1"]
    row = dict(con.execute("SELECT * FROM posts WHERE clip_id='clip1'").fetchone())
    assert row["status"] == "buffered" and row["buffer_post_id"] == "dryrun"
    out = capsys.readouterr().out
    assert "PUBLISH_DRYRUN would createPost" in out
    assert "dueAt=" in out
    con.close()


def test_publish_dryrun_spaces_dueats_60min(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PUBLISH_DRYRUN", "1")
    monkeypatch.setenv("POST_SPACING_MIN", "60")
    con = state.connect(str(tmp_path / "state.db"))
    now_iso = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(scq, "_uploader_state", lambda mid: None)
    for i in (1, 2, 3):
        p = tmp_path / f"c{i}.mp4"
        p.write_bytes(b"x")
        con.execute(
            "INSERT INTO posts (clip_id, path, text, hook, streamer, channel_id,"
            " status, created_at, discord_message_id) VALUES"
            " (?, ?, ?, ?, ?, 'chA', 'ready', ?, ?)",
            (f"clip{i}", str(p), f"t{i}", f"h{i}", f"s{i}", now_iso, f"m{i}"),
        )
    con.commit()
    dues = []

    def capture(text, ch, url, due_at=None, dryrun=False):
        assert dryrun is True
        dues.append(due_at)
        print(f"[buffer] DRYRUN would send dueAt={due_at}")
        return None

    monkeypatch.setattr(buffer_post, "create_post", capture)
    scq.queue_tick(
        con=con,
        icons_fn=lambda mid: {"cross": [], "check": []},
        bot_id="999",
        now=datetime(2026, 11, 18, 16, 0, tzinfo=timezone.utc).timestamp(),
        channels_fn=lambda: [{"id": "chA", "service": "tiktok", "displayName": "a1"}],
        scheduled_fn=lambda: [],
        edit_msg=lambda mid, content: 200,
    )
    assert len(dues) == 3
    parsed = [datetime.fromisoformat(d.replace("Z", "+00:00")) for d in dues]
    assert parsed[1] - parsed[0] == timedelta(minutes=60)
    assert parsed[2] - parsed[1] == timedelta(minutes=60)
    con.close()
