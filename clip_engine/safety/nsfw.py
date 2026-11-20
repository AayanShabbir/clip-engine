"""Content-safety gate: opennsfw2 (cheap floor) + vision model on 4 frames.

opennsfw2 is trained on real photos — stylized GTA renders can slip under
threshold, so 4 frames (540x960 JPEG) are also sent to the OpenCode Go
vision model (gemini-4-argon, fallback qwen3.8-flash). Drop if ANY vision
frame is UNSAFE or opennsfw2 > THRESHOLD. If both vision models error,
fail closed -> 'review' (no post).
"""
import base64
import json
import os
import subprocess
import urllib.request

from clip_engine import config

THRESHOLD = float(os.environ.get("SC_NSFW_THRESHOLD", "0.5"))
_FRAMES = 6
_VISION_FRAMES = 4
_PROMPT = ("This is a frame from a GTA video game clip. Does it show nudity, "
           "a sex scene, or sexual content (including in-game/rendered "
           "characters)? Answer SAFE or UNSAFE only.")
_fn = None


def _model():
    global _fn
    if _fn is None:
        import opennsfw2
        _fn = opennsfw2.predict_image
    return _fn


def sample_frames(media, n=_FRAMES, ext="png", scale=None, times=None):
    """Extract frames at `times` (seconds) or n even timestamps. Returns paths."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", media], capture_output=True, text=True)
    try:
        dur = float(r.stdout.strip())
    except ValueError:
        return []
    os.makedirs(config.WORK_DIR, exist_ok=True)
    base = os.path.splitext(os.path.basename(media))[0]
    vf = ["-vf", "scale=" + scale] if scale else []
    if times:
        stamps = [float(t) for t in times]
    else:
        stamps = [dur * (i + 0.5) / n for i in range(n)]
    paths = []
    for i, t in enumerate(stamps):
        t = min(max(0.0, t), max(dur - 0.05, 0.0))
        out = os.path.join(config.WORK_DIR, f"{base}.nsfw{i}.{ext}")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(t),
                        "-i", media, "-frames:v", "1", *vf, out],
                       capture_output=True)
        if os.path.exists(out):
            paths.append(out)
    return paths


def score_clip(media):
    """Max opennsfw2 probability across sampled frames (0.0 if none readable)."""
    fn = _model()
    paths = sample_frames(media)
    if not paths:
        return 0.0
    score = max(fn(p) for p in paths)
    for p in paths:
        os.remove(p)
    return float(score)


def verdict(score):
    return score >= THRESHOLD


def _vision_verdict(b64, model, timeout=60):
    """True if the model judges the frame UNSAFE; raises on transport error."""
    body = {"model": model, "max_tokens": 400, "messages": [{
        "role": "user",
        "content": [{"type": "text", "text": _PROMPT},
                    {"type": "image_url",
                     "image_url": {"url": "data:image/jpeg;base64," + b64}}]}]}
    req = urllib.request.Request(
        config.VISION_BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + (os.environ.get(
                     "OPENCODE_GO_API_KEY") or os.environ.get(
                     "LLM_API_KEY") or ""),
                 "User-Agent": "gta-clipper/1.0",
                 "x-opencode-session": "stream-clipper-nsfw"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.loads(r.read())
    reply = (out["choices"][0]["message"]["content"] or "").strip().upper()
    if "UNSAFE" not in reply and "SAFE" not in reply:
        raise RuntimeError("non-visual nsfw reply")
    return "UNSAFE" in reply


def _vision_check(b64s):
    """(per-frame UNSAFE list, model used or None) — each model tries all frames."""
    from clip_engine import ai
    if ai.github_available():
        try:
            out = []
            for b in b64s:
                reply = (ai.github_vision(_PROMPT, [b]) or "").strip().upper()
                if "UNSAFE" not in reply and "SAFE" not in reply:
                    raise RuntimeError("non-visual nsfw reply")
                out.append("UNSAFE" in reply)
            return out, "openai/gpt-4.1-mini"
        except Exception as e:
            print(f"[sc] nsfw github vision failed: {e.__class__.__name__}",
                  flush=True)
    for model in config.vision_models():
        try:
            return [_vision_verdict(b, model) for b in b64s], model
        except Exception as e:
            print(f"[sc] nsfw vision {model} failed: {e.__class__.__name__}",
                  flush=True)
    return [], None


def gate(media):
    """Full gate -> (status in {'ok','drop','review'}, opennsfw2 score, detail)."""
    score = score_clip(media)
    if verdict(score):
        return "drop", score, f"opennsfw2 {score:.3f}"
    paths = sample_frames(media, n=_VISION_FRAMES, ext="jpg", scale="540:960")
    if not paths:
        return "review", score, f"opennsfw2 {score:.3f}, no frames readable"
    b64s = [base64.b64encode(open(p, "rb").read()).decode() for p in paths]
    for p in paths:
        os.remove(p)
    verdicts, model = _vision_check(b64s)
    detail = f"opennsfw2 {score:.3f}, vision {model}: " \
             f"{['UNSAFE' if v else 'SAFE' for v in verdicts]}"
    if not model:
        return "review", score, f"opennsfw2 {score:.3f}, both vision models error"
    if any(verdicts):
        return "drop", score, detail
    return "ok", score, detail
