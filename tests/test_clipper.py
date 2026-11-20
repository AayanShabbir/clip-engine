import numpy as np

from clip_engine.sources import detect
from clip_engine.legacy import gta_edit as edit
from clip_engine.legacy import rank


def synth_raw(path, sr=16000, dur=30.0, bursts=((5.0, 1.5), (20.0, 1.5))):
    n = int(sr * dur)
    x = (np.random.default_rng(0).standard_normal(n) * 2).astype(np.float32)
    for start, length in bursts:
        i0, i1 = int(start * sr), int((start + length) * sr)
        t = np.arange(i1 - i0) / sr
        x[i0:i1] += 12000 * np.sin(2 * np.pi * 440 * t)
    np.clip(x, -32768, 32767).astype(np.int16).tofile(path)


def test_peak_detection_finds_both_bursts(tmp_path):
    raw = tmp_path / "a.raw"
    synth_raw(str(raw))
    peaks = detect.find_peaks(str(raw))
    times = [t for t, _ in peaks]
    assert any(abs(t - 5.75) < 1.0 for t in times)
    assert any(abs(t - 20.75) < 1.0 for t in times)
    assert len(times) == 2


def test_window_clamping_keeps_7_25s():
    wins = detect.candidate_windows([3.0], duration=100)
    assert wins == [(0.0, 8.0)]
    wins = detect.candidate_windows([1.0], duration=8)
    assert 7 <= wins[0][1] - wins[0][0] <= 25 and wins[0][1] <= 8
    wins = detect.candidate_windows([97.0], duration=100)
    assert 7 <= wins[0][1] - wins[0][0] <= 25
    assert detect.candidate_windows([1.0], duration=6) == []


def test_caption_events_greedy_four_word_groups():
    words = [{"start": 0.0 + i * 0.4, "end": 0.35 + i * 0.4, "word": f"w{i}"}
             for i in range(9)]
    events = edit.caption_events(words)
    assert len(events) == 3
    s, e, text = events[0]
    assert abs(s - 0.0) < 0.01 and abs(e - 1.55) < 0.01
    assert text == "w0 w1 w2 w3"
    assert events[1][2] == "w4 w5 w6 w7"
    assert events[2][2] == "w8"


def test_caption_events_char_limit_18():
    words = [{"start": i * 0.5, "end": 0.4 + i * 0.5, "word": w}
             for i, w in enumerate(["aaaa", "bbbb", "cccc", "dddd", "eeee"])]
    events = edit.caption_events(words)
    assert events[0][2] == "aaaa bbbb cccc"
    assert events[1][2] == "dddd eeee"


def test_caption_events_break_on_gap_over_035s():
    words = [
        {"start": 0.0, "end": 0.3, "word": "hey"},
        {"start": 0.4, "end": 0.7, "word": "you"},
        {"start": 2.0, "end": 2.3, "word": "look"},
    ]
    events = edit.caption_events(words)
    assert [e[2] for e in events] == ["hey you", "look"]


def test_caption_events_drop_low_probability_words():
    words = [
        {"start": 0.0, "end": 0.3, "word": "um", "prob": 0.3},
        {"start": 0.4, "end": 0.7, "word": "go", "prob": 0.9},
        {"start": 0.8, "end": 1.1, "word": "huh", "prob": 0.2},
    ]
    events = edit.caption_events(words)
    assert [e[2] for e in events] == ["go"]


def test_caption_events_minimum_duration_04s():
    words = [{"start": 0.0, "end": 0.1, "word": "x"}]
    s, e, _ = edit.caption_events(words)[0]
    assert e - s >= 0.4


