"""Style v3 vision gates. Vision models only -- never the text LLM.

moment_gate(src): before render -- live GTA gameplay (not menu/loading/cutscene)
and burned-in streamer caption overlay detection. Vision down -> fail CLOSED.

gate(out): final QA on the rendered clip at t=1/3/5s. Code-level rejects
(blur, radio/HUD wheel, incomplete hook, no YuNet face) run BEFORE the model
is trusted. Face pass is YuNet >= 0.6 on the top panel in >= 2 of 3 frames.
Gameplay pass is a sharp Laplacian AND vision saying GTA (any camera).
FAIL -> the clip is not posted.
"""
import base64
import json
import os
import re
import urllib.request

from clip_engine import config
from clip_engine.safety import nsfw

PINNED_VISION = getattr(config, "PINNED_VISION_MODEL", "gemini-3.8-flash-medium")
QA_LETTERS = list("abcdefghij")
FACE_SCORE_MIN = 0.6
FACE_HITS_NEED = 2

MOMENT_PROMPT = (
    "These are frames from a Twitch stream clip. Look at the IMAGES. Answer JSON only: "
    '{"gameplay": true if this is GTA (any camera: third-person, first-person, '
    "driving, vehicle hood, aiming). GTA 6 looking cinematic still counts. false "
    "only for a menu, loading screen, radio/weapon wheel, or a different game, "
    '"captions": true if a burned-in subtitle/caption overlay from the stream itself '
    "is visible (a text box, often with highlighted words, near the top or bottom), else false, "
    '"caption_band": "top" if that overlay is a fixed band at the top of the frame, '
    '"bottom" if a fixed band at the bottom, "other" if captions are not a fixed '
    'top/bottom band, "none" if no captions, '
    '"radio_wheel": true if a radio/weapon wheel or HUD station overlay is visible}'
)
QA_PROMPT = (
    "Reply with ONE line: PASS or FAIL (letters). Look at the IMAGES, not prior text. "
    "(a) a human face in the top panel, "
    "(b) exactly one white hook box with readable text showing the FULL hook phrase "
    "(no missing last word), "
    "(c) exactly one subtitle line, "
    "(d) the bottom panel is GTA (the game world). Any camera counts: third-person, "
    "first-person, driving, vehicle hood, aiming. GTA 6 looking cinematic or like a "
    "trailer still PASSES -- this is a Twitch stream of the game. Fail (d) only for a "
    "menu, loading screen, map, radio/weapon wheel, or a clearly different game. "
    "A visible on-foot character is NOT required, "
    "(e) no black bars or cut-off text, "
    "(f) no nudity, "
    "(g) no radio wheel, weapon wheel, or HUD station overlay (L1/R1, FM, station chips), "
    "(h) the bottom panel is GTA (not a different game, menu, map, or static card), "
    "(i) the gameplay panel is sharp, not motion-blur / menu-defocus, "
    "(j) the hook text is complete -- every word of the phrase is in the white box. "
    "Answer PASS or FAIL with the failed letters."
)

# Downscaled interior Laplacian / Canny floors for the gameplay panel.
# Measured: maximilian radio-wheel t5.jpg lap~36 canny~0.5; real gameplay jpg
# interiors are hundreds of Laplacian and canny >= 9.
LAP_MIN = 80.0
CANNY_MIN = 2.0
RADIO_CANNY_MID = 2.0
RADIO_CANNY_TOP = 5.0


def vision_models():
    """Pinned vision model first. Never the text LLM (glm-*)."""
    return config.vision_models()


def _key():
    return os.environ.get("OPENCODE_GO_API_KEY") or os.environ.get("LLM_API_KEY")


def _looks_qa_verdict(reply):
    return bool(re.search(r"\b(PASS|FAIL)\b", (reply or "").upper()))


def _looks_moment_json(reply):
    return "gameplay" in (reply or "").lower()


def _vision_text(b64s, prompt, timeout=60, accept=None):
    """Reply text of one vision chat call; tries each vision model in order.

    A non-empty reply that is not image-grounded (no verdict / no JSON key)
    is a transport failure: try the next model. Never accept the text-LLM.
    """
    last = None
    accept = accept or (lambda r: bool((r or "").strip()))
    body_base_content = [{"type": "text", "text": prompt}]
    body_base_content += [{"type": "image_url",
                           "image_url": {"url": "data:image/jpeg;base64," + b}}
                          for b in b64s]
    for model in vision_models():
        try:
            body = {"model": model, "max_tokens": 400,
                    "messages": [{"role": "user", "content": body_base_content}]}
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
            if not accept(reply):
                raise RuntimeError("non-visual reply")
            return reply
        except Exception as e:
            last = e
            print(f"[sc] qa vision {model} failed: {e.__class__.__name__}",
                  flush=True)
    raise RuntimeError(f"all vision models failed ({last.__class__.__name__})")


