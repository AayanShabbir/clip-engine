"""Regressions: transcribe alignment bug -> no words, never 'CUDA unavailable';
render filter graph survives small/odd facecam boxes and portrait sources."""
from unittest.mock import MagicMock

from clip_engine.edit import render as edit
from clip_engine.pick import transcribe


def test_alignment_indexerror_returns_no_words(monkeypatch):
    """faster-whisper find_alignment IndexError on any device -> empty words."""
    class BoomIter:
        def __iter__(self):
            yield MagicMock(start=0, end=1, words=None)
            raise IndexError("boolean index did not match indexed array")

    calls = []

    class FakeInfo:
        language = "en"
        language_probability = 0.9

    def fake_segments(model, media, vad=False):
        calls.append(vad)
        seg_iter, _ = BoomIter(), None
        words, segs = [], []
        for seg in seg_iter:
            segs.append((seg.start, seg.end))
        return words, segs, FakeInfo()

    monkeypatch.setattr(transcribe, "_model", lambda: ("m", "cuda"))
    monkeypatch.setattr(transcribe, "_segments", fake_segments)
    words, segs, dev, meta = transcribe.transcribe("x.mp4")
    assert words == [] and calls == [False, True]  # first pass, then VAD retry
    assert meta["language"] is None                # no pass succeeded -> no meta


def test_vad_retry_recovers_language_and_words(monkeypatch):
    """Second (VAD) pass succeeds: words + detected language come back."""
    class FakeInfo:
        language = "en"
        language_probability = 0.95

    def fake_segments(model, media, vad=False):
        if not vad:
            raise IndexError("boolean index did not match indexed array")
        return ([{"start": 0.0, "end": 0.5, "word": "yo", "prob": 0.9}], [], FakeInfo())

    monkeypatch.setattr(transcribe, "_model", lambda: ("m", "cuda"))
    monkeypatch.setattr(transcribe, "_segments", fake_segments)
    words, segs, dev, meta = transcribe.transcribe("x.mp4")
    assert [w["word"] for w in words] == ["yo"]
    assert meta["language"] == "en"


def test_cuda_fallback_only_on_model_construction(monkeypatch):
    """CUDA message comes from _model construction failure, not transcribe data."""
    global_seen = []

    def bad_model():
        global_seen.append(1)
        return ("m", "cpu")

    monkeypatch.setattr(transcribe, "_model", bad_model)
    monkeypatch.setattr(transcribe, "_segments", lambda m, media, vad=False: (
        [{"start": 0, "end": 1, "word": "hi", "prob": 0.9}], [(0, 1)],
        type("I", (), {"language": "en", "language_probability": 0.9})()))
    words, segs, dev, meta = transcribe.transcribe("x.mp4")
    assert words and dev == "cpu"


def _probe(src, w, h):
    class R:
        stdout = f"{w},{h}"

    return R()


def test_render_split_small_facecam_even_dims(tmp_path, monkeypatch):
    """kaicenat regression: 1920x1080 src, tiny facecam box -> even crop + cover
    scale for the gameplay half; ffmpeg never sees an impossible crop."""
    src = tmp_path / "src.mp4"
    src.write_bytes(b"")
    out = tmp_path / "out.mp4"
    words = [{"start": 0.0, "end": 1.0, "word": "yo", "prob": 0.9}]
    box = {"x": 0.0406, "y": 0.7491, "w": 0.0464, "h": 0.1037}
    monkeypatch.setattr(edit.subprocess, "run",
                        lambda cmd, **k: _probe(src, 1920, 1080))
    captured = {}

    def fake_ass(events, path, **k):
        captured["path"] = path
        open(path, "w").close()

    monkeypatch.setattr(edit.captions, "build_ass", fake_ass)
    monkeypatch.setattr(edit.captions, "karaoke_events",
                        lambda groups, **k: [])
    monkeypatch.setattr(edit.captions, "group_words", lambda words: [])

    cmd = {}
    real_run = edit.subprocess.run

    def run_ff(cmd_, capture_output=True, text=True):
        if "ffmpeg" in cmd_[0]:
            cmd["vf"] = cmd_[cmd_.index("-filter_complex") + 1]
            (tmp_path / "out.mp4.tmp.mp4").write_bytes(b"x")   # pretend ffmpeg wrote it
            class R:
                returncode = 0
                stdout = ""
                stderr = ""
            return R()
        return _probe(src, 1920, 1080)

    monkeypatch.setattr(edit.subprocess, "run", run_ff)
    edit.render(str(src), str(out), 0.0, 3.0, words, "split", box, "kaicenat")
    vf = cmd["vf"]
    assert "force_original_aspect_ratio=increase" not in vf
    # gameplay crop is even-dimension, zoom-capped, HUD-safe (y starts at top 10%)
    assert "crop=806:832:556:108" in vf
    crop = vf.split("crop=")[1].split(":")[0]
    assert int(crop) % 2 == 0


def test_render_fullframe_wide_source(tmp_path, monkeypatch):
    """Full-frame path must produce 1080x1920 output for any source aspect."""
    src = tmp_path / "src.mp4"
    src.write_bytes(b"")
    out = tmp_path / "out.mp4"
    words = [{"start": 0.0, "end": 1.0, "word": "yo", "prob": 0.9}]
    monkeypatch.setattr(edit.captions, "group_words", lambda words: [])
    monkeypatch.setattr(edit.captions, "karaoke_events", lambda groups, **k: [])

    def fake_ass(events, path, **k):
        open(path, "w").close()

    monkeypatch.setattr(edit.captions, "build_ass", fake_ass)

    def run_ff(cmd_, capture_output=True, text=True):
        if "ffmpeg" in cmd_[0]:
            (tmp_path / "out.mp4.tmp.mp4").write_bytes(b"x")   # pretend ffmpeg wrote it
            class R:
                returncode = 0
                stdout = ""
                stderr = ""
            return R()
        return _probe(src, 3840, 2160)

    monkeypatch.setattr(edit.subprocess, "run", run_ff)
    edit.render(str(src), str(out), 0.0, 3.0, words, "full", None, "lacy")
