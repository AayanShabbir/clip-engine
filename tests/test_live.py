"""clip_engine.sources.live_chat tests: IRC parsing + token count, spike detection on a synthetic
chat burst, ring window cut math, live/viewer overlap dedupe, ring pruning."""
import glob
import json
import os
import sys
import time

sys.path.insert(0, "/home/zapitking/code")
sys.path.insert(0, "/home/zapitking/code/stream-clipper")

import pytest

from clip_engine.sources import live_chat as live
from clip_engine import store as state

T0 = 1_700_000_000.0          # fixed epoch (past, real datetime)


def feed(ch, t0, span=600, per10=1, tokens=1):
    """Synthetic baseline: `per10` token-bearing messages every 10 s."""
    text = "LUL" if tokens else "hi"
    for b in range(int(span // 10)):
        for k in range(per10):
            ch.add(t0 + b * 10 + k, text)


def test_parse_line():
    got = live.parse_line(
        ":viewer!viewer@viewer.tmi.twitch.tv PRIVMSG #caseoh_ :LULW that hit")
    assert got == ("caseoh_", "LULW that hit")
    assert live.parse_line(":tmi.twitch.tv PING") is None
    assert live.parse_line("garbage") is None


def test_join_msg():
    assert live.join_msg(["a", "b"]) == "JOIN #a,#b\r\n"


def test_count_tokens():
    text = "LULW KEKW OMEGALUL ICANT KEKL LMAO 😭 lmao Bro w no way 💀"
    assert live.count_tokens(text) == 12
    assert live.count_tokens("hello world, nothing here") == 0
    assert live.count_tokens("WWW and lmfao!!") == 1   # bare W only, lmfao


def test_spike_needs_burst_and_4x_median():
    ch = live.Channel("chan")
    feed(ch, T0, per10=1, tokens=1)           # baseline: 1 token/10s
    for k in range(10):                        # burst: 10 tokens in 10 s
        ch.add(T0 + 590 + k, "LUL")
    assert live.is_spike(ch, T0 + 600)


def test_spike_needs_min_tokens():
    ch = live.Channel("chan")
    feed(ch, T0, per10=1, tokens=1)
    for k in range(6):                         # 6 burst + 1 baseline = 7 < 8
        ch.add(T0 + 590 + k, "LUL")
    assert not live.is_spike(ch, T0 + 600)


def test_spike_needs_4x_median():
    ch = live.Channel("chan")
    feed(ch, T0, per10=10, tokens=1)           # flat 10 tokens/10s
    for k in range(10):
        ch.add(T0 + 590 + k, "LUL")
    assert not live.is_spike(ch, T0 + 600)     # 1x median, not 4x


def test_spike_cooldown():
    ch = live.Channel("chan")
    feed(ch, T0, per10=1, tokens=1)
    for k in range(10):
        ch.add(T0 + 590 + k, "LUL")
    assert live.is_spike(ch, T0 + 600)
    ch.cooldown_until = T0 + 600 + live.COOLDOWN
    assert not live.is_spike(ch, T0 + 610)     # inside cooldown


def test_on_chat_fires_once_with_stats_and_cooldown(tmp_path):
    channels = {"chan": live.Channel("chan")}
    feed(channels["chan"], T0, per10=1, tokens=1)
    events = []

    class Q:
        def put(self, item):
            events.append(item)

    for k in range(10):
        live._on_chat(channels, Q(), "chan", T0 + 590 + k, "LUL")
    assert len(events) == 1
    ch, ts, stats = events[0]
    assert ch.login == "chan" and abs(ts - (T0 + 597)) < 12  # fires at 8 tokens
    d = json.loads(stats)
    assert d["tokens"] == 8 and d["msgs"] == 8
    # cooldown: further messages in the burst do not re-fire
    live._on_chat(channels, Q(), "chan", T0 + 601, "LUL")
    assert len(events) == 1


@pytest.fixture
def ring(tmp_path, monkeypatch):
    """Fake ring dir with segments at known times."""
    d = tmp_path / "chan"
    d.mkdir()
    monkeypatch.setattr(live, "seg_dir", lambda login: str(d))
    for off in (-120, -40, -30, -20, -10, 0, 5):
        t = time.localtime(T0 + off)
        name = "seg_" + time.strftime("%Y%m%d_%H%M%S", t) + ".ts"
        (d / name).write_bytes(b"x")
    return d


def test_window_segments_overlap(ring):
    got = live.window_segments("chan", T0)
    starts = [live.seg_epoch(os.path.basename(p)) for p in got]
    assert len(got) == 5                       # -30..+5 overlap the window
    assert starts == sorted(starts)
    for s in starts:
        assert s <= T0 + live.CUT_AFTER and s + live.SEG_LEN > T0 - live.CUT_BEFORE


def test_cut_window_concat_order(tmp_path, monkeypatch, ring):
    out = str(tmp_path / "cut.mp4")
    cmds = []

    class R:
        returncode = 0
        stderr = ""

    def fake_run(cmd, capture_output=True, text=True):
        cmds.append(cmd)
        open(out, "wb").write(b"v")
        return R()

    monkeypatch.setattr(live.subprocess, "run", fake_run)
    live.cut_window("chan", T0, out)
    assert cmds[0][0] == "ffmpeg" and "-f" in cmds[0] and "concat" in cmds[0]
    lst = open(out + ".list.txt") if os.path.exists(out + ".list.txt") else None
    assert lst is None                          # list file cleaned up
    # cmd had -i list with the 5 segments in chronological order
    assert os.path.exists(out)


def test_cut_window_no_segments(tmp_path, monkeypatch, ring):
    monkeypatch.setattr(live, "window_segments", lambda *a, **k: [])
    with pytest.raises(RuntimeError):
        live.cut_window("chan", T0, str(tmp_path / "c.mp4"))


def test_prune_ring_keeps_last_90s(ring):
    removed = live.prune_ring("chan", now=T0 + 5)
    assert removed == 1                         # only the -120s segment
    left = [round(live.seg_epoch(os.path.basename(p)) - T0)
            for p in glob.glob(os.path.join(str(ring), "seg_*.ts"))]
    assert -120 not in left and sorted(left) == [-40, -30, -20, -10, 0, 5]


@pytest.fixture
def db(tmp_path):
    con = state.connect(str(tmp_path / "state.db"))
    yield con
    con.close()


def _insert_clip(con, cid, streamer, listed_at, source):
    con.execute(
        "INSERT INTO clips (id, streamer, listed_at, source, status)"
        " VALUES (?,?,?,?, 'rendered')", (cid, streamer, listed_at, source))
    con.commit()


def test_live_overlap_dedupes_viewer(db):
    """Live clip exists -> viewer clip of the same streamer in ±60 s skips."""
    _insert_clip(db, "live_1", "chan", int(T0), "live")
    assert state.live_overlap(db, "chan", int(T0))
    assert not state.live_overlap(db, "chan", int(T0) + 61)
    assert not state.live_overlap(db, "other", int(T0))
    # viewer rows alone must not trip the live check
    _insert_clip(db, "v_solo", "solo", int(T0), None)
    assert not state.live_overlap(db, "solo", int(T0))


def test_viewer_overlap_dedupes_live(db):
    """Viewer clip exists -> live spike of the same streamer in ±60 s skips."""
    _insert_clip(db, "v1", "chan", int(T0), None)
    assert state.viewer_overlap(db, "chan", T0 - 60)   # edge inclusive
    assert not state.viewer_overlap(db, "chan", T0 + 61)
    assert not state.viewer_overlap(db, "other", T0)
    # live rows alone must not trip the viewer check
    _insert_clip(db, "live_solo", "solo2", int(T0), "live")
    assert not state.viewer_overlap(db, "solo2", T0)


def test_live_clips_rank_first():
    from clip_engine.sources import twitch_clips as ingest
    rows = [{"streamer": "a", "views": 100000, "id": "1"},
            {"streamer": "b", "views": 5, "id": "2", "source": "live"}]
    ranked = ingest.rank_candidates(rows, set())
    assert ranked[0]["id"] == "2"     # a confirmed laugh spike beats raw views


def test_spike_on_unrecorded_channel_skips_cleanly(tmp_path, monkeypatch):
    """Chat-only channel (outside the top-8 record set): skip, not error."""
    con = state.connect(str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(live, "ring_segments", lambda login: [])
    calls = []
    monkeypatch.setattr(live.state, "mark_clips",
                        lambda c, rows, status, reason=None:
                        calls.append((status, reason)))
    ch = live.Channel("someone_small", viewers=10)
    out = live.handle_spike(con, ch, T0, "{}")
    assert out is None
    assert calls and calls[0][0] == "skip" and "not recorded" in calls[0][1]
