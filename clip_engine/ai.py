"""Pluggable AI providers for text and vision.

Default order is github,opencode (AI_PROVIDERS). The AGY bridge is never
called: it is stripped from the order and any 127.0.0.1:8795 base URL is
refused. GitHub Models is skipped until GITHUB_MODELS_TOKEN exists.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

from clip_engine import config
from clip_engine.ops import budgets

GITHUB_URL = "https://models.github.ai/inference/chat/completions"
GITHUB_API_VERSION = "2026-03-10"
GITHUB_TEXT_MODEL = "openai/gpt-4.1-mini"
GITHUB_VISION_MODEL = "openai/gpt-4.1-mini"
GITHUB_BUDGET_NAME = "github_models"

_urlopen = urllib.request.urlopen
_sleep = time.sleep


class ProviderError(RuntimeError):
    """Provider returned an unusable body or a hard failure."""


class ProviderSkipped(RuntimeError):
    """Provider is not configured; try the next one."""


def provider_order():
    """Configured provider names, AGY stripped. Default github,opencode."""
    raw = os.environ.get("AI_PROVIDERS") or "github,opencode"
    out = []
    for part in raw.split(","):
        name = part.strip().lower()
        if not name:
            continue
        if name in {"agy", "agy-bridge", "agybridge"}:
            print("[ai] refusing AGY bridge (removed from defaults)", flush=True)
            continue
        if name not in out:
            out.append(name)
    return out or ["github", "opencode"]


def github_token():
    return (os.environ.get("GITHUB_MODELS_TOKEN") or "").strip()


def github_available():
    return bool(github_token())


def _is_agy_url(url):
    u = (url or "").lower()
    return "127.0.0.1:8795" in u or "localhost:8795" in u or "agy" in u


def _read_body(resp):
    raw = resp.read()
    if isinstance(raw, bytes):
        return raw
    return raw.encode("utf-8", "replace")


def _parse_github_body(raw):
    """Fail closed on the classic-token 'OK' body and any choice-less JSON."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    stripped = text.strip()
    if not stripped or stripped in {"OK", "ok", "Ok"}:
        raise ProviderError("github models: token lacks models:read")
    if stripped[0] not in "{[":
        raise ProviderError("github models: token lacks models:read")
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as e:
        raise ProviderError("github models: token lacks models:read") from e
    if not isinstance(data, dict) or not data.get("choices"):
        raise ProviderError("github models: token lacks models:read")
    return data


def _choice_text(data):
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text") or "")
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts).strip()
    return (content or "").strip()


def github_chat(messages, model=None, max_tokens=400, temperature=0.2,
                timeout=30, sleeper=None):
    """POST GitHub Models chat/completions. Fail closed on non-JSON bodies."""
    if not github_available():
        raise ProviderSkipped("github models: no GITHUB_MODELS_TOKEN")
    sleeper = _sleep if sleeper is None else sleeper
    budgets.prepare_send(name=GITHUB_BUDGET_NAME, sleeper=sleeper)
    body = {
        "model": model or GITHUB_TEXT_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "Authorization": "Bearer " + github_token(),
        "Content-Type": "application/json",
        "User-Agent": "clip-engine/1.0",
    }
    req = urllib.request.Request(
        GITHUB_URL, data=json.dumps(body).encode(), headers=headers)
    last_err = None
    for attempt in range(2):
        try:
            with _urlopen(req, timeout=timeout) as resp:
                budgets.note_headers(getattr(resp, "headers", None))
                try:
                    budgets.increment(name=GITHUB_BUDGET_NAME)
                except Exception:
                    pass
                data = _parse_github_body(_read_body(resp))
            text = _choice_text(data)
            if not text:
                raise ProviderError("github models: token lacks models:read")
            return text
        except urllib.error.HTTPError as e:
            budgets.note_headers(getattr(e, "headers", None))
            try:
                budgets.increment(name=GITHUB_BUDGET_NAME)
            except Exception:
                pass
            raw = b""
            try:
                raw = e.read() or b""
            except Exception:
                raw = b""
            if e.code == 429 and attempt == 0:
                wait = budgets.RATE.get("retry_after")
                if wait is None:
                    hdrs = getattr(e, "headers", None) or {}
                    try:
                        wait = int(hdrs.get("Retry-After") or hdrs.get("retry-after") or 1)
                    except (TypeError, ValueError):
                        wait = 1
                sleeper(max(0, int(wait)))
                last_err = e
                continue
            if e.code in (401, 403):
                raise ProviderError("github models: token lacks models:read") from e
            if raw:
                try:
                    _parse_github_body(raw)
                except ProviderError:
                    raise
            raise
        except ProviderError:
            raise
        except ProviderSkipped:
            raise
        except Exception as e:
            last_err = e
            break
    if last_err:
        raise last_err
    raise ProviderError("github models: request failed")


