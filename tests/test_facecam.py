"""Facecam box: grouping of fixture face boxes, crop math, no-face fallback."""
import pytest

from clip_engine.edit import layout as facecam

FW, FH = 1920, 1080


def fixture_frames(boxes_per_frame):
    """Fake downscaled frames; detect_faces monkeypatched to return fixture boxes."""
    class F:  # minimal frame stand-in: shape[1] used for scaling
        shape = (270, 480, 3)
    frames = []
    for boxes in boxes_per_frame:
        f = F()
        f._boxes = boxes
        frames.append(f)
    return frames


@pytest.fixture
def patch_detect(monkeypatch):
    def _set(boxes_per_frame):
        frames = fixture_frames(boxes_per_frame)
        monkeypatch.setattr(facecam, "detect_faces", lambda fr: fr._boxes)
        return frames
    return _set


def test_stable_box_majority_and_scale(patch_detect):
    # same face (scaled 1/4 down) in 3 of 4 frames; outlier in one
    frames = patch_detect([
        [(100, 25, 50, 50)],
        [(100, 25, 50, 50)],
        [(100, 25, 50, 50)],
        [(10, 10, 60, 60)],
    ])
    box = facecam.stable_box(frames, FW, FH)
    assert box is not None
    assert 0 < box["x"] < 1 and 0 < box["y"] < 1 and 0 < box["w"] < 1 and 0 < box["h"] < 1
    assert box["x"] == pytest.approx(400 / FW, abs=0.01)
    assert box["w"] == pytest.approx(200 / FW, abs=0.01)


def test_stable_box_no_face_returns_none(patch_detect):
    assert facecam.stable_box(patch_detect([[], [], []]), FW, FH) is None


def test_detect_faces_empty_on_synthetic_blank():
    import numpy as np
    frame = np.zeros((270, 480, 3), dtype=np.uint8)
    assert tuple(facecam.detect_faces(frame)) == ()


def test_expand_to_crop_keeps_target_ar_and_bounds():
    box = {"x": 0.2, "y": 0.05, "w": 0.1, "h": 0.18}   # face in upper area
    target_ar = 1080 / 768        # caption/layout seam crop aspect (W / face_h)
    cx, cy, cw, ch = facecam.expand_to_crop(box, FW, FH, target_ar)
    assert cw / ch == pytest.approx(target_ar, rel=0.01)
    assert 0 <= cx and cx + cw <= FW
    assert 0 <= cy and cy + ch <= FH
    # face center stays inside the crop
    fx = (box["x"] + box["w"] / 2) * FW
    fy = (box["y"] + box["h"] / 2) * FH
    assert cx <= fx <= cx + cw and cy <= fy <= cy + ch
