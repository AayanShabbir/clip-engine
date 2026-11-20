"""Word-by-word karaoke captions as ASS.

Layout: max 3 words per line, white with thick black outline, the word being
spoken highlighted yellow #FFE600 and scaled ~1.15x. One Dialogue event per
line — the highlight switch is a \\t transition inside the event, so a line is
never rendered twice. The line is vertically centred on the seam between
facecam and gameplay (split layout) or 62% down the frame (full-frame).
"""
import os

from clip_engine import config
from clip_engine.safety import masks

W, H = 1080, 1920
YELLOW = "&H00E6FF&"   # ASS is BGR: #FFE600
WHITE = "&HFFFFFF&"
SEAM_Y = int(H * config.SPLIT_FACE_FRAC)   # facecam/gameplay seam (derived)
FULL_Y = 1190          # ~62% down the frame in full-frame layout
FONT = "Montserrat"
SIZE = 100
OUTLINE = 8
HOOK_DUR = 2.5

# style v2 geometry: our subtitle line is centred on the seam; the hook box
# lives BELOW it (top of the gameplay panel) or at the top of the frame
SUBTITLE_HALF = int(SIZE * 0.75)      # approx half-height of a caption line
SUBTITLE_Y_RANGE = (SEAM_Y - SUBTITLE_HALF, SEAM_Y + SUBTITLE_HALF)
HOOK_CLEAR_GAP = 24
HOOK_TOP_SPLIT = config.HOOK_TOP_SPLIT
HOOK_TOP_FULL = config.HOOK_TOP_FULL


