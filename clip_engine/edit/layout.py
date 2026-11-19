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


def detect_faces(frame_bgr):
    """Boxes (x,y,w,h) of faces in one BGR frame (YuNet DNN; cv2>=5 has no
    CascadeClassifier)."""
    import cv2
    h, w = frame_bgr.shape[:2]
    _, faces = _detector(w, h).detect(frame_bgr)
    if faces is None:
        return []
    return [(int(f[0]), int(f[1]), int(f[2]), int(f[3])) for f in faces]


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
