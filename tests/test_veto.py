"""Veto timer: ❌ within 45 min drops, ✅ fast-tracks, deadline passes = queue."""
from clip_engine.publish import veto

BOT = "999"
NOW = 1000.0
DEADLINE = NOW + 45 * 60


def decision(cross, check, now=NOW, deadline=DEADLINE):
    return veto.veto_decision({"cross": cross, "check": check}, now, deadline, BOT)


def test_cross_drops_within_window():
    assert decision([{"id": "1", "username": "owner"}], []) == "drop"
    # owner ❌ even at deadline
    assert decision([{"id": "1"}], [], now=DEADLINE) == "drop"
    # bot's own pre-reacted ❌ does not count
    assert decision([{"id": BOT}], []) == "wait"


def test_check_fast_tracks():
    assert decision([], [{"id": "1", "username": "owner"}]) == "queue"


def test_no_reaction_waits_until_deadline():
    assert decision([], []) == "wait"
    assert decision([], [], now=DEADLINE - 1) == "wait"
    assert decision([], [], now=DEADLINE + 0.1) == "queue"


def test_fetch_icons_calls_both_emoji_urls():
    seen = {}

    def fake_get(url, token):
        seen[url] = True
        return [{"id": BOT}]

    icons = veto.fetch_icons("msg1", "chan1", "tok", BOT, fake_get)
    assert any("❌" in u or "%E2%9D%8C" in u for u in seen)
    assert any("✅" in u or "%E2%9C%85" in u for u in seen)
    assert icons == {"cross": [{"id": BOT}], "check": [{"id": BOT}]}
