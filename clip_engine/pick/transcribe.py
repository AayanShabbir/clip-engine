"""Whisper transcription, copied pattern from gta-clipper clipper/detect.transcribe."""
import numpy as np

from clip_engine import config

_MODEL = None
_DEV = None


def _model():
    """WhisperModel once per process: CUDA if constructable, else CPU."""
    global _MODEL, _DEV
    if _MODEL is None:
        from faster_whisper import WhisperModel
        try:
            _MODEL = WhisperModel(config.WHISPER_MODEL, device="cuda",
                                  compute_type="int8")
            _DEV = "cuda"
        except Exception as e:
            print(f"[sc] CUDA model unavailable ({e.__class__.__name__}); CPU",
                  flush=True)
            _MODEL = WhisperModel(config.WHISPER_MODEL, device="cpu",
                                  compute_type="int8")
            _DEV = "cpu"
    return _MODEL, _DEV


def _segments(model, media, vad=False):
    """Collect (words, segs, info) with word timestamps. Words with missing
    timestamps (whisper can yield start/end None) are dropped: they break every
    downstream arithmetics (the 'NoneType + int' bug)."""
    seg_iter, info = model.transcribe(media, word_timestamps=True, vad_filter=vad)
    words, segs = [], []
    for seg in seg_iter:
        segs.append((seg.start, seg.end))
        for w in seg.words or []:
            if w.start is None or w.end is None:
                continue
            words.append({"start": w.start, "end": w.end, "word": w.word.strip(),
                          "prob": float(getattr(w, "probability", 1.0) or 1.0)})
    return words, segs, info


def transcribe(media):
    """Return (words, segments, device, meta). meta carries the detected
    language: {'language': 'en', 'language_probability': 0.9}. Faster-whisper
    find_alignment can raise IndexError on noisy audio (empty jumps array) on
    ANY device — retry with VAD; if that still fails return no words so the
    caller treats it as no speech."""
    model, dev = _model()
    empty = {"language": None, "language_probability": 0.0}
    try:
        words, segs, info = _segments(model, media)
        return words, segs, dev, _meta(info)
    except IndexError:
        try:
            words, segs, info = _segments(model, media, vad=True)
            return words, segs, dev, _meta(info)
        except IndexError:
            print("[sc] transcribe alignment failed on both passes; no words "
                  "(treated as no speech)", flush=True)
            return ([], [], dev, empty)


def _meta(info):
    return {"language": getattr(info, "language", None),
            "language_probability":
                float(getattr(info, "language_probability", 0.0) or 0.0)}


def is_english(meta, min_prob=0.7):
    """Owner rule: only English clips, whisper must be confident."""
    return meta.get("language") == "en" and \
        (meta.get("language_probability") or 0.0) >= min_prob


def has_speech(words, segs):
    """Any real spoken words above whisper probability floor."""
    good = [w for w in words if w.get("prob", 1.0) >= 0.4]
    return len(good) >= 3 and sum(w["end"] - w["start"] for w in good) >= 1.0


def trim_window(words, duration, min_len=None, max_len=None):
    """(start, end): 0.35s before first word, 0.7s after last (laugh tail), 7-35s."""
    from clip_engine import config as c
    min_len = min_len or c.MIN_CLIP_LEN
    max_len = max_len or c.MAX_CLIP_LEN
    good = [w for w in words if w.get("prob", 1.0) >= 0.4]
    if not good:
        return 0.0, min(duration, max_len)
    start = max(good[0]["start"] - 0.35, 0.0)
    end = min(good[-1]["end"] + 0.7, duration)
    if end - start < min_len:
        end = min(start + min_len, duration)
    if end - start > max_len:
        end = start + max_len
    return round(start, 3), round(end, 3)
