"""Facecam box detection with OpenCV, cached per streamer in facecam.json.

The box is a fraction-of-frame crop window {x,y,w,h} (0-1 floats) that contains
the streamer's webcam; find it once per streamer from a few full frames.
"""
import json
import os
import subprocess
import tempfile

from clip_engine import config

MODEL = os.path.join(config.ROOT, "assets", "yunet.onnx")
DET = None


def _detector(frame_w, frame_h):
    global DET
    if DET is None:
        import cv2
        DET = cv2.FaceDetectorYN.create(
            MODEL, "", (frame_w, frame_h), score_threshold=0.6)
    DET.setInputSize((frame_w, frame_h))
    return DET


def detect_faces_scored(frame_bgr):
    """Boxes (x, y, w, h, score) of faces in one BGR frame (YuNet DNN)."""
    h, w = frame_bgr.shape[:2]
    _, faces = _detector(w, h).detect(frame_bgr)
    if faces is None:
        return []
    out = []
    for f in faces:
        score = float(f[14]) if len(f) > 14 else 0.0
        out.append((int(f[0]), int(f[1]), int(f[2]), int(f[3]), score))
    return out


def detect_faces(frame_bgr):
    """Boxes (x,y,w,h) of faces in one BGR frame (YuNet DNN; cv2>=5 has no
    CascadeClassifier)."""
    return [(x, y, w, h) for x, y, w, h, _ in detect_faces_scored(frame_bgr)]


def grab_frames(video, times=(1.0, 3.0, 5.0, 7.0), size=480):
    """Downscaled BGR frames at given seconds (face detection needs no more)."""
    import cv2
    frames = []
    for t in times:
        with tempfile.NamedTemporaryFile(suffix=".jpg", dir=config.WORK_DIR) as f:
            out = f.name
        r = subprocess.run(["ffmpeg", "-y", "-ss", str(t), "-i", video,
                            "-frames:v", "1", "-vf", f"scale=-2:{size}", out],
                           capture_output=True)
        if r.returncode == 0 and os.path.exists(out):
            img = cv2.imread(out)
            if img is not None:
                frames.append(img)
            os.remove(out)
    return frames


