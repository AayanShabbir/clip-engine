import glob, os, re, subprocess

from clip_engine.legacy import clean

W, H = 1080, 1920
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANTON = os.path.join(ROOT, "assets", "fonts", "Anton-Regular.ttf")
FONTDIR = os.path.dirname(ANTON)


def _font():
    exact = "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"
    if os.path.exists(exact):
        return exact
    r = subprocess.run(["fc-match", "-f", "%{file}", "DejaVu Sans:bold"],
                       capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    for pat in ("/usr/share/fonts/**/DejaVuSans-Bold.ttf", "/usr/share/fonts/**/*.ttf"):
        m = sorted(glob.glob(pat, recursive=True))
        if m:
            return m[0]
    return None


FONT = _font()


def wrap_hook(text, max_chars=16, max_lines=2):
    lines = []
    for word in text.split():
        if lines and len(lines[-1]) + 1 + len(word) <= max_chars:
            lines[-1] += " " + word
        elif len(lines) < max_lines:
            lines.append(word)
        else:
            break
    return "\n".join(lines[:max_lines])


def hook_fontsize(wrapped, base=72, limit=14):
    longest = max(len(l) for l in wrapped.split("\n"))
    if longest > limit:
        return int(base * limit / longest)
    return base


def caption_events(words, offset=0.0):
    # phrase-based greedy grouping: <=4 words, <=18 chars, break on punctuation
    # or a >0.35s gap; each event lasts >=0.4s; words with prob<0.4 dropped
    events, cur = [], []

    def flush():
        if not cur:
            return
        s = max(cur[0]["start"] - offset, 0.0)
        e = max(cur[-1]["end"] - offset, s + 0.4)
        events.append((s, e, clean.mask(" ".join(w["word"] for w in cur))))

    for w in words:
        if w.get("prob", 1.0) < 0.4:
            continue
        if cur:
            joined = " ".join(x["word"] for x in cur)
            if (len(cur) >= 4
                    or len(joined) + 1 + len(w["word"]) > 18
                    or w["start"] - cur[-1]["end"] > 0.35
                    or cur[-1]["word"][-1:] in ".,!?"):
                flush()
                cur = []
        cur.append(w)
    flush()
    return events


def _ts(t):
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _ass_style(style):
    if style == "action":
        font, size, outline = "Anton", 90, 7
    else:  # comedy / gameplay: DejaVu Sans Bold 78, white, outline 6
        font, size, outline = "DejaVu Sans", 78, 6
    return (f"Style: Cap,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
            f"-1,0,0,0,100,100,0,0,1,{outline},0,2,60,60,330,1")


def build_ass(events, path, style="action"):
    lines = ["[Script Info]", "ScriptType: v4.00+",
             f"PlayResX: {W}", f"PlayResY: {H}", "",
             "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
             "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
             "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
             "Alignment, MarginL, MarginR, MarginV, Encoding",
             _ass_style(style), "",
             "[Events]",
             "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    pop = "{\\fscx80\\fscy80\\t(0,120,\\fscx100\\fscy100)}" if style == "action" else ""
    for s, e, text in events:
        text = text.replace("{", "(").replace("}", ")")
        lines.append(f"Dialogue: 0,{_ts(s)},{_ts(e)},Cap,,0,0,0,,{pop}{text}")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def _esc(s):
    for ch in ("\\", ":", "%", "'", ","):
        s = s.replace(ch, "\\" + ch)
    return s


_CROP_RE = re.compile(r"crop=(\d+:\d+:\d+:\d+)")


def _last_crop(stderr):
    m = _CROP_RE.findall(stderr)
    return m[-1] if m else None


def detect_crop(src, start, frames=60):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(start), "-i", src,
                        "-frames:v", str(frames), "-vf", "cropdetect=24:16:0",
                        "-f", "null", "-"], capture_output=True, text=True)
    return _last_crop(r.stderr)


def render(src, start, end, hook, out_path, ass_path, style="action"):
    wrapped = wrap_hook(clean.mask(hook))
    if style == "action":
        fs, color, border, fontfile = 96, "0xFFE600", 8, ANTON
    else:
        fs, color, border, fontfile = 72, "white", 6, FONT
    hook_files = []
    for i, ln in enumerate(wrapped.split("\n")):
        p = f"{ass_path}.hook{i}"
        with open(p, "w") as f:
            f.write(ln + "\n")
        hook_files.append(p)
    crop = detect_crop(src, start)
    pre = "setpts=PTS-STARTPTS," + (f"crop={crop}," if crop else "")
    dts = ",".join(
        f"drawtext=enable='lt(t,2.5)':textfile={_esc(p)}:fontfile={_esc(fontfile)}:"
        f"fontsize={fs}:fontcolor={color}:borderw={border}:bordercolor=black:"
        f"x=(w-text_w)/2:y={170 + round(i * fs * 1.15)}"
        for i, p in enumerate(hook_files))
    vf = (f"[0:v]{pre}scale=1080:1920:force_original_aspect_ratio=increase,"
          f"crop=1080:1920,boxblur=20:5[bg];"
          f"[0:v]{pre}crop=ih*4/3:ih,scale=1080:-2[fg];"
          f"[bg][fg]overlay=(W-w)/2:(H-h)/2[base];"
          f"[base]subtitles={_esc(ass_path)}:fontsdir={_esc(FONTDIR)}[c];"
          f"[c]{dts}[v]")
    cmd = ["ffmpeg", "-y", "-ss", str(start), "-to", str(end), "-i", src,
           "-map", "[v]", "-map", "0:a?", "-filter_complex", vf,
           "-c:v", "libx264", "-crf", "20", "-preset", "medium",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
           "-movflags", "+faststart", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg render failed: " + r.stderr[-1000:])
