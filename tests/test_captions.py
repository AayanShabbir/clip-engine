"""Karaoke captions: grouping, per-word highlight timing, ASS output."""
from clip_engine.edit import captions

WORDS = [
    {"word": "bro", "start": 0.0, "end": 0.3, "prob": 1.0},
    {"word": "what", "start": 0.3, "end": 0.6, "prob": 1.0},
    {"word": "the", "start": 0.6, "end": 0.8, "prob": 1.0},
    {"word": "fuck.", "start": 0.8, "end": 1.1, "prob": 1.0},
    {"word": "he", "start": 2.0, "end": 2.3, "prob": 1.0},   # gap -> new group
    {"word": "is", "start": 2.3, "end": 2.5, "prob": 1.0},
    {"word": "gone", "start": 2.5, "end": 2.9, "prob": 1.0},
]


def test_group_words_breaks_on_gap_punct_and_length():
    groups = captions.group_words(WORDS)
    assert len(groups) == 3                       # max 3 words/line + gap splits
    assert [w["word"] for w in groups[0]] == ["bro", "what", "the"]
    assert [w["word"] for w in groups[1]] == ["fuck."]
    assert [w["word"] for w in groups[2]] == ["he", "is", "gone"]


def test_group_words_max_words():
    ws = [{"word": f"w{i}", "start": i * 0.2, "end": i * 0.2 + 0.2, "prob": 1.0}
          for i in range(10)]
    groups = captions.group_words(ws)
    assert all(len(g) <= 3 for g in groups)


def test_karaoke_events_highlight_changes_at_each_word_start():
    groups = captions.group_words(WORDS)
    changes = captions.highlight_changes(groups)
    # one highlight step per word, ordered, switch time == word start
    assert [c[2] for c in changes] == [w["start"] for w in WORDS]
    assert [c[1] for c in changes] == [w["word"] for w in WORDS]


def test_karaoke_events_nonoverlapping_no_duplicates():
    """Word windows never overlap: exactly one caption visible at any instant,
    so no word can ever render twice."""
    groups = captions.group_words(WORDS)
    events = [e for e in captions.karaoke_events(groups, offset=0.5)
              if e.get("style") != "Hook"]
    assert events
    assert events[0]["start"] == 0.0          # pre-roll clamped to clip start
    ordered = sorted(events, key=lambda e: e["start"])
    for a, b in zip(ordered, ordered[1:]):
        assert b["start"] >= a["end"], "overlapping captions = duplicate words"
    # each event highlights exactly one word in yellow
    for e in events:
        assert e["text"].count("\\c&H00E6FF&") == 1
        assert e["text"].count("\\fscx110") == 1
    joined = " ".join(e["text"] for e in events)
    assert joined.count("what") >= 1          # words survive across events


def test_karaoke_events_highlight_current_word_only():
    """The event covering 'is' (2.3-2.5) highlights only 'is'."""
    groups = captions.group_words(WORDS[4:])   # he(2.0-2.3) is(2.3-2.5) gone(2.5-2.9)
    ev = [e for e in captions.karaoke_events(groups, offset=0.0, y=captions.SEAM_Y)]
    is_ev = [e for e in ev if e["start"] == 2.3][0]
    assert "\\c&H00E6FF&\\fscx110\\fscy110}is" in is_ev["text"]
    assert "he" in is_ev["text"] and "gone" in is_ev["text"]
    assert is_ev["align"] == 5 and is_ev["mv"] == 0
    assert f"\\pos({captions.W // 2},{captions.SEAM_Y})" in is_ev["text"]


def test_build_ass_has_styles_and_dialogues(tmp_path):
    groups = captions.group_words(WORDS)
    events = captions.karaoke_events(groups, y=captions.SEAM_Y, hook="HE IS GONE")
    p = str(tmp_path / "out.ass")
    captions.build_ass(events, p, y=captions.SEAM_Y, credit="twitch.tv/kaicenat")
    txt = open(p).read()
    assert "PlayResX: 1080" in txt and "PlayResY: 1920" in txt
    assert "Montserrat" in txt
    assert "&H00E6FF&" in txt                      # yellow #FFE600 (ASS BGR)
    cap_lines = [l for l in txt.splitlines() if l.startswith("Dialogue:") and ",Cap,," in l]
    hook_lines = [l for l in txt.splitlines() if ",Hook,," in l]
    credit_lines = [l for l in txt.splitlines() if ",Credit,," in l]
    assert len(cap_lines) == 7                     # one per word window, no dupes
    assert len(hook_lines) == 1 and len(credit_lines) == 1
    assert "0:00:00.00" in hook_lines[0]           # hook from clip start
    assert "10:00:00.00" in credit_lines[0]        # credit for the whole clip
    assert "twitch.tv/kaicenat" in credit_lines[0]
    # caption lines are pinned with \pos at the seam (540, 768)
    assert all(f"\\pos({captions.W // 2},{captions.SEAM_Y})" in l
               for l in cap_lines)
    assert ",100,&H00FFFFFF" in txt
    assert ",8,2,5," in txt                       # thick stroke + soft shadow


def test_swears_masked_in_events():
    groups = captions.group_words(WORDS)
    events = captions.karaoke_events(groups)
    joined = " ".join(e["text"] for e in events)
    assert "f*ck" in joined or "f****" in joined
    assert "fuck" not in joined


def test_karaoke_covers_full_duration():
    """Gaps between spoken groups are held so exactly one Cap line is visible
    from t=0 through the clip duration (QA samples t=1s and t=5s)."""
    groups = captions.group_words(WORDS)
    events = [e for e in captions.karaoke_events(groups, duration=8.0)
              if e.get("style") != "Hook"]
    assert events[0]["start"] == 0.0
    assert events[-1]["end"] >= 8.0
    ordered = sorted(events, key=lambda e: e["start"])
    for a, b in zip(ordered, ordered[1:]):
        assert a["end"] == b["start"]
    # a sampled frame at t=5 (inside the 1.1s -> 2.0s spoken gap, and well
    # after the last word at 2.9s) still has exactly one event
    for t in (1.0, 5.0):
        hits = [e for e in ordered if e["start"] <= t < e["end"]]
        assert len(hits) == 1, (t, hits)
