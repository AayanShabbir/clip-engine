"""Style v3 gates: owner knobs, QA verdict parsing, face-required gate, and
the process_one gate matrix (menu screen / caption overlay / no face / no
unique hook / QA FAIL -> no posts row, clip dropped)."""
import json

import pytest

from clip_engine import config
from clip_engine.edit import render as edit
from clip_engine.edit import layout as facecam
from clip_engine.safety import qa
from clip_engine.ops import run
from clip_engine import store as state

NOW_TS = 1700000000
WORDS = [{"start": 0.0, "end": 1.0, "word": "yo", "prob": 0.9},
         {"start": 1.0, "end": 2.0, "word": "that", "prob": 0.9},
         {"start": 2.0, "end": 3.0, "word": "was", "prob": 0.9},
         {"start": 3.0, "end": 4.0, "word": "crazy", "prob": 0.9}]
META = {"language": "en", "language_probability": 0.95}
CLIP = {"id": "v3", "streamer": "jasontheween", "title": "t", "url": "http://x",
        "views": 100, "duration": 30.0, "listed_at": NOW_TS,
        "category": "Grand Theft Auto VI"}


def test_owner_knobs():
    # v3 owner decisions (comedy floor: the >=7 bar was replaced by the
    # relative pick with a >=5 floor, Nov 19)
    assert config.MIN_COMEDY == 5.0
    assert config.SLOTS_PER_ACCOUNT == 2
    assert config.DAILY_CAP_PER_ACCOUNT == 10
    assert config.POST_SPACING_MIN == 90
    assert config.DAILY_TARGET == 30
    assert config.SPLIT_FACE_FRAC == 0.42
    from clip_engine.edit import captions
    from clip_engine.edit import music
    assert captions.SEAM_Y == int(1920 * 0.42)   # seam follows the 42% panel
    assert len(music.list_tracks()) >= 8         # phonk bed exists


def test_qa_verdict_parsing():
    passed, letters, raw = qa.parse_verdict("PASS")
    assert passed and letters == []
    passed, letters, _ = qa.parse_verdict("FAIL (a), (c) — face and gameplay")
    assert not passed and letters == ["a", "c"]
    passed, letters, _ = qa.parse_verdict("FAIL - b d")
    assert not passed and letters == ["b", "d"]
    passed, letters, _ = qa.parse_verdict("FAIL (f)")
    assert not passed and letters == ["f"]
    passed, _, _ = qa.parse_verdict("")
    assert not passed                            # empty/unparseable = FAIL


def test_qa_gate_no_frames_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(qa.nsfw, "sample_frames", lambda *a, **k: [])
    passed, letters, verdict = qa.gate(str(tmp_path / "nope.mp4"))
    assert not passed and letters == list("abcdefghij")