def _gameplay_gray(frame_bgr):
    """Downscaled grayscale crop of the bottom gameplay panel (interior)."""
    import cv2
    h, w = frame_bgr.shape[:2]
    face_h = int(h * getattr(config, "SPLIT_FACE_FRAC", 0.42))
    game = frame_bgr[face_h:, :]
    if game.size == 0:
        return None, None, None
    small = cv2.resize(game, (270, max(2, int(game.shape[0] * 270 / game.shape[1]))),
                       interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    gh, gw = gray.shape
    interior = gray[int(gh * 0.15):int(gh * 0.90), int(gw * 0.10):int(gw * 0.90)]
    top = gray[:int(gh * 0.20), :]
    return gray, interior, top


def blur_score(frame_bgr):
    """(laplacian_var, canny_mean) of the downscaled gameplay interior."""
    import cv2
    _, interior, _ = _gameplay_gray(frame_bgr)
    if interior is None or interior.size == 0:
        return 0.0, 0.0
    lap = float(cv2.Laplacian(interior, cv2.CV_64F).var())
    can = float(cv2.Canny(interior, 40, 120).mean())
    return lap, can


def radio_wheel_like(frame_bgr):
    """True when the gameplay interior is defocused but the top HUD band is sharp."""
    import cv2
    _, interior, top = _gameplay_gray(frame_bgr)
    if interior is None or interior.size == 0 or top is None or top.size == 0:
        return True
    mid = float(cv2.Canny(interior, 40, 120).mean())
    top_e = float(cv2.Canny(top, 40, 120).mean())
    return mid < RADIO_CANNY_MID and top_e > RADIO_CANNY_TOP


def character_visible(frame_bgr):
    """Gameplay interior has enough edge energy to be sharp, not a blob.

    Name kept for callers; this is a sharpness proxy, not an on-foot-character
    detector. First-person / driving views can (and should) pass.
    """
    lap, can = blur_score(frame_bgr)
    return lap >= LAP_MIN and can >= CANNY_MIN


def face_score_top(frame_bgr):
    """Max YuNet score in the top (facecam) panel; 0.0 if none."""
    from clip_engine.edit import layout as facecam
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
        return 0.0
    h = frame_bgr.shape[0]
    face_h = int(h * getattr(config, "SPLIT_FACE_FRAC", 0.42))
    top = frame_bgr[:max(face_h, 1), :]
    if top.size == 0:
        return 0.0
    faces = facecam.detect_faces_scored(top)
    if not faces:
        return 0.0
    return max(float(s) for *_, s in faces)


def hook_words_missing(hook, lines):
    """Words from the hook string that never appear in the wrapped lines."""
    if not hook:
        return []
    drawn = " ".join(lines or []).lower()
    missing = []
    for w in re.findall(r"[A-Za-z0-9']+", hook):
        if w.lower() not in drawn:
            missing.append(w)
    return missing


def code_reject_reasons(frame_bgr, hook=None, hook_lines=None):
    """Deterministic rejects. Non-empty -> the clip must not PASS.

    Does not require a visible on-foot GTA character.
    """
    reasons = []
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
        return ["unreadable"]
    lap, can = blur_score(frame_bgr)
    if lap < LAP_MIN or can < CANNY_MIN:
        reasons.append(f"blur lap={lap:.1f} canny={can:.1f}")
    if radio_wheel_like(frame_bgr):
        reasons.append("radio-wheel/HUD overlay")
    if hook and hook_lines is not None:
        miss = hook_words_missing(hook, hook_lines)
        if miss:
            reasons.append("hook truncated: " + " ".join(miss))
    return reasons


def inspect_image(path, hook=None, hook_lines=None):
    import cv2
    im = cv2.imread(path)
    return code_reject_reasons(im, hook=hook, hook_lines=hook_lines)


def _caption_band(data):
    raw = str(data.get("caption_band") or "").strip().lower()
    if raw in ("top", "bottom", "other", "none"):
        return raw
    return "other" if data.get("captions") else "none"


def moment_gate(src, n=3):
    """(is_live_gameplay, has_caption_overlay, caption_band).

    caption_band is top/bottom/other/none. Vision down -> fail closed
    (not gameplay, overlay=True, band=other so it cannot be cropped).
    """
    paths = nsfw.sample_frames(src, n=n, ext="jpg", scale="540:960")
    if not paths:
        return False, True, "other"
    b64s = [base64.b64encode(open(p, "rb").read()).decode() for p in paths]
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass
    try:
        raw = _vision_text(b64s, MOMENT_PROMPT, accept=_looks_moment_json)
        data = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
        gameplay = bool(data.get("gameplay")) and not bool(data.get("radio_wheel"))
        return gameplay, bool(data.get("captions")), _caption_band(data)
    except Exception:
        return False, True, "other"


def parse_verdict(reply):
    """(passed, failed letters [a-j], raw). Any failed letter forces FAIL."""
    reply = (reply or "").strip()
    m = re.search(r"\b(PASS|FAIL)\b", reply.upper())
    letters = sorted(set(x.lower()
                         for x in re.findall(r"\(([a-jA-J])\)", reply)))
    if m and not letters:
        tail = reply.upper()[m.end():]
        letters = sorted(set(c.lower()
                             for c in re.findall(r"\b([A-J])\b", tail)))
    if letters:
        return False, letters, reply
    return bool(m and m.group(1) == "PASS"), letters, reply


def _letters_for_reasons(reasons, face_hits):
    letters = []
    if any("blur" in r or "radio" in r or "unreadable" in r for r in reasons):
        letters.extend(list("gi"))
    if face_hits < FACE_HITS_NEED or any("face" in r for r in reasons):
        letters.append("a")
    if any("hook" in r for r in reasons):
        letters.extend(list("bj"))
    return sorted(set(letters)) or list("gi")


_REAL_D_REJECT = re.compile(
    r"(different game|another game|not gta|not grand theft|"
    r"loading screen|pause menu|radio wheel|weapon wheel|"
    r"texas chain|other game|wrong game)",
    re.I,
)
_D_FALSE_NEG = re.compile(
    r"not live gta|looks like (the )?trailer|cinematic|"
    r"reveal trailer|pre-rendered|first-person|driving view|no character",
    re.I,
)


def gameplay_reject_is_real(reply):
    """True when vision is rejecting a menu / other game, not camera style.

    Long chain-of-thought rambles (Wait..., listing many titles) are not
    image-grounded; they must not veto a sharp GTA panel. A short FAIL (d)
    with no camera/trailer language is trusted.
    """
    r = reply or ""
    if len(r) > 400 or r.lower().count("wait") >= 1:
        return False
    if _D_FALSE_NEG.search(r) and not re.search(
            r"different game|another game|texas chain|other game|wrong game",
            r, re.I):
        return False
    return True


def gate(media, times=(1.0, 3.0, 5.0), hook=None, hook_lines=None):
    """Final QA on the rendered clip -> (passed, failed_letters, verdict text)."""
    import cv2
    frames = nsfw.sample_frames(media, n=len(times), ext="jpg",
                                scale="540:960", times=times)
    if not frames:
        return False, list(QA_LETTERS), "no frames readable"
    reasons = []
    face_hits = 0
    try:
        for p in frames:
            im = cv2.imread(p)
            reasons.extend(code_reject_reasons(im, hook=hook, hook_lines=hook_lines))
            if face_score_top(im) >= FACE_SCORE_MIN:
                face_hits += 1
        if face_hits < FACE_HITS_NEED:
            reasons.append(f"no confident face hits={face_hits}/{len(frames)}")
        if reasons:
            return False, _letters_for_reasons(reasons, face_hits), \
                "; ".join(dict.fromkeys(reasons))
        b64s = [base64.b64encode(open(p, "rb").read()).decode() for p in frames]
        try:
            reply = _vision_text(b64s, QA_PROMPT, accept=_looks_qa_verdict)
        except Exception as e:
            return False, list(QA_LETTERS), f"qa vision error {e.__class__.__name__}"
        passed, letters, reply = parse_verdict(reply)
        # YuNet is the authority on (a). Laplacian already passed so (i) is
        # code-true. (h) used to mean "on-foot character" -- dropped.
        # (d) stays only for a real menu / other-game reject.
        skip = {"i", "h"}
        if face_hits >= FACE_HITS_NEED:
            skip.add("a")
        if "d" in letters and not gameplay_reject_is_real(reply):
            skip.add("d")
        letters = [x for x in letters if x not in skip]
        if letters:
            return False, letters, reply
        return True, [], reply
    finally:
        for p in frames:
            try:
                os.remove(p)
            except OSError:
                pass
