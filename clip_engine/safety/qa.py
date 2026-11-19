"""Style v3 vision gates (OpenCode Go: gemini-4-argon, fallback qwen3.8-flash).

moment_gate(src): before render — live GTA gameplay (not menu/loading/cutscene)
and burned-in streamer caption overlay detection on 3 frames.
gate(out): final QA on the rendered clip — frames at t=1s and t=5s, the owner's
PASS/FAIL checklist (face panel, one hook box, one subtitle line, gameplay, no
black bars/cut-off text, no nudity). FAIL -> the clip is not posted.
"""
import base64
import json
import os
import re
import urllib.request

from clip_engine import config
from clip_engine.safety import nsfw

VISION_MODELS = (config.VISION_MODEL, "gemini-4-argon", "qwen3.8-flash")
MOMENT_PROMPT = (
    "These are frames from a Twitch stream clip. Answer JSON only: "
    '{"gameplay": true if this is LIVE GTA gameplay and not a menu, loading '
    'screen or cutscene card, else false, "captions": true if a burned-in '
    "subtitle/caption overlay from the stream itself is visible (a text box, "
    'often with highlighted words, near the bottom), else false}')
QA_PROMPT = ("Vertical clip check: (a) a clear human face in the top panel, "
             "(b) exactly one white hook box with readable text, (c) exactly "
             "one subtitle line, (d) live gameplay in the bottom panel, "
             "(e) no black bars or cut-off text, (f) no nudity. "
             "Answer PASS or FAIL with the failed letters.")


def _vision_text(b64s, prompt, timeout=60):
    """Reply text of one vision chat call; tries each model in order."""
    last = None
    for model in VISION_MODELS:
        try:
            content = [{"type": "text", "text": prompt}]
            content += [{"type": "image_url",
                         "image_url": {"url": "data:image/jpeg;base64," + b}}
                        for b in b64s]
            body = {"model": model, "max_tokens": 400, "messages": [{"role": "user", "content": content}]}
            req = urllib.request.Request(
                config.VISION_BASE_URL.rstrip("/") + "/chat/completions",
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + (_key() or ""),
                         "User-Agent": "stream-clipper/1.0",
                         "x-opencode-session": "stream-clipper-qa"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read())
            reply = (out["choices"][0]["message"]["content"] or "").strip()
            if not reply:
                raise RuntimeError("vision returned empty content")
            return reply
        except Exception as e:
            last = e
            print(f"[sc] qa vision {model} failed: {e.__class__.__name__}",
                  flush=True)
    raise RuntimeError(f"all vision models failed ({last.__class__.__name__})")


def _key():
    return os.environ.get("OPENCODE_GO_API_KEY") or os.environ.get("LLM_API_KEY")


def moment_gate(src, n=3):
    """(is_live_gameplay, has_caption_overlay) on `n` frames. Vision down ->
    fail-open (True, False): the NSFW gate already fail-closes on vision.
    shortcut: no LLM fallback gameplay check, upgrade if menus slip through."""
    paths = nsfw.sample_frames(src, n=n, ext="jpg", scale="540:960")
    if not paths:
        return True, False
    b64s = [base64.b64encode(open(p, "rb").read()).decode() for p in paths]
    for p in paths:
        os.remove(p)
    try:
        raw = _vision_text(b64s, MOMENT_PROMPT)
        data = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
        return bool(data.get("gameplay")), bool(data.get("captions"))
    except Exception:
        return True, False


def parse_verdict(reply):
    """(passed, failed letters [a-f], raw) from the model's PASS/FAIL answer."""
    reply = (reply or "").strip()
    m = re.search(r"\b(PASS|FAIL)\b", reply.upper())
    letters = sorted(set(x.lower()
                         for x in re.findall(r"\(([a-fA-F])\)", reply)))
    if m and not letters:
        tail = reply.upper()[m.end():]
        letters = sorted(set(c.lower()
                             for c in re.findall(r"\b([A-F])\b", tail)))
    return bool(m and m.group(1) == "PASS"), letters, reply


def gate(media, times=(1.0, 5.0)):
    """Final QA on the rendered clip -> (passed, failed_letters, verdict text)."""
    frames = nsfw.sample_frames(media, n=len(times), ext="jpg", scale="540:960")
    if not frames:
        return False, list("abcdef"), "no frames readable"
    b64s = [base64.b64encode(open(p, "rb").read()).decode() for p in frames]
    for p in frames:
        os.remove(p)
    try:
        reply = _vision_text(b64s, QA_PROMPT)
    except Exception as e:
        # fail closed: an unverifiable render must not post
        return False, list("abcdef"), f"qa vision error {e.__class__.__name__}"
    return parse_verdict(reply)
