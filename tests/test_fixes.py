"""Regressions for the Root frame-review fixes: None-timestamp words, language
filter, per-clip facecam re-validation, atomic render rename."""
import os

from clip_engine.edit import render as edit
from clip_engine.edit import layout as facecam
from clip_engine import store as state
from clip_engine.pick import transcribe


def _fake_model_returning(word_dicts):
    class W:
        def __init__(self, d):
            self.__dict__.update(d)

    class Seg:
        start, end = 0.0, 10.0

        def __init__(self, ws):
            self.words = ws

    class Info:
        language = "en"
        language_probability = 0.95

    class Model:
        def transcribe(self, media, **kw):
            return iter([Seg([W(w) for w in word_dicts])]), Info()

    return Model()


def test_connect_uses_wal_and_busy_timeout(tmp_path):
    con = state.connect(str(tmp_path / "state.db"))
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert con.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    # concurrent readers + writer no longer raise 'database is locked'
    con.execute("INSERT INTO clips (id, status) VALUES ('t1', 'seen')")
    con.commit()
    con2 = state.connect(str(tmp_path / "state.db"))
    assert con2.execute("SELECT count(*) FROM clips").fetchone()[0] == 1


def test_segments_drops_none_timestamp_words():
    """whisper word with start/end None must be dropped (NoneType + int bug)."""
    model = _fake_model_returning([
        {"start": 0.0, "end": 0.5, "word": "yo", "probability": 0.9},
        {"start": None, "end": 1.0, "word": "broken", "probability": 0.9},
        {"start": 1.0, "end": None, "word": "word", "probability": 0.9},
    ])
    words, segs, info = transcribe._segments(model, "x.mp4")
    assert [w["word"] for w in words] == ["yo"]
    assert words[0]["prob"] == 0.9


def test_is_english():
    assert transcribe.is_english({"language": "en", "language_probability": 0.9})
    assert not transcribe.is_english({"language": "pt", "language_probability": 0.99})
    assert not transcribe.is_english({"language": "en", "language_probability": 0.5})
    assert not transcribe.is_english({"language": None, "language_probability": 0.0})


def _frames_with(boxes, n=5):
    class F:
        def __init__(self, b):
            self._boxes = b
            self.shape = (270, 480, 3)   # grab_frames downscales to height 480

    return [F(b) for b in boxes]


def test_validate_box_requires_3_of_5(monkeypatch):
    box = {"x": 0.1, "y": 0.1, "w": 0.1, "h": 0.2}
    hit = [(int(0.12 * 480), int(0.15 * 270), 30, 30)]
    monkeypatch.setattr(facecam, "detect_faces", lambda fr: fr._boxes)
    monkeypatch.setattr(facecam, "grab_frames",
                        lambda video, times=None: _frames_with([hit] * 3 + [[], []]))
    assert facecam.validate_box(box, "v.mp4")

    monkeypatch.setattr(facecam, "grab_frames",
                        lambda video, times=None: _frames_with([hit] * 2 + [[], [], []]))
    assert not facecam.validate_box(box, "v.mp4")

    # face elsewhere (e.g. empty-sky false split) -> no hit at all
    other = [(int(0.9 * 480), int(0.8 * 270), 30, 30)]
    monkeypatch.setattr(facecam, "grab_frames",
                        lambda video, times=None: _frames_with([other] * 5))
    assert not facecam.validate_box(box, "v.mp4")


def test_render_writes_tmp_then_renames(tmp_path, monkeypatch):
    """Corrupt-output fix: ffmpeg writes out.tmp.mp4, atomic rename after rc=0."""
    src = tmp_path / "src.mp4"
    src.write_bytes(b"")
    out = str(tmp_path / "out.mp4")
    words = [{"start": 0.0, "end": 1.0, "word": "yo", "prob": 0.9}]

    class R:
        returncode = 0
        stdout = "1920,1080"
        stderr = ""

    def run_ff(cmd_, capture_output=True, text=True):
        if "ffmpeg" in cmd_[0]:
            assert cmd_[-1].endswith(".tmp.mp4")
            (tmp_path / "out.mp4.tmp.mp4").write_bytes(b"fake")
            return R()
        return R()

    monkeypatch.setattr(edit.subprocess, "run", run_ff)
    monkeypatch.setattr(edit.captions, "group_words", lambda words: [])
    monkeypatch.setattr(edit.captions, "karaoke_events", lambda groups, **k: [])

    def fake_ass(events, path, **k):
        open(path, "w").close()

    monkeypatch.setattr(edit.captions, "build_ass", fake_ass)
    edit.render(str(src), out, 0.0, 3.0, words, "full", None, "lacy")
    assert os.path.exists(out) and not os.path.exists(out + ".tmp.mp4")


def test_render_removes_tmp_on_failure(tmp_path, monkeypatch):
    src = tmp_path / "src.mp4"
    src.write_bytes(b"")
    out = tmp_path / "out.mp4"
    words = [{"start": 0.0, "end": 1.0, "word": "yo", "prob": 0.9}]

    class R:
        returncode = 1
        stdout = "1920,1080"
        stderr = "boom"

    def run_ff(cmd_, capture_output=True, text=True):
        if "ffmpeg" in cmd_[0]:
            (tmp_path / "out.mp4.tmp.mp4").write_bytes(b"partial")
            return R()
        return R()

    monkeypatch.setattr(edit.subprocess, "run", run_ff)
    monkeypatch.setattr(edit.captions, "group_words", lambda words: [])
    monkeypatch.setattr(edit.captions, "karaoke_events", lambda groups, **k: [])

    def fake_ass(events, path, **k):
        open(path, "w").close()

    monkeypatch.setattr(edit.captions, "build_ass", fake_ass)
    try:
        edit.render(str(src), str(out), 0.0, 3.0, words, "full", None, "lacy")
        raised = False
    except RuntimeError:
        raised = True
    assert raised and not out.exists() and not (tmp_path / "out.mp4.tmp.mp4").exists()


def test_write_row_review_status_never_queues():
    """Posts rows with status='review' carry no veto deadline: veto_poll only
    touches pending_veto, so over-cap clips stay approval-only."""
    from clip_engine.publish import scheduler as assign
    from clip_engine import store as state
    con = state.connect(":memory:")
    row = {"clip_id": "1", "path": "p.mp4", "streamer": "s", "views": 5,
           "comedy": 6.0, "hook": "h", "text": "t", "layout": "full",
           "start": 0.0, "end": 10.0}
    rid = assign.write_row(con, row, None, None, status="review")
    r = con.execute("SELECT status, veto_until, channel_id FROM posts WHERE id=?",
                    (rid,)).fetchone()
    assert r[0] == "review" and r[1] is None and r[2] is None
    # and pick() still refuses when the account hit its cap (3/day)
    import json, tempfile, os
    from clip_engine import config as cfg
    acc = {"channels": [{"id": "ch1", "name": "a", "cap_per_day": 3}]}
    p = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    json.dump(acc, p); p.close()
    for i in range(3):
        assign.write_row(con, {**row, "clip_id": str(100 + i)}, "ch1", 0)
    idx, ch = assign.pick(con, assign.load_accounts(p.name))
    assert idx is None and ch is None
    os.unlink(p.name)
