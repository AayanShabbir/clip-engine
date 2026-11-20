"""Stricter QA: vision models, fail-closed moment_gate, maximilian fixture."""
import os

import cv2
import pytest

from clip_engine import config
from clip_engine.safety import qa

FIXTURE_T5 = os.path.join(os.path.dirname(__file__), "fixtures",
                          "maximilian_dood_1748162286_t5.jpg")
FIXTURE_T1 = os.path.join(os.path.dirname(__file__), "fixtures",
                          "maximilian_dood_1748162286_t1.jpg")
HOOK = "POV: the radio broke mid vehicular manslaughter"


def test_vision_models_never_include_text_llm(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "glm-5.3-flash")
    monkeypatch.delenv("VISION_MODEL", raising=False)
    models = config.vision_models()
    assert "glm-5.3-flash" not in models
    assert config.PINNED_VISION_MODEL in models
    assert all("glm" not in m.lower() for m in models)


def test_vision_model_env_text_is_ignored(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "glm-5.3-flash")
    monkeypatch.setenv("VISION_MODEL", "glm-5.3-flash")
    models = config.vision_models()
    assert models[0] == config.PINNED_VISION_MODEL
    assert "glm-5.3-flash" not in models


def test_parse_verdict_failed_letter_beats_pass():
    passed, letters, _ = qa.parse_verdict("PASS but (g) radio wheel")
    assert not passed and "g" in letters


def test_moment_gate_fail_closed_on_error(monkeypatch):
    monkeypatch.setattr(qa.nsfw, "sample_frames", lambda *a, **k: [])
    assert qa.moment_gate("missing.mp4") == (False, True)


def test_moment_gate_fail_closed_on_vision_error(monkeypatch, tmp_path):
    p = tmp_path / "f.jpg"
    p.write_bytes(b"\xff\xd8fake")
    monkeypatch.setattr(qa.nsfw, "sample_frames", lambda *a, **k: [str(p)])

    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(qa, "_vision_text", boom)
    gameplay, captions = qa.moment_gate("x.mp4")
    assert gameplay is False
    assert captions is True


def test_maximilian_fixture_fails_code_qa():
    assert os.path.isfile(FIXTURE_T5)
    im = cv2.imread(FIXTURE_T5)
    assert im is not None
    reasons = qa.code_reject_reasons(im, hook=HOOK)
    assert reasons, "radio-wheel still must fail the code gate"
    lap, can = qa.blur_score(im)
    assert lap < qa.LAP_MIN or can < qa.CANNY_MIN
    assert qa.radio_wheel_like(im)
    assert not qa.character_visible(im)
    for path in (FIXTURE_T5, FIXTURE_T1):
        r = qa.inspect_image(path, hook=HOOK)
        assert r, path
