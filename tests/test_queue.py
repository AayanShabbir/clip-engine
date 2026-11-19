"""clip_engine.publish.queue tests: fake Discord reactions + fake Cloudinary/Buffer/Discord."""
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/home/zapitking/code")
sys.path.insert(0, "/home/zapitking/code/stream-clipper")

import pytest

from clip_engine.publish import queue as scq
from clip_engine import store as state
from clip_engine.publish import buffer as buffer_post

PAST = (datetime.now(timezone.utc) - timedelta(minutes=50)).isoformat()
FUTURE = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
NOW = datetime.now(timezone.utc).timestamp()


@pytest.fixture
def db(tmp_path, monkeypatch):
    con = state.connect(str(tmp_path / "state.db"))
    clip = tmp_path / "clip1.mp4"
    clip.write_bytes(b"x")
    con.execute(
        "INSERT INTO posts (clip_id, path, text, channel_id, status,"
        " veto_until, created_at, discord_message_id)"
        " VALUES ('clip1', ?, 't1', 'chA', 'pending_veto',"
        " ?, ?, 'msg1')", (str(clip), PAST, PAST))
    con.commit()
    monkeypatch.setattr(scq, "_uploader_state", lambda mid: None)
    yield con
    con.close()


def run(con, icons, calls, scheduled=None, channels=None, edits=None):
    scq.queue_tick(
        con=con,
        upload=lambda path, pid: f"https://res.cloudinary.com/c/video/upload/{pid}.mp4",
        create_post=lambda text, ch, url, due_at=None:
            calls.append((text, ch, url, due_at)) or "buf1",
        icons_fn=lambda mid: icons,
        bot_id="999",
        now=NOW,
        channels_fn=channels or (lambda: [{"id": "chA", "service": "tiktok",
                                           "displayName": "a1"}]),
        scheduled_fn=(lambda: scheduled) if scheduled is not None else (lambda: []),
        edit_msg=lambda mid, content: edits.append((mid, content)) or 200)


def row(con, clip_id="clip1"):
    return dict(con.execute("SELECT * FROM posts WHERE clip_id=?", (clip_id,)
                            ).fetchone())


def test_cross_vetoes(db):
    calls = []
    run(db, {"cross": [{"id": "1", "username": "owner"}], "check": []}, calls)
    assert row(db)["status"] == "vetoed"
    assert calls == []


def test_buffered_rows_mirror_sent(db):
    """Buffer already sent a post -> our 'buffered' row becomes 'sent', so the
    account's next posting slots free up for the render pick."""
    con = db
    con.execute(
        "INSERT INTO posts (clip_id, path, text, channel_id, status,"
        " created_at, discord_message_id, buffer_post_id)"
        " VALUES ('clip2', '/x.mp4', 't2', 'chA', 'buffered', ?, 'msg2', 'bp9')",
        (PAST,))
    con.commit()
    run(con, {"cross": [], "check": []}, [],
        scheduled=[{"id": "bp9", "status": "sent", "dueAt": PAST},
                   {"id": "bp8", "status": "scheduled", "dueAt": FUTURE}])
    assert row(con, "clip2")["status"] == "sent"
    # this tick's own fresh post stays 'buffered' until Buffer reports it sent
    assert row(con, "clip1")["status"] == "buffered"


def test_expired_no_veto_posts_once(db):
    calls = []
    run(db, {"cross": [], "check": []}, calls)
    r = row(db)
    assert r["status"] == "buffered" and r["buffer_post_id"] == "buf1"
    assert r["cloudinary_url"] and r["cloudinary_url"].startswith("https://res.cloudinary.com")
    text, ch, url, due_at = calls[0]
    assert (text, ch, url) == ("t1", "chA", r["cloudinary_url"])
    # explicit dueAt >= now+10 min (customScheduled, not Buffer's daily queue)
    assert datetime.fromisoformat(due_at.replace("Z", "+00:00")).timestamp() >= NOW + buffer_post.LEAD_MIN * 60 - 1
    calls.clear()
    run(db, {"cross": [], "check": []}, calls)   # second pass must not repost
    assert calls == []


