"""Style v2/v3: game-subtitle crop math, hook box placement, hook
post-processing (v3: ALL CAPS, 7 words, name prefix, uniqueness), music mix
graph, LICENSES.md coverage of assets/music."""
import os

import pytest

from clip_engine.edit import captions
from clip_engine import config
from clip_engine.edit import render as edit
from clip_engine.sources import twitch_clips as ingest
from clip_engine.pick import comedy as llm
from clip_engine.edit import music


def test_gameplay_crop_math():
    gh = edit.gameplay_crop(1080)
    assert gh == 938 and gh % 2 == 0            # 13% cut, even height
    assert abs(gh / 1080 - (1 - config.GAME_SUB_CROP_FRAC)) < 0.01
    # v3: the region BELOW the facecam gets the same 13% sub cut
    gh_below = edit.gameplay_crop(1080, 540)
    assert abs(gh_below / (1080 - 540) - (1 - config.GAME_SUB_CROP_FRAC)) < 0.01
    # panels still fill exactly: face + game == H
    face_h = int(config.H * config.SPLIT_FACE_FRAC)
    assert face_h + (config.H - face_h) == config.H
    assert config.GAME_TOP_CROP_FRAC == 0.10
    assert config.MAX_GAME_ZOOM == 1.35


def test_split_vf_crops_gameplay_minus_facecam_zoom_capped():
    from clip_engine.edit import layout as facecam
    face_h = int(config.H * config.SPLIT_FACE_FRAC)
    game_h = config.H - face_h
    # small corner facecam: gameplay is a center-biased HUD-safe crop
    fx, fy, fw, fh = 80, 40, 240, 180
    win = facecam.gameplay_window(1920, 1080, (fx, fy, fw, fh), config.W, game_h)
    assert win is not None
    gx, gy, gw, gh = win
    zoom = max(config.W / gw, game_h / gh)
    assert zoom <= config.MAX_GAME_ZOOM + 1e-6
    # top ~10% and bottom 13% of the source are outside the crop
    assert gy >= int(1080 * config.GAME_TOP_CROP_FRAC) - 2
    assert gy + gh <= 1080 - int(1080 * config.GAME_SUB_CROP_FRAC) + 2
    vf = edit.split_vf(1920, 1080, fw, fh, fx, fy, game=win)
    assert f"crop={gw}:{gh}:{gx}:{gy}" in vf
    assert "force_original_aspect_ratio=increase" not in vf
    assert f"scale={config.W}:{face_h}" in vf
    assert f"scale={config.W}:{game_h}" in vf
    assert "vstack=inputs=2" in vf


def test_split_vf_no_gameplay_when_facecam_fills_frame():
    import pytest
    with pytest.raises(edit.NoGameplay):
        edit.split_vf(1920, 1080, 1920, 1080, 0, 0)


def test_hook_box_clears_subtitle_y_range():
    # Hook stays at the top edge; karaoke remains centred on the seam
    assert captions.HOOK_TOP_SPLIT == 0
    assert config.HOOK_TOP_FULL == 0
    assert captions.SUBTITLE_Y_RANGE[0] < captions.SEAM_Y \
        < captions.SUBTITLE_Y_RANGE[1]
    # full layout: hook box (max 2 lines) ends above the caption line at FULL_Y
    max_box_h = 2 * (config.HOOK_FONT_SIZE + config.HOOK_LINE_GAP) \
        + 2 * config.HOOK_PAD_Y
    assert config.HOOK_TOP_FULL + max_box_h < captions.FULL_Y - captions.SUBTITLE_HALF


def test_hook_png_geometry_no_overlap(tmp_path):
    for full in (False, True):
        g = captions.hook_png("bro really just did that", str(tmp_path / "h.png"),
                              full=full)
        top, bottom = g["y"], g["y"] + g["h"]
        if full:
            assert bottom < captions.FULL_Y - captions.SUBTITLE_HALF
        else:
            assert top == 0
        assert 0 <= g["x"] and g["x"] + g["w"] <= captions.W


def test_hook_png_renders_emoji(tmp_path):
    # Noto Color Emoji is installed and the hook is allowed one emoji
    w_plain = captions.hook_png("bro really refused", str(tmp_path / "e2.png"))["w"]
    g = captions.hook_png("bro really refused 💀", str(tmp_path / "e.png"))
    assert g["w"] >= w_plain


def test_hook_postprocessing():
    p = llm.postprocess_hook
    assert p("bro really just did that") == "bro really just did that"
    assert p("Ron just said this", name="Ron") == "Ron just said this"
    assert p("just did that", name="RON") == "just did that"
    assert "#" not in p("insane clip #fyp #gta6")
    s = p("bro really did it 💀😭😭")
    assert sum(ord(c) >= 0x1F000 or 0x2600 <= ord(c) <= 0x27BF for c in s) <= 1
    assert len(p("one two three four five six seven eight nine ten").split()) == 8
    assert p("he didn't know the and").split()[-1] != "and"  # dangling word cut


