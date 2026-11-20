import os, re, subprocess
import numpy as np
from clip_engine import config

SR = 16000
KEYWORDS = ["bro", "no way", "what", "lmao", "lol", "run", "bruh",
            "oh my god", "yo", "dude", "wait"]
WIN = 0.5


def wav_to_raw(video, raw_path):
    subprocess.run(["ffmpeg", "-y", "-i", video, "-ac", "1", "-ar", str(SR),
                    "-f", "s16le", "-vn", raw_path],
                   check=True, capture_output=True)


def _rms(raw_path):
    data = np.fromfile(raw_path, np.int16).astype(np.float32)
    w = int(SR * WIN)
    n = len(data) // w
    if n == 0:
        return np.array([])
    x = data[: n * w].reshape(n, w)
    return np.sqrt((x ** 2).mean(axis=1) + 1e-9)


def find_peaks(raw_path):
    rms = _rms(raw_path)
    if len(rms) == 0:
        return []
    med = float(np.median(rms))
    mad = float(np.median(np.abs(rms - med)))
    sigma = float(os.environ.get("CLIPPER_PEAK_SIGMA", "2.5"))
    above = np.where(rms > med + sigma * mad)[0]
    groups, group = [], []
    for i in above:
        if group and (i - group[-1]) * WIN > 8.0:
            groups.append(group)
            group = []
        group.append(int(i))
    if group:
        groups.append(group)
    return [(g * WIN, float(rms[g])) for g in
            (max(gr, key=lambda j: rms[j]) for gr in groups)]


def loudness_stats(raw_path):
    rms = _rms(raw_path)
    med = float(np.median(rms))
    mad = float(np.median(np.abs(rms - med)))
    return med, mad


def transcribe(media):
    from faster_whisper import WhisperModel

    def _collect(segments):
        words, segs = [], []
        for seg in segments:
            segs.append((seg.start, seg.end))
            for w in seg.words or []:
                words.append({"start": w.start, "end": w.end, "word": w.word.strip(),
                              "prob": float(getattr(w, "probability", 1.0) or 1.0)})
        return words, segs

    try:
        device = "cuda"
        model = WhisperModel(config.WHISPER_MODEL, device=device, compute_type="int8")
        words, segs = _collect(model.transcribe(media, word_timestamps=True)[0])
        return words, segs, device
    except Exception as e:
        device = "cpu"
        print(f"[clipper] CUDA unavailable ({e.__class__.__name__}: {str(e)[:150]}); "
              f"falling back to CPU int8", flush=True)
        model = WhisperModel(config.WHISPER_MODEL, device=device, compute_type="int8")
        return (*_collect(model.transcribe(media, word_timestamps=True)[0]), device)


def scene_cuts(video):
    from scenedetect import open_video, SceneManager
    from scenedetect.detectors import ContentDetector
    v = open_video(video)
    sm = SceneManager()
    sm.add_detector(ContentDetector())
    sm.detect_scenes(v, show_progress=False)
    return [s[1].get_seconds() for s in sm.get_scene_list()]


def motion_scores(video, windows, fps=2.0):
    # cheap visual-motion estimate: mean abs frame diff on 64x36 gray @ fps
    r = subprocess.run(["ffmpeg", "-i", video, "-vf", f"fps={fps},scale=64:36",
                        "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                       capture_output=True)
    n = 64 * 36
    data = np.frombuffer(r.stdout, np.uint8)
    frames = data[: len(data) // n * n].reshape(-1, n).astype(np.float32)
    out = {w: 0.0 for w in windows}
    if len(frames) < 2:
        return out
    diff = np.abs(np.diff(frames, axis=0)).mean(axis=1)
    times = np.arange(1, len(frames)) / fps
    for (start, end) in windows:
        m = np.logical_and(times >= start, times < end)
        if m.any():
            out[(start, end)] = float(diff[m].mean())
    return out


def _segments(words, gap=1.0):
    segs, cur = [], []
    for w in words:
        if cur and w["start"] - cur[-1]["end"] > gap:
            segs.append(cur)
            cur = []
        cur.append(w)
    if cur:
        segs.append(cur)
    return segs


def candidate_windows(peaks, duration, words=None, segs=None):
    if segs is None:
        segs = [(s[0]["start"], s[-1]["end"]) for s in _segments(words)] if words else []
    wins = []
    for t in peaks:
        start = max(0.0, t - 10.0)
        anchor = t + 2.0
        seg_end = next((e for s, e in segs if s <= anchor <= e), None)
        end = (seg_end if seg_end is not None else t + 4.0) + 1.0
        end = min(end, duration)
        if end - start > 25:
            end = start + 25
        if end - start < 7:
            end = min(duration, start + 7)
        if end - start < 7:
            continue
        wins.append((round(start, 2), round(end, 2)))
    return wins


def _hits(text):
    toks = re.findall(r"[a-z]+", text.lower())
    return sum(t in KEYWORDS for t in toks) + \
        sum(text.lower().count(k) for k in ("no way", "oh my god"))


def best_windows(peaks, wins, cuts, words, med, mad, n, style="action", motion=None):
    rows, skipped = [], []
    for (start, end), (pt, prms) in zip(wins, peaks):
        z = (prms - med) / max(mad, 1e-9)
        ncut = sum(1 for c in cuts if start <= c < end)
        text = " ".join(w["word"] for w in words if start <= w["start"] < end)
        wc = len(text.split())
        if style == "comedy":
            if wc < 5:
                skipped.append((start, end, z + 1.5 * _hits(text)))
                continue
            score = z + 1.5 * _hits(text) + (1.0 if wc >= 8 else 0.0)
        elif style == "gameplay":
            score = ncut + (motion or {}).get((start, end), 0.0)
        else:
            # action: double weight on scene-cut density (was 0.5)
            score = z + 1.0 * ncut + 1.0 * _hits(text)
        rows.append((start, end, score))
    kept = []
    for s in sorted(rows, key=lambda r: r[2], reverse=True):
        if all(s[1] <= k[0] or s[0] >= k[1] for k in kept):
            kept.append(s)
        if len(kept) == n:
            break
    # safety net: comedy may filter too many windows; top up with skipped ones
    if len(kept) < n:
        for s in sorted(skipped, key=lambda r: r[2], reverse=True):
            if len(kept) >= n:
                break
            if all(s[1] <= k[0] or s[0] >= k[1] for k in kept):
                kept.append(s)
    return kept
