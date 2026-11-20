"""Memey hook post-processing and few-shot prompt."""
from clip_engine.pick import comedy as llm


def test_hook_prompt_has_ten_few_shots_and_formats():
    p = llm.HOOK_PROMPT
    assert p.count("→") >= 10 or p.count("->") >= 10
    for s in ("bro really said", "nah this is crazy", "chat is he serious",
              "POV:", "when the", "him:", "understatement", "all-caps"):
        assert s.lower() in p.lower()
    assert "16-24" in p
    assert "candidates" in p and "pick" in p


def test_memey_postprocess_keeps_formats():
    p = llm.postprocess_hook
    assert p("bro really said 💀") == "bro really said 💀"
    assert p("nah this is crazy 😭") == "nah this is crazy 😭"
    assert p("chat is he serious") == "chat is he serious"
    assert p("POV: she forgot the brakes") == "POV: she forgot the brakes"
    assert p("when the npc became family") == "when the npc became family"
    assert p("him: I got this") == "him: I got this"
    assert p("I'M HIM 💀") == "I'M HIM 💀"
    # extra emojis collapsed to one, not rejected
    s = p("bro really did it 💀😭😭")
    assert s.startswith("bro really did it")
    assert llm._emoji_count(s) <= 1
    assert p("Ron did something") == ""
    assert p("Kai is the new X") == ""


def test_fallback_hooks_are_six_and_postprocessable():
    cands = llm.fallback_hooks("I got this watch me drive into the ocean")
    assert len(cands) == 6
    kept = [llm.postprocess_hook(c) for c in cands]
    kept = [c for c in kept if c]
    assert len(kept) >= 4