def test_rank_fallback_without_llm(monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    words = [{"start": float(i), "end": i + 0.9, "word": w}
             for i, w in enumerate(["THIS", "IS", "SO", "BAD", "LMAO", "BRO", "WHAT", "WAS", "THAT"])]
    h = rank.hook_for(words)
    assert h.isupper() and 0 < len(h.split()) <= 6


def test_mask_profanity():
    from clip_engine.legacy import clean
    assert clean.mask("what the fuck bro") == "what the f*** bro"
    assert clean.mask("SHIT that was ASS!") == "S*** that was A**!"
    assert "assume" == clean.mask("assume")


def test_hook_wrap_two_lines_of_16():
    hook = "AAAA BBBB CCCC DDDD EEEE FFFF GGGG HHHHH"
    assert len(hook) == 40
    from clip_engine.legacy.gta_edit import wrap_hook
    lines = wrap_hook(hook).split("\n")
    assert len(lines) <= 2
    assert all(len(l) <= 16 for l in lines)
    assert "\n".join(lines) == "AAAA BBBB CCCC\nDDDD EEEE FFFF"


def test_hook_picker_prefers_keyword_segment():
    words = [{"start": i * 0.6, "end": 0.5 + i * 0.6, "word": w}
             for i, w in enumerate(["WE", "WERE", "JUST", "DRIVING", "AROUND"])]
    words += [{"start": 6.0 + i * 0.6, "end": 6.5 + i * 0.6, "word": w}
              for i, w in enumerate(["NO", "WAY"])]
    assert rank.hook_for(words) == "NO WAY"


def test_hook_picker_fallback_wait_for_it(monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    assert rank.hook_for([]) == "WAIT FOR IT..."


def test_window_ends_at_segment_end_plus_one():
    words = [{"start": 15.0 + i, "end": 16.0 + i, "word": "x"} for i in range(8)]
    wins = detect.candidate_windows([20.0], 100, words)
    assert wins == [(10.0, 24.0)]


def test_trim_dangling_words():
    assert rank._trim_dangling("VICE CITY IS BACK AND IT'S") == "VICE CITY IS BACK"
    assert rank._trim_dangling("LOOK AT THE") == "LOOK AT"
    assert rank._trim_dangling("RUN TO") == "RUN"


import json, os, urllib.request

from clip_engine.legacy import gta_config as config


class _FakeResp:
    def __init__(self, content):
        self._c = content

    def read(self):
        return json.dumps({"choices": [{"message": {"content": self._c}}]}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_NO_WAY = [{"start": i * 0.6, "end": 0.5 + i * 0.6, "word": w}
           for i, w in enumerate(["WE", "WERE", "JUST", "DRIVING", "AROUND"])]
_NO_WAY += [{"start": 6.0 + i * 0.6, "end": 6.5 + i * 0.6, "word": w}
            for i, w in enumerate(["NO", "WAY"])]


def test_llm_hook_postprocess(monkeypatch):
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("LLM_API_KEY", "zz-test")
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None:
                        _FakeResp('"No Way He Survived That!!" extra words here'))
    hook = rank.hook_for(_NO_WAY)
    assert len(hook.split()) <= 7
    assert hook.isupper()
    assert '"' not in hook
    assert hook.startswith("NO WAY HE SURVIVED")
    assert rank.HOOK_SOURCE == "llm"


def test_llm_hook_dangling_trim_falls_back_when_too_short(monkeypatch):
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResp("AND THE"))
    assert rank.hook_for(_NO_WAY) == "NO WAY"
    assert rank.HOOK_SOURCE == "fallback"


def test_llm_hook_prompt_has_style_rule(monkeypatch):
    seen = {}

    def fake(req, timeout=None):
        seen["prompt"] = json.loads(req.data.decode())["messages"][0]["content"]
        return _FakeResp("Look At This")

    monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    rank.hook_for(_NO_WAY, style="gameplay")
    assert "max 7 words" in seen["prompt"]
    assert "dangling" in seen["prompt"]
    assert "did you know" in seen["prompt"]


def test_llm_hook_raise_falls_back(monkeypatch):
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1")

    def boom(req, timeout=None):
        raise RuntimeError("no server")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    assert rank.hook_for(_NO_WAY) == "NO WAY"
    assert rank.HOOK_SOURCE == "fallback"


def test_llm_hook_empty_reply_falls_back(monkeypatch):
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResp(""))
    assert rank.hook_for(_NO_WAY) == "NO WAY"
    assert rank.HOOK_SOURCE == "fallback"


def test_open_code_key_used_when_llm_api_key_unset(monkeypatch):
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(config, "LLM_API_KEY", None)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "zz-opencode")
    seen = {}

    def fake(req, timeout=None):
        seen["auth"] = req.headers.get("Authorization")
        return _FakeResp("He Did NOT Just Do That")

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    rank.hook_for(_NO_WAY)
    assert seen["auth"] == "Bearer zz-opencode"
    assert rank.HOOK_SOURCE == "llm"


def test_last_crop_parsing():
    line = ("[Parsed_cropdetect_0 @ 0x55] x1:0 x2:1919 y1:139 y2:939 "
            "w:1920 h:800 x:0 y:140 pts:1234 crop=1920:800:0:140")
    assert edit._last_crop(line) == "1920:800:0:140"
    assert edit._last_crop("no crop here") is None


def test_style_weights_action_scene_cuts():
    peaks = [(10.0, 100.0), (50.0, 100.0)]
    wins = [(0.0, 10.0), (40.0, 50.0)]
    cuts = [2.0, 4.0, 6.0, 45.0]
    best = detect.best_windows(peaks, wins, cuts, [], med=0.0, mad=1.0, n=1,
                               style="action")
    assert best[0][0] == 0.0


def test_comedy_skips_windows_with_few_words():
    peaks = [(10.0, 100.0), (50.0, 100.0)]
    wins = [(0.0, 10.0), (40.0, 50.0)]
    cuts = []
    quiet = [{"start": 1.0 + i, "end": 1.5 + i, "word": w}
             for i, w in enumerate(["a", "b"])]
    chatty = [{"start": 41.0 + i, "end": 41.5 + i, "word": w}
              for i, w in enumerate(["a", "b", "c", "d", "e", "f"])]
    best = detect.best_windows(peaks, wins, cuts, quiet + chatty,
                               med=0.0, mad=1.0, n=1, style="comedy")
    assert len(best) == 1 and best[0][0] == 40.0
