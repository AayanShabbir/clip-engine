"""Hook box must fit the full phrase or refuse the clip."""
from clip_engine.edit import captions


class _WideFont:
    def getlength(self, t):
        return len(t) * 80


def test_wrap_hook_never_drops_words():
    text = "POV: the radio broke mid vehicular manslaughter"
    lines = captions._wrap_hook(text, _WideFont(), max_w=200, max_chars=12)
    assert "manslaughter" in " ".join(lines)
    assert lines != lines[:2] or len(lines) <= 2
    assert " ".join(lines).split() == text.split()


def test_hook_png_fits_full_radio_phrase(tmp_path):
    text = "POV: the radio broke mid vehicular manslaughter"
    g = captions.hook_png(text, str(tmp_path / "h.png"))
    assert g is not None
    assert g["h"] > 0 and g["w"] > 0


def test_hook_png_refuses_impossible_word(tmp_path):
    g = captions.hook_png("x" * 220, str(tmp_path / "nope.png"))
    assert g is None
