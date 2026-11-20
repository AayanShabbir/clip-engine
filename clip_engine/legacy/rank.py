import json, os, urllib.request

from clip_engine.legacy import clean
from clip_engine.legacy import gta_config as config

HOOK_SOURCE = "fallback"

_STYLE_PROMPT = {
    "comedy": " It is a short reaction line.",
    "gameplay": " It is a 'did you know' or 'look at this' style line.",
}
_DANGLING = {"and", "it's", "the", "to", "of", "a"}


def _trim_dangling(line):
    words = line.split()
    while words and words[-1].strip(".,!?;:'\"").lower() in _DANGLING:
        words.pop()
    return " ".join(words)


def hook_for(words, segments=None, context=None, style="action"):
    global HOOK_SOURCE
    if config.LLM_BASE_URL:
        try:
            hook = clean.mask(_llm_hook(words, context, style))
            HOOK_SOURCE = "llm"
            return hook
        except Exception as e:
            print(f"[clipper] hook llm failed: {e.__class__.__name__}; "
                  f"using fallback", flush=True)
    hook = _heuristic(words, segments)
    HOOK_SOURCE = "fallback"
    return hook


def _llm_hook(words, context=None, style="action"):
    text = " ".join(w["word"] for w in words)
    ctx = context or os.environ.get("HOOK_CONTEXT", "")
    prompt = ("Write a scroll-stopping hook for a vertical short, max 7 words, a "
              "complete phrase, never end on a dangling word (and, it's, the, to, "
              "of, a), no story claims or character names unless they are spoken "
              "in the transcript, no profanity, no hashtags, no emojis, no quotes."
              + _STYLE_PROMPT.get(style, "")
              + f" Context: {ctx}. Transcript: {text}. Reply with the hook only.")
    body = {"model": config.LLM_MODEL or "gpt-4o-mini",
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 24, "temperature": 0.2}
    key = config.LLM_API_KEY or os.environ.get("OPENCODE_GO_API_KEY")
    req = urllib.request.Request(
        config.LLM_BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + (key or ""),
                 "User-Agent": "gta-clipper/1.0",
                 # opencode Go refuses requests without a session id header
                 "x-opencode-session": "gta-clipper"})
    with urllib.request.urlopen(req, timeout=20) as r:
        out = json.loads(r.read())
    raw = (out["choices"][0]["message"]["content"] or "").strip()
    lines = raw.splitlines()
    line = (lines[0] if lines else "").strip().replace('"', "").strip()
    line = _trim_dangling(" ".join(line.split()[:7]))
    if len(line.split()) < 2:
        raise ValueError("hook too short after dangling-word trim")
    return line.upper()


def _split_lines(words):
    lines, cur = [], []
    for w in words:
        if cur and w["start"] - cur[-1]["end"] > 1.5:
            lines.append(cur)
            cur = []
        cur.append(w)
    if cur:
        lines.append(cur)
    return lines


def _energy(line):
    return sum(w["word"].strip(".,!?.\"").lower() in config.KEYWORDS for w in line) \
        + sum(w["word"].count("!") for w in line)


_TRAILING = '.,;:()"\''

def _pick(words, segments=None):
    src = segments if segments is not None else _split_lines(words)
    segs = [s for s in src if 2 <= len(s) <= 7]
    kw_segs = [s for s in segs
               if any(k in " ".join(w["word"] for w in s).lower() for k in config.KEYWORDS)]
    pool = kw_segs or segs
    if not pool:
        return None
    return " ".join(w["word"] for w in min(pool, key=len))


def _heuristic(words, segments=None):
    h = _pick(words, segments)
    if not h:
        return "WAIT FOR IT..."
    while h and h[-1] in _TRAILING:
        h = h[:-1]
    return clean.mask(h.upper())
