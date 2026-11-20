"""GitHub Models provider: fail-closed OK body, 429 backoff, vision shape."""
import io
import json
import urllib.error

import pytest

from clip_engine import ai
from clip_engine.ops import budgets
from clip_engine import store as state


class FakeResp:
    def __init__(self, body, headers=None, status=200):
        if isinstance(body, str):
            body = body.encode()
        self._body = body
        self.headers = headers or {}
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def db(tmp_path):
    con = state.connect(str(tmp_path / "state.db"))
    budgets.set_connection(con)
    budgets.RATE.update({"remaining": None, "retry_after": None, "limit": None})
    yield con
    budgets.set_connection(None)
    budgets.RATE.update({"remaining": None, "retry_after": None, "limit": None})
    con.close()


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("GITHUB_MODELS_TOKEN", "ghs_test_not_real")
    monkeypatch.setenv("AI_PROVIDERS", "github")
    return "ghs_test_not_real"


def test_default_order_is_github_then_opencode_no_agy(monkeypatch):
    monkeypatch.delenv("AI_PROVIDERS", raising=False)
    assert ai.provider_order() == ["github", "opencode"]
    monkeypatch.setenv("AI_PROVIDERS", "github,agy,opencode,agy-bridge")
    assert ai.provider_order() == ["github", "opencode"]


def test_missing_token_skips_github(monkeypatch):
    monkeypatch.delenv("GITHUB_MODELS_TOKEN", raising=False)
    monkeypatch.setenv("AI_PROVIDERS", "github")
    assert not ai.github_available()
    with pytest.raises(ai.ProviderSkipped, match="GITHUB_MODELS_TOKEN"):
        ai.github_chat([{"role": "user", "content": "hi"}])


def test_ok_body_is_error(db, token, monkeypatch):
    def fake_urlopen(req, timeout=30):
        return FakeResp(b"OK", status=200)

    monkeypatch.setattr(ai, "_urlopen", fake_urlopen)
    with pytest.raises(ai.ProviderError, match="token lacks models:read"):
        ai.github_chat([{"role": "user", "content": "hi"}])


def test_choice_less_json_is_error(db, token, monkeypatch):
    def fake_urlopen(req, timeout=30):
        return FakeResp(json.dumps({"id": "x"}), status=200)

    monkeypatch.setattr(ai, "_urlopen", fake_urlopen)
    with pytest.raises(ai.ProviderError, match="token lacks models:read"):
        ai.github_chat([{"role": "user", "content": "hi"}])


def test_429_backoff(db, token, monkeypatch):
    slept = []
    calls = []
    ok = json.dumps({"choices": [{"message": {"content": "hello"}}]})

    def fake_urlopen(req, timeout=30):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                "https://models.github.ai/inference/chat/completions",
                429, "rate limited", {"Retry-After": "2"}, io.BytesIO(b""))
        return FakeResp(ok, status=200)

    monkeypatch.setattr(ai, "_urlopen", fake_urlopen)
    out = ai.github_chat([{"role": "user", "content": "hi"}], sleeper=slept.append)
    assert out == "hello"
    assert slept == [2]
    assert len(calls) == 2


def test_vision_payload_shape(db, token, monkeypatch):
    captured = {}
    ok = json.dumps({"choices": [{"message": {"content": "SAFE"}}]})

    def fake_urlopen(req, timeout=60):
        captured["url"] = req.full_url
        captured["headers"] = {k: v for k, v in req.header_items()}
        captured["body"] = json.loads(req.data.decode())
        return FakeResp(ok, status=200)

    monkeypatch.setattr(ai, "_urlopen", fake_urlopen)
    b64 = "aGVsbG8="  # hello
    out = ai.github_vision("look", [b64], timeout=60)
    assert out == "SAFE"
    assert captured["url"] == ai.GITHUB_URL
    hdrs = {k.lower(): v for k, v in captured["headers"].items()}
    assert hdrs.get("accept") == "application/vnd.github+json"
    assert hdrs.get("x-github-api-version") == "2026-03-10"
    assert hdrs.get("authorization", "").startswith("Bearer ")
    assert "***" not in json.dumps(captured["body"])
    body = captured["body"]
    assert body["model"] == "openai/gpt-4.1-mini"
    content = body["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "look"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == "data:image/jpeg;base64," + b64


def test_agy_url_is_refused(monkeypatch):
    monkeypatch.setattr(ai.config, "LLM_BASE_URL", "http://127.0.0.1:8795/v1")
    with pytest.raises(ai.ProviderSkipped, match="AGY"):
        ai.opencode_chat("hi")