def stable_box(frames, fw, fh):
    """Pick the face box present in most frames (scaled back to full frame)."""
    scale = fw / frames[0].shape[1]
    boxes = []
    for fr in frames:
        for x, y, w, h in detect_faces(fr):
            boxes.append((int(x * scale), int(y * scale), int(w * scale), int(h * scale)))
    if not boxes:
        return None
    # median box of the group whose size is within 30% of the median face width
    widths = sorted(b[2] for b in boxes)
    med_w = widths[len(widths) // 2]
    group = [b for b in boxes if abs(b[2] - med_w) <= 0.3 * med_w]
    group.sort()
    n = len(group)
    x, y, w, h = group[n // 2]
    return {"x": round(x / fw, 4), "y": round(y / fh, 4),
            "w": round(w / fw, 4), "h": round(h / fh, 4)}


def facecam_box(streamer, video, fw=1920, fh=1080, cache=None, force=False):
    """Cached fraction box for this streamer; None = no facecam (full-frame crop)."""
    cache = cache if cache is not None else load_cache()
    if not force and streamer in cache:
        return cache[streamer]
    frames = grab_frames(video)
    box = stable_box(frames, fw, fh) if frames else None
    cache[streamer] = box
    save_cache(cache)
    return box


def validate_box(box, video, need=3, samples=5):
    """Re-validate a cached box against THIS clip: a confident face must land
    inside the box on >= `need` of `samples` frames, else the cached box is
    wrong for this clip (False -> caller renders full-frame)."""
    times = tuple(1.0 + 2.0 * i for i in range(samples))
    hits = 0
    for fr in grab_frames(video, times=times):
        fw_, fh_ = fr.shape[1], fr.shape[0]
        scale = 1.0 / fw_
        for x, y, w, h in detect_faces(fr):
            cx, cy = (x + w / 2) * scale, (y + h / 2) * (1.0 / fh_)
            grown_w, grown_h = box["w"] * 0.5, box["h"] * 0.5
            if (box["x"] - grown_w <= cx <= box["x"] + box["w"] + grown_w
                    and box["y"] - grown_h <= cy <= box["y"] + box["h"] + grown_h):
                hits += 1
                break
    return hits >= need


def load_cache():
    if os.path.exists(config.FACECAM_JSON):
        return json.load(open(config.FACECAM_JSON))
    return {}


def save_cache(cache):
    with open(config.FACECAM_JSON, "w") as f:
        json.dump(cache, f, indent=1)


def expand_to_crop(box, fw, fh, target_ar, pad=0.6):
    """v3 headshot: face box padded ~60% total, centred on the face, cropped
    to target aspect (w/h). Returns (cx, cy, cw, ch) in source pixels."""
    x, y, w, h = box["x"] * fw, box["y"] * fh, box["w"] * fw, box["h"] * fh
    cw = max(w * (1 + pad), h * (1 + pad) * target_ar)   # pad keeps both axes
    ch = cw / target_ar
    cw, ch = min(cw, fw), min(ch, fh)          # crop must fit the frame
    cx = min(max(x + w / 2 - cw / 2, 0), fw - cw)   # centred on the face
    cy = min(max(y + h / 2 - ch / 2, 0), fh - ch)
    return int(cx), int(cy), int(cw), int(ch)


def require_face(streamer, src, need=4, samples=5):
    """v3 gate: a confident face must land on >= need of `samples` frames
    (cached box re-validated, one force re-detect allowed). None = the clip
    is NOT postable — no full-frame fallback for posting."""
    box = facecam_box(streamer, src)
    if box and validate_box(box, src, need=need, samples=samples):
        return box
    box = facecam_box(streamer, src, force=True)
    if box and validate_box(box, src, need=need, samples=samples):
        return box
    return None


def crop_fracs(overlay_band=None):
    """Top/bottom source crop fractions.

    A streamer caption overlay in a fixed top/bottom band steals from the
    opposite HUD/subtitle crop so 1080p still fills at MAX_GAME_ZOOM.
    A band thicker than GAME_TOP+GAME_SUB spends extra gameplay height and
    may fail the zoom cap (caller then drops the clip).
    """
    top = float(config.GAME_TOP_CROP_FRAC)
    bot = float(config.GAME_SUB_CROP_FRAC)
    budget = top + bot
    need = float(getattr(config, "OVERLAY_BAND_FRAC", 0.18))
    band = (overlay_band or "").lower()
    if band == "bottom":
        bot = max(bot, need)
        top = max(0.0, budget - bot)
    elif band == "top":
        top = max(top, need)
        bot = max(0.0, budget - top)
    return top, bot


def gameplay_window(sw, sh, exclude_px, out_w, out_h, max_zoom=None,
                    top_frac=None, bot_frac=None, overlay_band=None):
    """Center-biased gameplay crop in source pixels, zoom capped.

    Gameplay is the source minus the facecam box (exclude_px = fx,fy,fw,fh),
    after cutting the top GAME_TOP_CROP_FRAC (radio/HUD) and bottom
    GAME_SUB_CROP_FRAC (game subtitles). The crop is as large as possible
    (least zoom) that still fills the output panel, shifted as little as
    needed to clear the facecam. Returns (x, y, w, h) or None when the
    source is mostly one camera and no gameplay region can fill the panel
    at <= MAX_GAME_ZOOM.
    """
    max_zoom = config.MAX_GAME_ZOOM if max_zoom is None else max_zoom
    if top_frac is None or bot_frac is None:
        t2, b2 = crop_fracs(overlay_band)
        top_frac = t2 if top_frac is None else top_frac
        bot_frac = b2 if bot_frac is None else bot_frac
    top = int(sh * top_frac)
    bot = int(sh * bot_frac)
    ax, ay, aw, ah = 0, top, sw, sh - top - bot
    aw -= aw % 2
    ah -= ah % 2
    min_cw = out_w / max_zoom
    min_ch = out_h / max_zoom
    if aw < min_cw or ah < min_ch:
        return None
    target_ar = out_w / out_h
    if ah * target_ar <= aw:
        ch, cw = float(ah), ah * target_ar
    else:
        cw, ch = float(aw), aw / target_ar
    if max(out_w / cw, out_h / ch) > max_zoom + 1e-6:
        return None
    ideal_x = sw / 2 - cw / 2
    ideal_y = sh / 2 - ch / 2
    min_x, max_x = ax, ax + aw - cw
    min_y, max_y = ay, ay + ah - ch
    if max_x < min_x or max_y < min_y:
        return None
    ox = min(max(ideal_x, min_x), max_x)
    oy = min(max(ideal_y, min_y), max_y)
    ex, ey, ew, eh = (int(v) for v in exclude_px)

    def overlaps(x, y):
        return not (x + cw <= ex or x >= ex + ew or y + ch <= ey or y >= ey + eh)

    if overlaps(ox, oy):
        cands = [
            (ex + ew, oy), (ex - cw, oy),
            (ox, ey + eh), (ox, ey - ch),
            (ex + ew, ey + eh), (ex - cw, ey + eh),
            (ex + ew, ey - ch), (ex - cw, ey - ch),
        ]
        valid = []
        for cx_, cy_ in cands:
            cx_ = min(max(cx_, min_x), max_x)
            cy_ = min(max(cy_, min_y), max_y)
            if not overlaps(cx_, cy_):
                dist = (cx_ - ideal_x) ** 2 + (cy_ - ideal_y) ** 2
                valid.append((dist, cx_, cy_))
        if not valid:
            return None
        _, ox, oy = min(valid)
    x, y = int(round(ox)), int(round(oy))
    w, h = int(round(cw)), int(round(ch))
    x, y = max(0, x - x % 2), max(0, y - y % 2)
    w, h = max(2, w - w % 2), max(2, h - h % 2)
    if x + w > sw:
        w = (sw - x) - (sw - x) % 2
    if y + h > sh:
        h = (sh - y) - (sh - y) % 2
    if w < min_cw or h < min_ch:
        return None
    if max(out_w / w, out_h / h) > max_zoom + 1e-6:
        return None
    return x, y, w, h



def fills_panel(sw, sh, max_zoom=None, overlay_band=None):
    """True if a source of sw x sh can fill the gameplay panel at the zoom cap."""
    game_h = config.H - int(config.H * config.SPLIT_FACE_FRAC)
    return gameplay_window(sw, sh, (0, 0, 2, 2), config.W, game_h,
                           max_zoom=max_zoom, overlay_band=overlay_band) is not None