def _ts(t):
    t = max(t, 0.0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def group_words(words, max_words=3, max_chars=16, gap=0.35):
    """Greedy phrase groups: (start, end, [word dicts]) with timing per word."""
    groups, cur = [], []
    for w in words:
        if w.get("prob", 1.0) < 0.4:
            continue
        if cur:
            joined = " ".join(x["word"] for x in cur)
            if (len(cur) >= max_words
                    or len(joined) + 1 + len(w["word"]) > max_chars
                    or w["start"] - cur[-1]["end"] > gap
                    or cur[-1]["word"][-1:] in ".,!?"):
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def esc(s):
    s = s.replace("{", "(").replace("}", ")")
    for ch in ("\\", "%"):
        s = s.replace(ch, "\\" + ch)
    return s


def karaoke_events(groups, offset=0.0, y=None, hook=None, hook_dur=HOOK_DUR,
                   min_line=0.5, duration=None):
    """Karaoke captions: one event per word window [word.start, next.start),
    each showing the full line with ONLY that word highlighted (yellow + 1.15x,
    static override tags — libass \\t animations are line-scoped and leak to
    later words, so no transitions). Windows never overlap: exactly one caption
    is visible at any instant. y = vertical centre of the line (\\pos), None =
    default lower-third alignment."""
    ev = []

    def align():
        return (5, 60, y) if y is not None else (2, 0, 0)

    for g in groups:
        s0 = max(g[0]["start"] - offset, 0.0)
        e = max(g[-1]["end"] - offset, s0 + min_line)
        if e <= 0:
            continue
        bounds = [w["start"] - offset for w in g] + [e]
        a, ml, mv = align()
        for i, w in enumerate(g):
            t0, t1 = max(bounds[i], s0), max(bounds[i + 1], s0)
            if t1 <= t0:
                continue   # word starts before the clip (pre-roll clamp)
            text = []
            for j, w2 in enumerate(g):
                word = esc(masks.mask(w2["word"]))
                if j == i:
                    text.append(f"{{\\c{YELLOW}\\fscx110\\fscy110}}{word}")
                else:
                    text.append(f"{{\\c{WHITE}\\fscx100\\fscy100}}{word}")
            if y is not None:
                # \pos pins the line's centre exactly on the seam (MarginV is
                # unreliable for alignment 5 in libass)
                text = [f"{{\\pos({W // 2},{int(y)})}}"] + text
                mv = 0
            ev.append({"start": t0, "end": t1,
                       "text": " ".join(text), "align": a, "mv": mv})
    # groups can butt against each other (min_line extends a line past the next
    # group's start): trim overlaps so exactly one caption is ever visible
    ev.sort(key=lambda e: e["start"])
    trimmed = []
    for e in ev:
        if trimmed and trimmed[-1]["end"] > e["start"] \
                and trimmed[-1].get("style") == e.get("style"):
            trimmed[-1]["end"] = e["start"]
        if e["end"] > e["start"]:
            trimmed.append(e)
    ev = trimmed
    # Hold the last visible line across gaps (and to clip end) so QA frames at
    # t=1s and t=5s always see exactly one subtitle line. Windows still never
    # overlap: each event is extended only up to the next start.
    if ev:
        ev[0]["start"] = 0.0
        for a, b in zip(ev, ev[1:]):
            if a["end"] < b["start"]:
                a["end"] = b["start"]
        if duration is not None:
            ev[-1]["end"] = max(ev[-1]["end"], float(duration))
    if hook:
        ev.append({"start": 0.0, "end": hook_dur, "text": esc(hook.replace("\n", "\\N")),
                   "align": 8, "mv": 40, "style": "Hook"})
    return ev


def _style(name, font, size, alignment, marginv, outline=OUTLINE):
    return (f"Style: {name},{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
            f"-1,0,0,0,100,100,0,0,1,{outline},2,{alignment},60,60,{marginv},1")


def build_ass(events, path, y=None, credit=None, fontdir=None):
    """Write the ASS file. y = vertical centre for caption lines (alignment 5)."""
    if not fontdir:
        fontdir = os.path.join(config.ROOT, "assets", "fonts")
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}",
             "", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
             "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
             "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
             "Alignment, MarginL, MarginR, MarginV, Encoding",
             _style("Cap", FONT, SIZE, 5 if y is not None else 2, 0),
             _style("Hook", FONT, 96, 8, 40, outline=8),
             _style("Credit", "DejaVu Sans", 30, 3, 30, outline=3), "",
             "[Events]",
             "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for e in events:
        style = e.get("style", "Cap")
        # centred (5) and top-pinned (8) events carry their own MarginV
        mv = e["mv"] if e.get("align") in (5, 8) else 0
        lines.append(f"Dialogue: 0,{_ts(e['start'])},{_ts(e['end'])},{style},,"
                     f"0,0,{mv},,{e['text']}")
    if credit:
        lines.append(f"Dialogue: 0,{_ts(0.0)},{_ts(36000)},Credit,,0,0,0,,{esc(credit)}")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def highlight_changes(groups, offset=0.0):
    """Test helper: [(group_start, word, word_start)] in group order."""
    out = []
    for g in groups:
        s = g[0]["start"] - offset
        for i, w in enumerate(g):
            out.append((round(s, 3), w["word"], round(w["start"] - offset, 3)))
    return out


def _wrap_hook(text, font, max_w, max_chars=None):
    """Wrap the FULL phrase. Never drop leftover words."""
    max_chars = max_chars or config.HOOK_MAX_LINE_CHARS
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if len(t) <= max_chars and font.getlength(t) <= max_w:
            cur = t
        elif cur:
            lines.append(cur)
            cur = w
        else:
            cur = w
    if cur:
        lines.append(cur)
    return lines


