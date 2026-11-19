"""Buffer call-budget tests: cache TTL, mirror interval, header backoff, counter."""
from datetime import datetime, timezone
from io import BytesIO
import json
import urllib.error
import urllib.request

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


def test_counter_increments_per_utc_day(db):
    now = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc).timestamp()
    assert budgets.today_count(db, now=now) == 0
    assert budgets.increment(db, n=1, now=now) == 1
    assert budgets.increment(db, n=3, now=now) == 4
    # next UTC day is a fresh counter
    nxt = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc).timestamp()
    assert budgets.today_count(db, now=nxt) == 0
    assert budgets.increment(db, now=nxt) == 1
    assert budgets.today_count(db, now=now) == 4


def test_log_tick_prints_count(db, capsys):
    now = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc).timestamp()
    budgets.increment(db, n=7, now=now)
    n = budgets.log_tick(db, now=now)
    assert n == 7
    out = capsys.readouterr().out
    assert "calls today=7/600" in out


def test_parse_rate_headers_x_ratelimit_and_retry_after():
    h = {"x-ratelimit-remaining": "42", "retry-after": "8",
         "x-ratelimit-limit": "600"}
    p = budgets.parse_rate_headers(h)
    assert p == {"remaining": 42, "retry_after": 8, "limit": 600}


def test_parse_rate_headers_combined_ratelimit():
    h = {"ratelimit": "limit=600, remaining=59, reset=3600"}
    p = budgets.parse_rate_headers(h)
    assert p["remaining"] == 59


def test_remaining_low_threshold(db):
    budgets.RATE["remaining"] = 60
    assert not budgets.remaining_low(60)
    budgets.RATE["remaining"] = 59
    assert budgets.remaining_low(60)
    budgets.RATE["remaining"] = None
    assert not budgets.remaining_low(60)


class _Resp:
    def __init__(self, body, headers=None):
        self._body = json.dumps(body).encode()
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_channels_cache_ttl_six_hours(db, monkeypatch):
    calls = []

    def fake_send(payload):
        calls.append(payload)
        return {"data": {"channels": [{"id": "chA", "service": "tiktok"}]}}

    monkeypatch.setattr(buffer_post, "send", fake_send)
    t0 = 1_700_000_000.0
    a = buffer_post.cached_channels("org", con=db, now=t0)
    b = buffer_post.cached_channels("org", con=db, now=t0 + 6 * 3600 - 1)
    assert a == b and len(calls) == 1
    buffer_post.cached_channels("org", con=db, now=t0 + 6 * 3600 + 1)
    assert len(calls) == 2


def test_mirror_interval_thirty_min(db, monkeypatch):
    calls = []

    def fake_send(payload):
        calls.append(payload)
        return {"data": {"posts": {"edges": [{"node": {"id": "p1"}}]}}}

    monkeypatch.setattr(buffer_post, "send", fake_send)
    t0 = 1_700_000_000.0
    buffer_post.cached_scheduled_posts("org", ["chA"], con=db, now=t0)
    buffer_post.cached_scheduled_posts("org", ["chA"], con=db, now=t0 + 29 * 60)
    assert len(calls) == 1
    buffer_post.cached_scheduled_posts("org", ["chA"], con=db, now=t0 + 30 * 60 + 1)
    assert len(calls) == 2


def test_skip_nonessential_when_remaining_below_60(db, monkeypatch):
    calls = []

    def fake_send(payload):
        calls.append(payload)
        return {"data": {"channels": [{"id": "chA", "service": "tiktok"}]}}

    monkeypatch.setattr(buffer_post, "send", fake_send)
    t0 = 1_700_000_000.0
    buffer_post.cached_channels("org", con=db, now=t0)
    assert len(calls) == 1
    budgets.RATE["remaining"] = 12
    # cache expired, but remaining < 60 -> reuse stale cache, no API call
    buffer_post.cached_channels("org", con=db, now=t0 + 7 * 3600)
    assert len(calls) == 1


def test_header_backoff_sleeps_on_429(db, monkeypatch):
    slept = []
    bodies = [
        urllib.error.HTTPError(
            "https://api.buffer.com", 429, "Too Many",
            {"retry-after": "7", "x-ratelimit-remaining": "0"},
            BytesIO(b'{"errors":["rate"]}')),
        _Resp({"data": {"ok": True}},
              {"x-ratelimit-remaining": "140"}),
    ]

    def fake_urlopen(req, timeout=120):
        item = bodies.pop(0)
        if isinstance(item, urllib.error.HTTPError):
            raise item
        return item

    monkeypatch.setattr(buffer_post, "_urlopen", fake_urlopen)
    monkeypatch.setattr(buffer_post, "_sleep", lambda s: slept.append(s))
    monkeypatch.setenv("BUFFER_API_KEY", "test-key")
    out = buffer_post.send({"query": "{ ping }"})
    assert slept == [7]
    assert out == {"data": {"ok": True}}
    assert budgets.today_count(db) >= 1
    assert budgets.RATE["remaining"] == 140