def test_due_at_respects_buffer_spacing(db):
    # Buffer already has a post due in 30 min: our dueAt must be >= that + 60 min
    taken_due = (datetime.fromtimestamp(NOW, timezone.utc)
                 + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    calls = []
    run(db, {"cross": [], "check": []}, calls,
        scheduled=[{"channelId": "chA", "dueAt": taken_due}])
    due_at = datetime.fromisoformat(calls[0][3].replace("Z", "+00:00"))
    # (Buffer's dueAt strings carry no microseconds, hence 1s slack)
    assert due_at >= datetime.fromtimestamp(NOW, timezone.utc) + timedelta(minutes=90, seconds=-1)


def test_check_fast_tracks_before_deadline(db):
    db.execute("UPDATE posts SET veto_until=? WHERE clip_id='clip1'", (FUTURE,))
    db.commit()
    calls = []
    run(db, {"cross": [], "check": []}, calls)   # no ✅ -> must wait
    assert calls == [] and row(db)["status"] == "pending_veto"
    run(db, {"cross": [], "check": [{"id": "1", "username": "owner"}]}, calls)
    assert row(db)["status"] == "buffered" and len(calls) == 1


def test_create_post_error_marks_failed(db):
    def boom(text, ch, url, due_at=None):
        raise RuntimeError("createPost failed")
    scq.queue_tick(
        con=db,
        upload=lambda path, pid: "https://res.cloudinary.com/c/video/upload/x.mp4",
        create_post=boom,
        icons_fn=lambda mid: {"cross": [], "check": []},
        bot_id="999",
        now=NOW,
        channels_fn=lambda: [],
        scheduled_fn=lambda: [],
        edit_msg=lambda mid, content: 200)
    r = row(db)
    assert r["status"] == "failed" and r["error"] == "RuntimeError"


def test_no_double_post_after_success(db):
    calls = []
    run(db, {"cross": [], "check": []}, calls)
    assert len(calls) == 1
    run(db, {"cross": [], "check": []}, calls)
    assert len(calls) == 1


def test_uploader_already_buffered_is_mirrored(db, monkeypatch):
    monkeypatch.setattr(scq, "_uploader_state",
                        lambda mid: ("buffered", "https://res.cloudinary.com/c/"
                                     "video/upload/clip1.mp4", "bufU"))
    calls = []
    run(db, {"cross": [], "check": []}, calls)
    r = row(db)
    assert r["status"] == "buffered" and r["buffer_post_id"] == "bufU"
    assert calls == []


# ---- next_slot: spacing, quiet hours, cap, now+10 --------------------------

def ts(*args):
    return datetime(*args, tzinfo=timezone.utc).timestamp()


def test_next_slot_basic_lead():
    # Tue 2026-11-17 22:00 EST inside window: earliest is now + 10 min
    now = ts(2026, 11, 18, 3, 0)   # 22:00 EST Nov 17
    s = scq.next_slot(now, [], cap=3)
    assert s == datetime.fromtimestamp(now, timezone.utc) + timedelta(minutes=10)


def test_next_slot_spacing():
    now = ts(2026, 11, 18, 3, 0)
    taken = [datetime.fromtimestamp(now, timezone.utc) + timedelta(minutes=30)]
    s = scq.next_slot(now, taken, cap=3)
    assert s == datetime.fromtimestamp(now, timezone.utc) + timedelta(minutes=120)


def test_next_slot_quiet_hours():
    # 04:00 EST is quiet hours -> next slot 09:00 EST
    now = ts(2026, 11, 18, 9, 0)   # 04:00 EST
    s = scq.next_slot(now, [], cap=3)
    assert s == datetime(2026, 11, 18, 14, 0, tzinfo=timezone.utc)  # 09:00 EST


def test_next_slot_respects_cap():
    # 3 posts inside the last 24h already: jump past the cap window
    now = ts(2026, 11, 18, 3, 0)
    taken = [datetime.fromtimestamp(now, timezone.utc) - timedelta(hours=h)
             for h in (1, 3, 5)]
    s = scq.next_slot(now, taken, cap=3)
    # today's cap is spent -> next window start (tomorrow 09:00 EST)
    assert s == datetime(2026, 11, 19, 14, 0, tzinfo=timezone.utc)


def test_next_slot_cap_zero():
    assert scq.next_slot(ts(2026, 11, 18, 3, 0), [], cap=0) is None


# ---- review promotion ------------------------------------------------------

OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()


@pytest.fixture
def promo_db(tmp_path, monkeypatch):
    con = state.connect(str(tmp_path / "p.db"))
    con.execute("INSERT INTO posts (clip_id, path, text, status, created_at,"
                " comedy, discord_message_id)"
                " VALUES ('r_new', '/p1.mp4', 't', 'review', ?, 9.0, 'm1')", (OLD,))
    con.execute("INSERT INTO posts (clip_id, path, text, status, created_at,"
                " comedy, discord_message_id)"
                " VALUES ('r_old', '/p2.mp4', 't', 'review', ?, 5.0, 'm2')",
                ((datetime.now(timezone.utc) - timedelta(hours=5)).isoformat(),))
    con.execute("INSERT INTO posts (clip_id, status, created_at, discord_message_id)"
                " VALUES ('r_veto', 'vetoed', ?, 'm3')", (OLD,))
    con.execute("INSERT INTO clips (id, status, reason) VALUES ('r_nsfw_c',"
                " 'review', 'nsfw')")
    con.execute("INSERT INTO posts (clip_id, status, created_at,"
                " discord_message_id) VALUES ('r_nsfw_c', 'review', ?, 'm4')",
                (OLD,))
    con.commit()
    monkeypatch.setattr(scq, "_uploader_state", lambda mid: None)
    yield con
    con.close()


def test_promotion_newest_first_fresh_veto_window(promo_db):
    edits = []
    run(promo_db, {"cross": [], "check": []}, [], edits=edits)
    # cap 3, but assign.pick spacing counts the just-promoted row: one per pass
    r = row(promo_db, "r_new")   # newest/highest scored first
    assert r["status"] == "pending_veto" and r["channel_id"] == "chA"
    assert r["veto_until"] is not None
    until = datetime.fromisoformat(r["veto_until"]).timestamp()
    assert until == pytest.approx(NOW + state.config.VETO_SECONDS, abs=5)
    assert edits and edits[0][0] == "m1" and "queued for" in edits[0][1]


def test_promotion_skips_vetoed_and_nsfw(promo_db):
    run(promo_db, {"cross": [], "check": []}, [])
    assert row(promo_db, "r_veto")["status"] == "vetoed"
    assert row(promo_db, "r_nsfw_c")["status"] == "review"


def test_new_tiktok_channel_from_channels_query(promo_db):
    accounts = scq.sync_accounts(channels_fn=lambda: [
        {"id": "chA", "service": "tiktok", "displayName": "a1"},
        {"id": "chB", "service": "tiktok", "displayName": "a2"},
        {"id": "chX", "service": "instagram", "displayName": "ig"}])
    assert [a["id"] for a in accounts] == ["chA", "chB"]
    assert all(a["cap_per_day"] == buffer_post.DAILY_CAP for a in accounts)
    # second account gets used: two queue passes promote both tiktok channels
    edits = []
    run(promo_db, {"cross": [], "check": []}, [], channels=lambda: [
        {"id": "chA", "service": "tiktok", "displayName": "a1"},
        {"id": "chB", "service": "tiktok", "displayName": "a2"}], edits=edits)
    run(promo_db, {"cross": [], "check": []}, [], channels=lambda: [
        {"id": "chA", "service": "tiktok", "displayName": "a1"},
        {"id": "chB", "service": "tiktok", "displayName": "a2"}], edits=edits)
    chans = {row(promo_db, "r_new")["channel_id"], row(promo_db, "r_old")["channel_id"]}
    assert chans == {"chA", "chB"}