def hook_png(text, out, full=False):
    """TikTok-native hook box as a PNG the render overlays for the WHOLE clip:
    white rounded box (~8% corner radius), bold black text (Anton, ~74px),
    max 2 lines of <=26 chars, centred. split mode: PNG is just the box, the
    render overlays it at frame top. Full mode adds a dark gradient; emoji
    use Noto Color Emoji when installed.
    Returns the box geometry {"x","y","w","h"} in frame coordinates."""
    from PIL import Image, ImageDraw, ImageFont
    text = text.strip()
    if not os.path.exists(config.EMOJI_FONT):
        text = "".join(ch for ch in text if ord(ch) < 0x1F000
                       and not 0x2600 <= ord(ch) <= 0x27BF
                       and not 0xFE00 <= ord(ch) <= 0xFE0F)
    path = config.CAPTION_FONT if os.path.exists(config.CAPTION_FONT) \
        else config.DEJAVU_BOLD
    size = config.HOOK_FONT_SIZE
    inner_w = W - 2 * config.HOOK_PAD_X
    font = ImageFont.truetype(path, size)
    try:
        font.set_variation_by_name("Black")
    except (AttributeError, OSError):
        pass
    from clip_engine.safety.qa import hook_words_missing
    lines = []
    fitted = False
    while size >= 36:
        font = ImageFont.truetype(path, size)
        try:
            font.set_variation_by_name("Black")
        except (AttributeError, OSError):
            pass
        lines = _wrap_hook(text, font, inner_w)
        if (len(lines) <= 3
                and all(font.getlength(l) <= inner_w for l in lines)
                and not hook_words_missing(text, lines)):
            fitted = True
            break
        size -= 6
    if not fitted or not lines or hook_words_missing(text, lines):
        return None
    tw = max(int(font.getlength(l)) for l in lines)
    lh = int(font.size) + config.HOOK_LINE_GAP
    box_h = int(lh * len(lines) - config.HOOK_LINE_GAP
                + 2 * config.HOOK_PAD_Y)
    box_w = int(tw + 2 * config.HOOK_PAD_X)
    radius = max(4, int(box_h * 0.08))
    box = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(box)
    bd.rounded_rectangle([0, 0, box_w - 1, box_h - 1], radius=radius,
                         fill=(255, 255, 255, 255))
    y = config.HOOK_PAD_Y
    emoji_font = ImageFont.truetype(config.EMOJI_FONT, 109) if os.path.exists(config.EMOJI_FONT) else None
    for l in lines:
        if emoji_font and any(ord(c) >= 0x1F000 for c in l):
            parts, buf = [], ""
            for ch in l:
                if ord(ch) >= 0x1F000:
                    if buf:
                        parts.append((buf, font, False)); buf = ""
                    parts.append((ch, emoji_font, True))
                elif ord(ch) not in range(0xFE00, 0xFE10):
                    buf += ch
            if buf:
                parts.append((buf, font, False))
            total = sum(size if color else f.getlength(t) for t, f, color in parts)
            x = (box_w - int(total)) // 2
            for text_part, part_font, color in parts:
                if color:
                    glyph = Image.new("RGBA", (136, 136), (0, 0, 0, 0))
                    ImageDraw.Draw(glyph).text((0, 0), text_part, font=part_font,
                                               embedded_color=True)
                    glyph = glyph.resize((size, size))
                    box.paste(glyph, (x, y), glyph)
                    x += size
                else:
                    bd.text((x, y), text_part, font=part_font,
                            fill=(17, 17, 17, 255))
                    x += int(part_font.getlength(text_part))
        else:
            bd.text(((box_w - int(font.getlength(l))) // 2, y), l, font=font,
                    fill=(17, 17, 17, 255))
        y += lh
    cx = (W - box_w) // 2
    if full:
        top = config.HOOK_TOP_FULL
        grad_h = top + box_h + 40
        img = Image.new("RGBA", (W, grad_h), (0, 0, 0, 0))
        shade = Image.new("RGBA", (W, grad_h), (0, 0, 0, 255))
        col = Image.new("L", (1, grad_h), 0)
        for i in range(grad_h):
            col.putpixel((0, i), max(0, 150 - int(150 * i / grad_h)))
        shade.putalpha(col.resize((W, grad_h)))
        img.paste(shade, (0, 0), shade)
        img.paste(box, (cx, top), box)
        geom = {"x": cx, "y": top, "w": box_w, "h": box_h}
    else:
        img = Image.new("RGBA", (W, box_h), (0, 0, 0, 0))
        img.paste(box, (cx, 0), box)
        geom = {"x": cx, "y": 0, "w": box_w, "h": box_h}
    img.save(out)
    return geom
