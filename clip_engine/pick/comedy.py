"""Hook generation: 2026 meme captions via the AI provider order.

Never calls the AGY bridge. chat() is the monkeypatch surface for tests.
"""
import json
import os
import re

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
_EMOJI_RE = re.compile(
    r"[\U0001F000-\U0001FAFF\U00002700-\U000027BF\U00002600-\U000026FF"
    r"\U0001F300-\U0001F9FF]")

HOOK_PROMPT = """Write top-2026 clip-page hooks for a 16-24 year old TikTok user.
Funny > informative. Brainrot / Gen-Z formats only, always true to the transcript.

Formats to mix (use several across the 6 candidates):
- 'bro really said 💀'
- 'nah this is crazy 😭'
- 'chat is he serious'
- 'POV: …'
- 'when the ___'
- 'him:' / 'me:'
- absurd understatement
- all-caps quote bait

Never generic like 'X did something' or 'X is the new Y'. Max 8 words, at most
one emoji. Return exactly 6 distinct candidates and the single pick most
likely to be tapped by a 16-24 year old. JSON only:
{{\"candidates\":[six strings],\"pick\":string}}

Few-shot (transcript → hook). Copy the ENERGY not the words unless they appear:
1. "bro I didn't even mean to hit her" → "bro really said 💀"
2. "are you serious right now chat" → "chat is he serious"
3. "I'm just gonna drive" [crashes] → "nah this is crazy 😭"
4. "watch this" [fails immediately] → "POV: you had it"
5. "that's not that bad" [explosion] → "when the understatement hits"
6. "I got this" [dies] → "him: I got this"
7. "it's fine it's fine" → "the it's fine was a lie"
8. "I'm him" → "I'M HIM 💀"
9. "wait wait wait" → "the wait wait wait era"
10. "oh no" → "oh no was an understatement"

Clip: {context}
Streamer: {name}
Transcript: {transcript}"""


def short_name(login):
    """Friendly display name, with a clean login fallback."""
    l = (login or "").lower()
    return SHORT_NAMES.get(l, re.sub(r"[0-9_]", "", l))


def chat(prompt, max_tokens=120, temperature=0.2, timeout=30):
    from clip_engine import ai
    return ai.chat(prompt, max_tokens=max_tokens, temperature=temperature,
                   timeout=timeout)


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


def _emoji_count(s):
    return len(_EMOJI_RE.findall(s or ""))


def _keep_one_emoji(s):
    seen = False
    out = []
    i = 0
    while i < len(s):
        m = _EMOJI_RE.match(s, i)
        if m:
            if not seen:
                out.append(m.group(0))
                seen = True
            i = m.end()
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def postprocess_hook(text, name=None):
    """Normalize a model hook and reject generic/non-hook text."""
    s = re.sub(r"#\S+", "", (text or "").strip().strip('"'))
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""
    s = _keep_one_emoji(s)
    s = re.sub(r"\s+", " ", s).strip()
    words = s.split()
    # punctuation excluding emoji (meme colons/quotes are allowed)
    punct = re.findall(r"[^\w\s]", s)
    punct_n = max(0, len(punct) - _emoji_count(s))
    if punct_n > 4:
        return ""
    s = " ".join(words[:MAX_HOOK_WORDS])
    words = s.split()
    if _emoji_count(s) > 1:
        s = _keep_one_emoji(s)
        words = s.split()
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


def fallback_hooks(transcript, name="streamer"):
    """Deterministic meme-ish candidates when no AI provider is reachable."""
    words = [w for w in re.findall(r"[A-Za-z']+", transcript or "") if w]
    snippet = " ".join(words[:6]) if words else "this clip"
    quote = " ".join(words[:4]).upper() if words else "NO WAY"
    return [
        f"bro really said 💀",
        f"nah this is crazy 😭",
        f"chat is he serious",
        f"POV: {snippet}"[:48],
        f"when the {name} happens",
        f"{quote} 💀" if len(quote.split()) >= 2 else f"him: {snippet[:24]}",
    ]


def hook_for(transcript, context="GTA 6 clip", streamer=None, hooks=None):
    """One call returns six options and a preferred pick; uniqueness is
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
