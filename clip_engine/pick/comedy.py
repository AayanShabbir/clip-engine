"""AGY bridge chat helper and modern clip-page hook generation."""
import json
import os
import re
import urllib.request

from clip_engine import config
from clip_engine.safety import masks

MAX_HOOK_WORDS = 8
HOOK_JACCARD = 0.6
SHORT_NAMES = {"stableronaldo": "ron", "jerma985": "jerma", "kaicenat": "kai",
               "jasontheween": "jason", "lacy": "lacy", "xqc": "xqc",
               "caseoh_": "caseoh", "theburntpeanut": "peanut",
               "hutchmf": "hutch", "brucedropemoff": "bruce"}
_DANGLING = {"and", "it's", "the", "to", "of", "a", "is", "in", "on", "at",
             "with", "for", "but", "my", "your", "mid", "while", "during"}
_HASHTAGS = "#gta6 #gta6clips #twitch #fyp"
_GENERIC_HOOK = re.compile(r"^(?:\w+\s+)?(?:DID SOMETHING|IS THE NEW|X IS THE NEW Y)\b", re.I)

HOOK_PROMPT = """Write top-2026 clip-page hooks for a 16-24 year old TikTok user; funny > informative. Include Gen-Z reaction, chat/POV meme, quote-bait, and absurd takes; never generic like 'X did something' or 'X is the new Y'. Return exactly 6 distinct candidate hooks and the single pick most likely to be tapped. Use the clip context/transcript, be truthful, max 8 words per hook and at most one emoji. JSON only: {{"candidates":[six strings],"pick":string}}
Clip: {context}
Streamer: {name}
Transcript: {transcript}"""


def short_name(login):
    """Friendly display name, with a clean login fallback."""
    l = (login or "").lower()
    return SHORT_NAMES.get(l, re.sub(r"[0-9_]", "", l))


def chat(prompt, max_tokens=120, temperature=0.2, timeout=30):
    body = {"model": config.LLM_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens, "temperature": temperature}
    key = os.environ.get("OPENCODE_GO_API_KEY") or os.environ.get("LLM_API_KEY")
    req = urllib.request.Request(
        config.LLM_BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + (key or ""),
                 "User-Agent": "stream-clipper/1.0",
                 "x-opencode-session": config.LLM_SESSION})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.loads(r.read())
    return (out["choices"][0]["message"]["content"] or "").strip()


def ask_json(prompt, fallback=None):
    """chat() wrapped, parsing a JSON object out of the reply."""
    try:
        raw = chat(prompt)
        s, e = raw.find("{"), raw.rfind("}")
        if s >= 0 and e > s:
            return json.loads(raw[s:e + 1])
    except Exception as e:
        print(f"[sc] llm json failed: {e.__class__.__name__}", flush=True)
    return fallback


def _trim_dangling(s):
    words = s.split()
    while words and words[-1].strip(".,!?;:'\"").lower() in _DANGLING:
        words.pop()
    return " ".join(words)


def postprocess_hook(text, name=None):
    """Normalize a model hook and reject generic/non-hook text."""
    s = re.sub(r"#\S+", "", (text or "").strip().strip('"'))
    s = re.sub(r"\s+", " ", s).strip()
    words = s.split()
    if not s or len(re.findall(r"[^\w\s]", s)) > 2:
        return ""
    s = " ".join(words[:MAX_HOOK_WORDS])
    words = s.split()
    if sum(1 for c in s if ord(c) >= 0x1F000 or 0x2600 <= ord(c) <= 0x27BF) > 1:
        return ""
    if _GENERIC_HOOK.match(s) or len(words) < 2:
        return ""
    return _trim_dangling(masks.mask(s))


def _norm_hook(text):
    return set(re.sub(r"[^a-z0-9' ]", "", (text or "").lower()).split())


def jaccard(a, b):
    A, B = _norm_hook(a), _norm_hook(b)
    return len(A & B) / len(A | B) if (A or B) else 0.0


def recent_hooks(limit=200):
    """Last `limit` hooks ever queued/posted (posts.hook, newest first)."""
    from clip_engine import store as state
    con = state.connect()
    try:
        return [r[0] for r in con.execute(
            "SELECT hook FROM posts WHERE hook IS NOT NULL"
            " ORDER BY id DESC LIMIT ?", (limit,))]
    finally:
        con.close()


def is_unique(hook, hooks):
    """Word-overlap Jaccard < HOOK_JACCARD against every recent hook."""
    return all(jaccard(hook, h) < HOOK_JACCARD for h in hooks)


def pick_unique(cands, hooks):
    """First candidate unique against the recent-hook list, else None."""
    for c in cands:
        if c and is_unique(c, hooks):
            return c
    return None


def hook_for(transcript, context="GTA 6 clip", streamer=None, hooks=None):
    """One AGY call returns six options and a preferred pick; uniqueness is
    enforced against the last 200 hooks before returning the selected hook."""
    name = short_name(streamer) if streamer else "streamer"
    try:
        raw = chat(HOOK_PROMPT.format(context=context, name=name,
                                      transcript=transcript[:600]), max_tokens=600)
        data = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
        raw_cands = data.get("candidates", [])
        if len(raw_cands) != 6:
            raise ValueError("expected six hook candidates")
        cands = [postprocess_hook(c) for c in raw_cands]
        cands = [c for c in cands if c]
        pick = postprocess_hook(data.get("pick", ""))
    except Exception as e:
        print(f"[sc] hook llm failed: {e.__class__.__name__}", flush=True)
        cands, pick = [], ""
    print(f"[sc] hook candidates: {cands}", flush=True)
    recent = recent_hooks() if hooks is None else hooks
    hook = pick if pick and pick in cands and is_unique(pick, recent) else pick_unique(cands, recent)
    if not hook:
        return {"hook": None, "post_caption": "", "candidates": cands}
    tags = _HASHTAGS + (f" #{streamer.lower()}" if streamer else "")
    post = f"{hook} 🎥 twitch.tv/{streamer} {tags}" if streamer else f"{hook} {tags}"
    return {"hook": hook, "post_caption": post, "candidates": cands}
