"""Stricter QA: vision models, fail-closed moment_gate, fixtures."""
import os
import shutil

import cv2
import pytest

from clip_engine import config
from clip_engine.safety import qa

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
NEG_T5 = os.path.join(FIX, "maximilian_dood_1748162286_t5.jpg")
NEG_T1 = os.path.join(FIX, "maximilian_dood_1748162286_t1.jpg")
HOOK = "POV: the radio broke mid vehicular manslaughter"

POS = {
    "caseoh__511986265": "he predicted her hip snapping in 4k",
    "maximilian_dood_1129340110": "he did NOT stutter reading that",
}


def _pos_paths(stem):
    return [os.path.join(FIX, f"{stem}_t{t}.jpg") for t in (1, 3, 5)]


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
    assert qa.moment_gate("missing.mp4") == (False, True, "other")


def test_moment_gate_fail_closed_on_vision_error(monkeypatch, tmp_path):
    p = tmp_path / "f.jpg"
    p.write_bytes(b"\xff\xd8fake")
    monkeypatch.setattr(qa.nsfw, "sample_frames", lambda *a, **k: [str(p)])

    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(qa, "_vision_text", boom)
    gameplay, captions, band = qa.moment_gate("x.mp4")
    assert gameplay is False
    assert captions is True
    assert band == "other"


def test_maximilian_fixture_fails_code_qa():
    assert os.path.isfile(NEG_T5)
    im = cv2.imread(NEG_T5)
    assert im is not None
    reasons = qa.code_reject_reasons(im, hook=HOOK)
    assert reasons, "radio-wheel still must fail the code gate"
    lap, can = qa.blur_score(im)
    assert lap < qa.LAP_MIN or can < qa.CANNY_MIN
    assert qa.radio_wheel_like(im)
    assert not qa.character_visible(im)
    for path in (NEG_T5, NEG_T1):
        r = qa.inspect_image(path, hook=HOOK)
        assert r, path


def test_hook_complete_detects_truncated_last_word():
    assert qa.hook_words_missing(
        "he predicted her hip snapping in 4k",
        ["he predicted her hip snapping in 4k"]) == []
    miss = qa.hook_words_missing(
        "he predicted her hip snapping in 4k",
        ["he predicted her hip snapping"])
    assert miss


def test_positive_fixtures_pass_face_and_laplacian():
    for stem, hook in POS.items():
        paths = _pos_paths(stem)
        hits = 0
        for path in paths:
            assert os.path.isfile(path), path
            im = cv2.imread(path)
            assert im is not None, path
            reasons = qa.code_reject_reasons(im, hook=hook, hook_lines=[hook])
            assert not reasons, (stem, path, reasons)
            lap, can = qa.blur_score(im)
            assert lap >= qa.LAP_MIN, (stem, path, lap)
            assert not qa.radio_wheel_like(im)
            if qa.face_score_top(im) >= qa.FACE_SCORE_MIN:
                hits += 1
        assert hits >= qa.FACE_HITS_NEED, (stem, hits)


def _copy_fixtures(tmp_path, paths):
    tmp_path.mkdir(parents=True, exist_ok=True)
    copied = []
    for i, src in enumerate(paths):
        dest = tmp_path / f"f{i}.jpg"
        shutil.copy(src, dest)
        copied.append(str(dest))
    return copied


def test_positive_fixtures_gate_pass_with_mocked_vision(monkeypatch, tmp_path):
    monkeypatch.setattr(qa, "_vision_text", lambda *a, **k: "PASS")
    for stem in POS:
        paths = _copy_fixtures(tmp_path / stem, _pos_paths(stem))
        monkeypatch.setattr(qa.nsfw, "sample_frames",
                            lambda *a, **k: list(paths))
        passed, letters, verdict = qa.gate(
            "clip.mp4", hook=POS[stem], hook_lines=[POS[stem]])
        assert passed, (stem, letters, verdict)
        assert letters == []


def test_positive_gate_overrides_vision_face_false_negative(monkeypatch, tmp_path):
    monkeypatch.setattr(qa, "_vision_text",
                        lambda *a, **k: "FAIL (a) -- no clear face")
    stem = "caseoh__511986265"
    paths = _copy_fixtures(tmp_path / "case", _pos_paths(stem))
    monkeypatch.setattr(qa.nsfw, "sample_frames", lambda *a, **k: list(paths))
    passed, letters, verdict = qa.gate("clip.mp4")
    assert passed, (letters, verdict)
    assert "a" not in letters


def test_positive_first_person_not_code_rejected_as_no_character():
    stem = "maximilian_dood_1129340110"
    blob = []
    for p in _pos_paths(stem):
        blob.extend(qa.code_reject_reasons(cv2.imread(p)))
    assert blob == []
    assert "character" not in " ".join(blob).lower()


def test_positive_gate_strips_character_letter_h(monkeypatch, tmp_path):
    monkeypatch.setattr(
        qa, "_vision_text",
        lambda *a, **k: "FAIL (h) no on-foot character")
    stem = "maximilian_dood_1129340110"
    paths = _copy_fixtures(tmp_path / "maxh", _pos_paths(stem))
    monkeypatch.setattr(qa.nsfw, "sample_frames", lambda *a, **k: list(paths))
    passed, letters, verdict = qa.gate("clip.mp4")
    assert passed, (letters, verdict)
    assert "h" not in letters


def test_gameplay_reject_trailer_is_false_negative():
    assert not qa.gameplay_reject_is_real(
        "FAIL (d, h) GTA VI reveal trailer cinematic not live gameplay")
    assert qa.gameplay_reject_is_real(
        "FAIL (d) The Texas Chain Saw Massacre, different game, not GTA")
    ramble = (
        "Wait, looking at the graphics... Last of Us? GTA V mod? "
        "The Texas Chain Saw Massacre? FAIL (d), (h) " * 4)
    assert not qa.gameplay_reject_is_real(ramble)
    assert qa.gameplay_reject_is_real("FAIL (d, h)")


def test_positive_gate_strips_trailer_false_d(monkeypatch, tmp_path):
    monkeypatch.setattr(
        qa, "_vision_text",
        lambda *a, **k: "FAIL (d) GTA VI reveal trailer, not live gameplay")
    stem = "maximilian_dood_1129340110"
    paths = _copy_fixtures(tmp_path / "maxd", _pos_paths(stem))
    monkeypatch.setattr(qa.nsfw, "sample_frames", lambda *a, **k: list(paths))
    passed, letters, verdict = qa.gate("clip.mp4")
    assert passed, (letters, verdict)


def test_gate_keeps_d_for_other_game(monkeypatch, tmp_path):
    monkeypatch.setattr(
        qa, "_vision_text",
        lambda *a, **k: "FAIL (d) Texas Chain Saw Massacre, different game")
    stem = "maximilian_dood_1129340110"
    paths = _copy_fixtures(tmp_path / "other", _pos_paths(stem))
    monkeypatch.setattr(qa.nsfw, "sample_frames", lambda *a, **k: list(paths))
    passed, letters, verdict = qa.gate("clip.mp4")
    assert not passed
    assert "d" in letters


def test_negative_gate_fails_even_if_vision_says_pass(monkeypatch, tmp_path):
    monkeypatch.setattr(qa, "_vision_text", lambda *a, **k: "PASS")
    paths = _copy_fixtures(tmp_path / "neg", [NEG_T1, NEG_T5, NEG_T5])
    monkeypatch.setattr(qa.nsfw, "sample_frames", lambda *a, **k: list(paths))
    passed, letters, verdict = qa.gate("clip.mp4", hook=HOOK)
    assert not passed
    assert letters