def test_face_required_gate(monkeypatch):
    calls = []

    def _facecam_box(streamer, video, cache=None, force=False):
        calls.append(force)
        return None if force else {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}

    monkeypatch.setattr(facecam, "facecam_box", _facecam_box)
    # box never validates -> no face -> clip not postable (None, no full-frame)
    monkeypatch.setattr(facecam, "validate_box", lambda *a, **k: False)
    assert facecam.require_face("chan", "src.mp4") is None
    assert True in calls                          # one force re-detect tried
    # cached box validates -> returned without a re-detect
    monkeypatch.setattr(facecam, "validate_box", lambda *a, **k: True)
    calls.clear()
    assert facecam.require_face("chan", "src.mp4") == \
        {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}
    assert calls == [False]                       # no force re-detect needed


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    """process_one with everything green except the gate under test."""
    con = state.connect(str(tmp_path / "state.db"))
    con.execute("INSERT INTO clips (id, streamer, listed_at, status)"
                " VALUES ('v3', 'jasontheween', ?, 'candidate')", (NOW_TS,))
    con.commit()
    src = tmp_path / "src.mp4"
    src.write_bytes(b"x")
    monkeypatch.setattr(config, "CLIPS_DIR", str(tmp_path))
    monkeypatch.setattr(config, "FRAMES_DIR", str(tmp_path))
    monkeypatch.setattr(config, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(run.nsfw, "gate", lambda media: ("ok", 0.1, "d"))
    monkeypatch.setattr(run.tr, "transcribe",
                        lambda media: (WORDS, [], "cpu", META))
    monkeypatch.setattr(run.tr, "has_speech", lambda words, segs: True)
    monkeypatch.setattr(run.tr, "is_english", lambda meta: True)
    monkeypatch.setattr(run.ingest, "comedy_score",
                        lambda text, views=None: {"comedy": 8.0,
                                                  "slurs": False,
                                                  "sexual": False})
    monkeypatch.setattr(run, "masks_has_slur", lambda text: False)
    monkeypatch.setattr(run.tr, "trim_window", lambda words, dur: (0.0, 10.0))
    monkeypatch.setattr(run.qa, "moment_gate", lambda s: (True, False))
    monkeypatch.setattr(run.qa, "gate", lambda out: (True, [], "PASS"))
    monkeypatch.setattr(run.facecam, "require_face",
                        lambda s, m: {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2})
    monkeypatch.setattr(run.llm, "hook_for",
                        lambda text, streamer=None: {
                            "hook": "JASON JUST SAID THIS",
                            "post_caption": "c",
                            "candidates": ["JASON JUST SAID THIS"]})
    monkeypatch.setattr(run.edit, "render",
                        lambda *a, **k: open(a[1], "wb").write(b"v"))
    monkeypatch.setattr(run, "probe", lambda out: ("10.0", "1000"))
    monkeypatch.setattr(run, "caption_frame", lambda out, t=1.5: None)
    monkeypatch.setattr(run.post_discord, "post_for_review",
                        lambda mp4, content: (200, "msg1"))
    monkeypatch.setattr(run.assign, "pick", lambda con, accounts, now=None:
                        (0, {"id": "chA", "name": "a1", "cap_per_day": 10}))
    return con, str(src)


def _clip_row(con):
    return dict(con.execute("SELECT * FROM clips WHERE id='v3'").fetchone())


def _posts(con):
    return con.execute("SELECT COUNT(*) FROM posts").fetchone()[0]


def test_green_clip_posts(pipeline, tmp_path):
    con, src = pipeline
    assert run.process_one(con, dict(CLIP), [], src=src)
    c = _clip_row(con)
    assert c["status"] == "rendered"
    assert _posts(con) == 1
    side = json.load(open(tmp_path / "jasontheween_v3.mp4.json"))
    assert side["style"] == "v3" and side["layout"] == "split"
    assert side["music"] or side["music"] == ""     # music field logged
    assert side["qa"] == "PASS"
    assert side["candidates"] == ["JASON JUST SAID THIS"]


def test_menu_screen_dropped(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.qa, "moment_gate", lambda s: (False, False))
    assert not run.process_one(con, dict(CLIP), [], src=src)
    assert _clip_row(con)["reason"] == "not live gameplay (menu/loading)"
    assert _posts(con) == 0


def test_caption_overlay_dropped(pipeline, monkeypatch):
    # unknown / non-band overlay cannot be cropped -> still drop
    con, src = pipeline
    monkeypatch.setattr(run.qa, "moment_gate", lambda s: (True, True))
    assert not run.process_one(con, dict(CLIP), [], src=src)
    assert _clip_row(con)["reason"] == "streamer caption overlay"
    assert _posts(con) == 0


def test_caption_overlay_other_band_dropped(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.qa, "moment_gate", lambda s: (True, True, "other"))
    assert not run.process_one(con, dict(CLIP), [], src=src)
    assert _clip_row(con)["reason"] == "streamer caption overlay"
    assert _posts(con) == 0


def test_caption_overlay_cropped_not_dropped(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.qa, "moment_gate", lambda s: (True, True, "bottom"))
    monkeypatch.setattr(run, "probe_wh", lambda s: (1920, 1080))
    assert run.process_one(con, dict(CLIP), [], src=src)
    assert _clip_row(con)["status"] == "rendered"
    assert _posts(con) == 1


def test_overlay_band_still_fills_1080p():
    from clip_engine.edit import layout as facecam
    assert facecam.fills_panel(1920, 1080, overlay_band="bottom")
    assert facecam.fills_panel(1920, 1080, overlay_band="top")
    assert facecam.crop_fracs("bottom")[1] >= config.OVERLAY_BAND_FRAC - 1e-9
    zoom_bot = facecam.gameplay_window(
        1920, 1080, (0, 0, 2, 2), config.W,
        config.H - int(config.H * config.SPLIT_FACE_FRAC),
        overlay_band="bottom")
    assert zoom_bot is not None
    x, y, w, h = zoom_bot
    game_h = config.H - int(config.H * config.SPLIT_FACE_FRAC)
    assert max(config.W / w, game_h / h) <= config.MAX_GAME_ZOOM + 1e-6


def test_overlay_band_too_thick_fails_zoom(monkeypatch):
    from clip_engine.edit import layout as facecam
    monkeypatch.setattr(config, "OVERLAY_BAND_FRAC", 0.40)
    assert facecam.fills_panel(1920, 1080, overlay_band="bottom") is False


def test_no_face_dropped(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.facecam, "require_face", lambda s, m: None)
    assert not run.process_one(con, dict(CLIP), [], src=src)
    assert _clip_row(con)["reason"] == "no confident face"
    assert _posts(con) == 0


def test_no_unique_hook_dropped(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.llm, "hook_for",
                        lambda text, streamer=None: {"hook": None,
                                                     "post_caption": "",
                                                     "candidates": ["X"]})
    assert not run.process_one(con, dict(CLIP), [], src=src)
    assert _clip_row(con)["reason"] == "no unique hook"
    assert _posts(con) == 0


def test_qa_fail_dropped(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.qa, "gate", lambda out: (False, ["a", "c"], "FAIL"))
    monkeypatch.setattr(run.facecam, "facecam_box",
                        lambda s, v, cache=None, force=False: None)
    assert not run.process_one(con, dict(CLIP), [], src=src)
    assert _clip_row(con)["reason"].startswith("qa FAIL ac")
    assert _posts(con) == 0


def test_comedy_below_floor_dropped(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.ingest, "comedy_score",
                        lambda text, views=None: {"comedy": 4.9,
                                                  "slurs": False,
                                                  "sexual": False})
    assert not run.process_one(con, dict(CLIP), [], src=src)
    assert _clip_row(con)["reason"].startswith("comedy")
    assert _posts(con) == 0


def test_rel_rank_prefers_comedy_then_spike_then_views():
    base = {"spike": None, "views": 100, "comedy": 5.0}
    assert run.rel_rank({**base, "comedy": 7.5}) > run.rel_rank(dict(base))
    # same comedy: a chat spike outranks a plain viewer clip
    assert run.rel_rank({**base, "spike": json.dumps({"tokens": 30})}) \
        > run.rel_rank(dict(base))
    # same comedy, no spike: more views win
    assert run.rel_rank({**base, "views": 9000}) > run.rel_rank(dict(base))


def test_slots_needed(tmp_path):
    from datetime import datetime, timedelta, timezone
    con = state.connect(str(tmp_path / "db.sqlite"))
    accs = [{"id": "a", "cap_per_day": 10}, {"id": "b", "cap_per_day": 10}]
    assert run.slots_needed(con, accs) == 4          # 2 slots per empty account
    now = datetime.now(timezone.utc).isoformat()
    for ch in ("a", "b"):
        con.execute("INSERT INTO posts (clip_id, channel_id, status, created_at)"
                    " VALUES (?, ?, 'ready', ?)", (f"c{ch}", ch, now))
    con.commit()
    assert run.slots_needed(con, accs) == 2          # one ready row each
    con.execute("INSERT INTO posts (clip_id, channel_id, status, created_at)"
                " VALUES ('old', 'a', 'ready', ?)",
                ((datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),))
    con.commit()
    assert run.slots_needed(con, accs) == 2          # >24h rows don't count


def test_qa_fail_retries_with_recomputed_face_box(pipeline, monkeypatch):
    con, src = pipeline
    calls = {"qa": 0, "render": 0}

    def _render(*a, **k):
        calls["render"] += 1
        open(a[1], "wb").write(b"v")

    def _qa(out):
        calls["qa"] += 1
        if calls["qa"] == 1:
            return False, ["a"], "FAIL (a) — no clear face in the top panel"
        return True, [], "PASS"

    monkeypatch.setattr(run.edit, "render", _render)
    monkeypatch.setattr(run.qa, "gate", _qa)
    monkeypatch.setattr(run.facecam, "facecam_box",
                        lambda s, v, cache=None, force=False:
                        {"x": 0.3, "y": 0.3, "w": 0.2, "h": 0.2})
    monkeypatch.setattr(run.facecam, "validate_box", lambda *a, **k: True)
    assert run.process_one(con, dict(CLIP), [], src=src)
    assert calls["render"] == 2 and calls["qa"] == 2   # one obvious-fix retry
    assert _posts(con) == 1                            # retry passed -> queued


def test_qa_fail_non_panel_letters_dropped(pipeline, monkeypatch):
    # b/c/e/f have no obvious fix: no blind re-render
    con, src = pipeline
    calls = {"qa": 0, "render": 0}

    def _render(*a, **k):
        calls["render"] += 1
        open(a[1], "wb").write(b"v")

    def _qa(out):
        calls["qa"] += 1
        return False, ["b"], "FAIL (b) — two hook boxes"

    monkeypatch.setattr(run.edit, "render", _render)
    monkeypatch.setattr(run.qa, "gate", _qa)
    monkeypatch.setattr(run.facecam, "facecam_box",
                        lambda s, v, cache=None, force=False: None)
    assert not run.process_one(con, dict(CLIP), [], src=src)
    assert calls["render"] == 1 and calls["qa"] == 1
    assert _clip_row(con)["reason"].startswith("qa FAIL")
    assert _posts(con) == 0


def test_gameplay_window_center_square_zoom_capped():
    """Marked center square stays fully visible; zoom <= 1.35."""
    from clip_engine.edit import layout as facecam
    face_h = int(config.H * config.SPLIT_FACE_FRAC)
    game_h = config.H - face_h
    box = {"x": 0.05, "y": 0.05, "w": 0.12, "h": 0.18}  # corner overlay
    fx, fy, fw, fh = facecam.expand_to_crop(box, 1920, 1080, config.W / face_h)
    win = facecam.gameplay_window(1920, 1080, (fx, fy, fw, fh), config.W, game_h)
    assert win is not None
    x, y, w, h = win
    zoom = max(config.W / w, game_h / h)
    assert zoom <= config.MAX_GAME_ZOOM + 1e-6
    # 200px square centred on 1920x1080
    assert x <= 860 and x + w >= 1060
    assert y <= 440 and y + h >= 640


def test_gameplay_window_none_when_one_camera():
    from clip_engine.edit import layout as facecam
    face_h = int(config.H * config.SPLIT_FACE_FRAC)
    game_h = config.H - face_h
    win = facecam.gameplay_window(1920, 1080, (0, 0, 1920, 1080),
                                  config.W, game_h)
    assert win is None


def test_bottom_panel_center_square_visible(tmp_path):
    """Rendered bottom panel shows the marked center square, zoom <= 1.35."""
    import subprocess
    from PIL import Image
    from clip_engine.edit import layout as facecam
    src = str(tmp_path / "src.mp4")
    # green gameplay, red facecam corner, white 160x160 square at centre
    r = subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", "color=c=green:s=1920x1080:d=2:r=30,"
               "drawbox=x=0:y=0:w=320:h=180:color=red:t=fill,"
               "drawbox=x=880:y=460:w=160:h=160:color=white:t=fill",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", src],
        capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]
    box = {"x": 0.02, "y": 0.02, "w": 0.12, "h": 0.14}
    out = str(tmp_path / "out.mp4")
    words = [{"start": 0.0, "end": 1.0, "word": "yo", "prob": 0.9}]
    edit.render(src, out, 0.0, 1.5, words, "split", box, "chan")
    frame = str(tmp_path / "f.png")
    r = subprocess.run(["ffmpeg", "-y", "-ss", "0.5", "-i", out,
                        "-frames:v", "1", frame], capture_output=True)
    assert r.returncode == 0, r.stderr[-300:]
    img = Image.open(frame).convert("RGB")
    face_h = int(config.H * config.SPLIT_FACE_FRAC)
    game_h = config.H - face_h
    fx, fy, fw, fh = facecam.expand_to_crop(box, 1920, 1080, config.W / face_h)
    gx, gy, gw, gh = facecam.gameplay_window(
        1920, 1080, (fx, fy, fw, fh), config.W, game_h)
    zoom = max(config.W / gw, game_h / gh)
    assert zoom <= config.MAX_GAME_ZOOM + 1e-6
    # map the source square into the bottom panel
    sx0, sy0, sx1, sy1 = 880, 460, 1040, 620
    def map_pt(sx, sy):
        ox = int((sx - gx) * config.W / gw)
        oy = face_h + int((sy - gy) * game_h / gh)
        return ox, oy
    p0, p1 = map_pt(sx0, sy0), map_pt(sx1, sy1)
    # inset a few pixels so compression ringing does not fail the check
    x0, y0 = p0[0] + 8, p0[1] + 8
    x1, y1 = p1[0] - 8, p1[1] - 8
    assert 0 <= x0 < x1 < 1080
    assert face_h <= y0 < y1 < 1920
    whites = 0
    total = 0
    for y in range(y0, y1, 4):
        for x in range(x0, x1, 4):
            r_, g_, b_ = img.getpixel((x, y))
            total += 1
            if min(r_, g_, b_) > 180:
                whites += 1
    assert whites / max(total, 1) > 0.7, (whites, total, p0, p1)


def test_no_gameplay_dropped(pipeline, monkeypatch):
    con, src = pipeline
    monkeypatch.setattr(run.edit, "render",
                        lambda *a, **k: (_ for _ in ()).throw(
                            run.edit.NoGameplay("no gameplay")))
    assert not run.process_one(con, dict(CLIP), [], src=src)
    assert _clip_row(con)["reason"] == "no gameplay"
    assert _posts(con) == 0
