"""Ingest: parse flat listing, 24h + duration filter, dedupe in state.db."""
import time

from clip_engine.sources import twitch_clips as ingest
from clip_engine import store as state

NOW = 1_700_000_000.0
LINES = [
    "111|https://clips.twitch.tv/111|kai plays gta 6 first|4706|60.0|1700000000",
    "222|https://clips.twitch.tv/222|too short|100|4.0|1700000000",
    "333|https://clips.twitch.tv/333|too long|100|61.0|1700000000",
    "444|https://clips.twitch.tv/444|old clip|100|30.0|1699900000",
    "555|https://clips.twitch.tv/555|NA views NA dur|NA|NA|NA",
]


def test_parse_lines():
    rows = ingest.parse_lines(LINES, "kaicenat", now=NOW)
    assert [r["id"] for r in rows] == ["111", "222", "333", "444", "555"]
    r111 = rows[0]
    assert r111["views"] == 4706 and r111["duration"] == 60.0
    assert abs(r111["listed_at"] - 1700000000) < 1
    assert r111["streamer"] == "kaicenat"
    r555 = rows[4]
    assert r555["views"] is None and r555["duration"] is None


def test_filter_basic_24h_and_duration():
    rows = ingest.parse_lines(LINES, "kaicenat", now=NOW)
    ok, dropped = ingest.filter_basic(rows, now=NOW)
    assert [r["id"] for r in ok] == ["111"]
    reasons = {r["id"]: why for r, why in dropped}
    assert "too short" not in reasons and "222" in reasons   # duration 4s
    assert "333" in reasons and "444" in reasons             # 61s, older than 24h
    assert all("duration" in why or "24h" in why for why in reasons.values())


def test_dedupe_unseen_after_mark(tmp_path):
    con = state.connect(str(tmp_path / "state.db"))
    rows = ingest.parse_lines(LINES, "kaicenat", now=NOW)
    assert {r["id"] for r in state.unseen(con, rows)} == {"111", "222", "333", "444", "555"}
    state.mark_clips(con, rows, "skip")
    assert state.unseen(con, rows) == []            # all seen now
    # same listing again next tick -> nothing new
    again = ingest.parse_lines(LINES, "kaicenat", now=NOW)
    assert state.unseen(con, again) == []
    new_row = dict(rows[0]); new_row["id"] = "999"
    assert {r["id"] for r in state.unseen(con, [new_row])} == {"999"}
    con.close()


def test_gta_vi_match():
    assert ingest.is_gta_vi(["Grand Theft Auto VI"])
    assert not ingest.is_gta_vi(["Grand Theft Auto V"])
    assert not ingest.is_gta_vi([])


def test_total_score_monotonic_in_views():
    assert ingest.total_score(10000, 5) > ingest.total_score(100, 5)
    assert ingest.total_score(100, 9) > ingest.total_score(100, 5)