def github_vision(prompt, b64s, max_tokens=400, timeout=60, sleeper=None):
    """Vision call: image_url data URLs on openai/gpt-4.1-mini."""
    content = [{"type": "text", "text": prompt}]
    for b in b64s:
        content.append({
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + b},
        })
    return github_chat(
        [{"role": "user", "content": content}],
        model=GITHUB_VISION_MODEL,
        max_tokens=max_tokens,
        timeout=timeout,
        sleeper=sleeper,
    )


def _opencode_request(url, body, timeout):
    if _is_agy_url(url):
        raise ProviderSkipped("AGY bridge disabled")
    key = os.environ.get("OPENCODE_GO_API_KEY") or os.environ.get("LLM_API_KEY") or ""
    req = urllib.request.Request(
        url.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
            "User-Agent": "clip-engine/1.0",
            "x-opencode-session": config.LLM_SESSION,
        },
    )
    with _urlopen(req, timeout=timeout) as resp:
        out = json.loads(_read_body(resp))
    if not isinstance(out, dict) or not out.get("choices"):
        raise ProviderError("opencode: choice-less body")
    return _choice_text(out)


def opencode_chat(prompt, max_tokens=120, temperature=0.2, timeout=30):
    body = {
        "model": config.LLM_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    return _opencode_request(config.LLM_BASE_URL, body, timeout)


def opencode_vision(prompt, b64s, timeout=60, accept=None):
    accept = accept or (lambda r: bool((r or "").strip()))
    content = [{"type": "text", "text": prompt}]
    content += [{"type": "image_url",
                 "image_url": {"url": "data:image/jpeg;base64," + b}}
                for b in b64s]
    last = None
    for model in config.vision_models():
        try:
            body = {"model": model, "max_tokens": 400,
                    "messages": [{"role": "user", "content": content}]}
            url = config.VISION_BASE_URL or config.LLM_BASE_URL
            reply = _opencode_request(url, body, timeout)
            if not reply:
                raise RuntimeError("vision returned empty content")
            if not accept(reply):
                raise RuntimeError("non-visual reply")
            return reply
        except ProviderSkipped:
            raise
        except Exception as e:
            last = e
            print(f"[ai] opencode vision {model} failed: {e.__class__.__name__}",
                  flush=True)
    raise RuntimeError(f"all vision models failed ({last.__class__.__name__ if last else 'none'})")


def chat(prompt, max_tokens=120, temperature=0.2, timeout=30):
    """Text completion through the configured provider order."""
    last = None
    for name in provider_order():
        try:
            if name == "github":
                if not github_available():
                    continue
                return github_chat(
                    [{"role": "user", "content": prompt}],
                    model=GITHUB_TEXT_MODEL,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    timeout=timeout,
                )
            if name == "opencode":
                return opencode_chat(
                    prompt, max_tokens=max_tokens,
                    temperature=temperature, timeout=timeout)
            print(f"[ai] unknown provider {name}", flush=True)
        except ProviderSkipped as e:
            print(f"[ai] skip {name}: {e}", flush=True)
            last = e
        except Exception as e:
            print(f"[ai] {name} failed: {e.__class__.__name__}: {e}", flush=True)
            last = e
    raise last or RuntimeError("no AI provider")


def vision(prompt, b64s, timeout=60, accept=None):
    """Vision completion through the configured provider order."""
    last = None
    for name in provider_order():
        try:
            if name == "github":
                if not github_available():
                    continue
                reply = github_vision(prompt, b64s, timeout=timeout)
                if accept and not accept(reply):
                    raise RuntimeError("non-visual reply")
                return reply
            if name == "opencode":
                return opencode_vision(prompt, b64s, timeout=timeout, accept=accept)
            print(f"[ai] unknown provider {name}", flush=True)
        except ProviderSkipped as e:
            print(f"[ai] skip {name}: {e}", flush=True)
            last = e
        except Exception as e:
            print(f"[ai] {name} vision failed: {e.__class__.__name__}: {e}",
                  flush=True)
            last = e
    raise last or RuntimeError("no AI vision provider")