def test_generic_hooks_are_rejected():
    assert llm.postprocess_hook("Ron did something") == ""
    assert llm.postprocess_hook("Kai is the new X") == ""
    assert llm.postprocess_hook("chat when lacy sees the cops:")


def test_hook_uniqueness():
    hooks = ["JASON JUST SAID THIS", "KAI WASN'T READY FOR THIS"]
    assert llm.is_unique("JASON CAN'T BELIEVE THIS", hooks)      # 1 shared word
    assert not llm.is_unique("JASON JUST SAID THIS!", hooks)     # exact dup
    # word-overlap Jaccard >= 0.6 rejected
    assert not llm.is_unique("JASON JUST SAID THIS ONE", hooks)
    assert llm.jaccard("a b c", "a b d") == pytest.approx(0.5)
    assert llm.pick_unique(["KAI WASN'T READY FOR THIS",
                            "KAI ACTUALLY DID THAT"], hooks) == \
        "KAI ACTUALLY DID THAT"
    assert llm.pick_unique(["KAI WASN'T READY FOR THIS"], hooks) is None


def test_short_names():
    assert {k: llm.short_name(k) for k in ("stableronaldo", "jerma985", "kaicenat",
            "jasontheween", "lacy", "xqc", "caseoh_", "theburntpeanut",
            "hutchmf", "brucedropemoff")} == {
        "stableronaldo": "ron", "jerma985": "jerma", "kaicenat": "kai",
        "jasontheween": "jason", "lacy": "lacy", "xqc": "xqc",
        "caseoh_": "caseoh", "theburntpeanut": "peanut",
        "hutchmf": "hutch", "brucedropemoff": "bruce"}
    assert llm.short_name("someone_new99") == "someonenew"

def test_hook_for_payload(monkeypatch):
    candidates = ["nah ron is NOT okay 😭", "chat when ron sees cops:",
                 "POV: ron let kai drive", "RON JUST SAID THIS?",
                 "the car is now a submarine", "ron absolutely folded"]
    raw = __import__("json").dumps({"candidates": candidates, "pick": candidates[0]})
    calls = []
    monkeypatch.setattr(llm, "chat", lambda *a, **k: calls.append(k) or raw)
    out = llm.hook_for("he drives straight into a wall", streamer="stableronaldo", hooks=[])
    assert out["hook"] == candidates[0]
    assert out["candidates"] == candidates and len(out["candidates"]) == 6
    assert calls == [{"max_tokens": 600}]
    assert "twitch.tv/stableronaldo" in out["post_caption"]

    out2 = llm.hook_for("he drives straight into a wall", streamer="stableronaldo",
                        hooks=[candidates[0]])
    assert out2["hook"] == candidates[1]
    malformed = __import__("json").dumps({"candidates": candidates[:5], "pick": candidates[0]})
    monkeypatch.setattr(llm, "chat", lambda *a, **k: malformed)
    assert llm.hook_for("x", hooks=[]) ["candidates"] == []


def test_music_mix_command():
    g = music.audio_graph(30.0, 2)
    assert "[mus][key]sidechaincompress" in g               # speech ducks music
    assert f"volume={config.MUSIC_DUCK_DB}dB" in g
    assert config.MUSIC_DUCK_DB == -22                       # owner: ~-22 dB
    assert f"atrim=start={config.MUSIC_SKIP_S:.3f}" in g    # skip the intro
    assert "afade=t=in:st=0:d=0.3" in g
    assert "afade=t=out:st=29.200:d=0.8" in g
    assert f"loudnorm=I={config.LOUDNORM_I}" in g           # ~-14 LUFS mix


def test_comedy_prompt_anchored(monkeypatch):
    """v3: the vague prompt never scored > 6; the anchored one must ask for
    the full range and accept decimal scores."""
    seen = {}

    def fake_chat(prompt, **k):
        seen["prompt"] = prompt
        return '{"comedy": 7.5, "slurs": false, "sexual": false, "has_speech": true}'

    monkeypatch.setattr(llm, "chat", fake_chat)
    s = ingest.comedy_score("he flipped the car onto a cop car and chat died")
    assert s["comedy"] == 7.5
    assert "7-8" in seen["prompt"] and "9-10" in seen["prompt"]


def test_licenses_list_every_track():
    doc = open(os.path.join(config.MUSIC_DIR, "LICENSES.md")).read()
    tracks = music.list_tracks()
    assert len(tracks) >= 6
    for f in tracks:
        assert f in doc, f"{f} missing from LICENSES.md"
    assert "ncs.io" in doc          # source URL per track
