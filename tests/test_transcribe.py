"""Whisper-independent transcription logic: speech gate + trim window."""
from clip_engine.pick import transcribe


def w(start, end, word="x", prob=1.0):
    return {"start": start, "end": end, "word": word, "prob": prob}


def test_has_speech_needs_3_words_and_1s():
    assert transcribe.has_speech([w(0, 1), w(1, 2), w(2, 3)], [])
    assert not transcribe.has_speech([w(0, 0.2), w(1, 1.2)], [])
    assert not transcribe.has_speech([w(0, 0.1, prob=0.2)] * 5, [])  # low prob
    assert not transcribe.has_speech([], [])


def test_trim_window_offsets_and_bounds():
    words = [w(10.0, 12.0), w(12.0, 14.5), w(15.0, 16.0)]
    start, end = transcribe.trim_window(words, duration=30.0)
    assert start == 9.65            # 0.35s pre-roll
    assert end == 16.7              # 0.7s laugh tail
    # clamps to 7-35s
    tiny = [w(0.0, 0.5), w(0.5, 1.0)]
    s, e = transcribe.trim_window(tiny, duration=30.0)
    assert e - s >= 7.0
    s2, e2 = transcribe.trim_window([w(0, 60)] * 3, duration=100.0)
    assert e2 - s2 <= 35.0
    s3, e3 = transcribe.trim_window([], duration=12.0)
    assert (s3, e3) == (0.0, 12.0)


def test_trim_window_low_prob_words_ignored():
    words = [w(5, 6, prob=0.2), w(10, 11), w(11, 12)]
    s, e = transcribe.trim_window(words, duration=30.0)
    assert s == 9.65                # starts at first GOOD word, not the 0.2-prob one
