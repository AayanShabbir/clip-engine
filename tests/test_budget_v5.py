"""Budget enforcement and per-channel scheduled-post cache."""
import pytest

from clip_engine import store as state
from clip_engine.ops import budgets
from clip_engine.publish import buffer as buffer_post


@pytest.fixture
def db(tmp_path):
    con = state.connect(str(tmp_path / "state.db"))
    budgets.set_connection(con)
    budgets.RATE.update({"remaining": None, "retry_after": None, "limit": None})
    yield con
    budgets.set_connection(None)
    budgets.RATE.update({"remaining": None, "retry_after": None, "limit": None})
    con.close()


def test_prepare_send_blocks_at_daily_limit(db):
    now = 1_700_000_000.0
    budgets.increment(db, n=budgets.DAILY_LIMIT, now=now)
    with pytest.raises(budgets.BudgetExceeded, match="daily"):
        budgets.prepare_send(db, now=now)


def test_prepare_send_blocks_at_15min_limit(db):
    now = 1_700_000_000.0
    budgets.increment(db, n=budgets.WINDOW_15M_LIMIT, now=now)
    with pytest.raises(budgets.BudgetExceeded, match="15min"):
        budgets.prepare_send(db, now=now, sleeper=None)
    slept = []
    assert budgets.prepare_send(db, now=now, sleeper=slept.append) is True
    assert slept


def test_send_counts_before_request(db, monkeypatch):
    budgets.increment(db, n=budgets.DAILY_LIMIT)
    monkeypatch.setenv("BUFFER_API_KEY", "test-key")
    called = []

    def fake_urlopen(req, timeout=120):
        called.append(1)
        raise AssertionError("HTTP should not run when budget is exhausted")

    monkeypatch.setattr(buffer_post, "_urlopen", fake_urlopen)
    monkeypatch.setattr(buffer_post, "_sleep", lambda s: None)
    with pytest.raises(budgets.BudgetExceeded):
        buffer_post.send({"query": "{ ping }"})
    assert called == []


def test_scheduled_cache_keyed_by_channel_set(db, monkeypatch):
    calls = []

    def fake_send(payload):
        calls.append(payload)
        return {"data": {"posts": {"edges": [{"node": {"id": "p1"}}],
                                   "pageInfo": {"hasNextPage": False}}}}

    monkeypatch.setattr(buffer_post, "send", fake_send)
    t0 = 1_700_000_000.0
    buffer_post.cached_scheduled_posts("org", ["chA"], con=db, now=t0)
    buffer_post.cached_scheduled_posts("org", ["chB"], con=db, now=t0)
    assert len(calls) == 2
    buffer_post.cached_scheduled_posts("org", ["chA"], con=db, now=t0 + 10)
    assert len(calls) == 2


def test_scheduled_posts_pages_until_done(db, monkeypatch):
    pages = [
        {"data": {"posts": {"edges": [{"cursor": "c1", "node": {"id": "p1"}}],
                            "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}},
        {"data": {"posts": {"edges": [{"cursor": "c2", "node": {"id": "p2"}}],
                            "pageInfo": {"hasNextPage": False}}}},
    ]

    def fake_send(payload):
        return pages.pop(0)

    monkeypatch.setattr(buffer_post, "send", fake_send)
    got = buffer_post.scheduled_posts("org", ["chA"])
    assert [p["id"] for p in got] == ["p1", "p2"]
    assert pages == []
