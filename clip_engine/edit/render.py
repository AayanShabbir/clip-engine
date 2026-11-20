"""Render modern vertical streamer clips: split facecam/gameplay or full-frame,
word-by-word karaoke captions, TikTok-native hook box, LLM hook, twitch credit,
low phonk bed, 1080x1920 h264 crf 20."""
import os
import subprocess

from clip_engine.edit import captions
from clip_engine import config
from clip_engine.pick import comedy as llm
from clip_engine.safety import masks
from clip_engine.edit import music
from clip_engine.pick import transcribe

FONTDIR = os.path.join(config.ROOT, "assets", "fonts")


class NoGameplay(ValueError):
    """Source is mostly one camera; no gameplay region at <= 1.35x."""


def hook_for(transcript, context="GTA 6 clip"):
    """Style-v2 hook (3 candidates logged, model's pick). Full payload with
    the post caption lives in llm.hook_for."""
    return llm.hook_for(transcript, context)["hook"]


def gameplay_crop(sh, y0=0):
    """Gameplay region below the facecam (y0), minus the bottom
    GAME_SUB_CROP_FRAC where GTA VI draws its own subtitles, before scaling
    into the bottom panel."""
    gh = int((sh - y0) * (1 - config.GAME_SUB_CROP_FRAC))
    return gh - gh % 2


def split_vf(sw, sh, fw_, fh_, fx, fy, game=None, overlay_band=None):
    """Facecam crop on top, gameplay below; both panels exactly fill their
    half (face_h + game_h == H), full 1080 width, no gaps or letterbox.

    Gameplay is the source minus the facecam box, center-biased, zoom
    capped at MAX_GAME_ZOOM. Raises NoGameplay when no such region exists.
    """
    from clip_engine.edit import layout as facecam
    face_h = int(config.H * config.SPLIT_FACE_FRAC)
    game_h = config.H - face_h
    if game is None:
        game = facecam.gameplay_window(sw, sh, (fx, fy, fw_, fh_),
                                       config.W, game_h,
                                       overlay_band=overlay_band)
    if game is None:
        raise NoGameplay("no gameplay")
    gx, gy, gw, gh = game
    return (f"[0:v]crop={fw_}:{fh_}:{fx}:{fy},scale={config.W}:{face_h},"
            f"setsar=1[top];"
            f"[0:v]crop={gw}:{gh}:{gx}:{gy},scale={config.W}:{game_h},"
            f"setsar=1[bot];[top][bot]vstack=inputs=2[v]")


def render(src, out, start, end, words, layout, box, streamer, hook=None,
           credit=None, overlay_band=None):
    """Render the trimmed clip. words: whisper words on the source timeline."""
    face_h = int(config.H * config.SPLIT_FACE_FRAC)
    game_h = config.H - face_h
    offset = start
    groups = captions.group_words(words)
    y = captions.SEAM_Y if layout == "split" and box else captions.FULL_Y
    dur = max(end - start, 0.5)
    events = captions.karaoke_events(groups, offset=offset, y=y, duration=dur)
    ass = out + ".ass"
    captions.build_ass(events, ass, y=y, credit=credit)

    # probe source size
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", src], capture_output=True, text=True)
    sw, sh = (int(x) for x in r.stdout.strip().split(","))

    if layout == "split" and box:
        from clip_engine.edit import layout as facecam
        fx, fy, fw_, fh_ = facecam.expand_to_crop(box, sw, sh, config.W / face_h)
        # even dims/offsets: libx264 needs even output and crop bounds must hold
        fx, fy = max(0, fx - (fx % 2)), max(0, fy - (fy % 2))
        fw_, fh_ = (fw_ - fw_ % 2), (fh_ - fh_ % 2)
        vf = split_vf(sw, sh, fw_, fh_, fx, fy, overlay_band=overlay_band)
        map_v = "[v]"
    else:
        vf = (f"[0:v]scale={config.W}:{config.H}"
              f":force_original_aspect_ratio=increase,crop={config.W}:{config.H},"
              f"setsar=1[v]")
        map_v = "[v]"
    a = ass.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    fd = FONTDIR.replace(":", "\\:")
    vf += f";{map_v}subtitles='{a}':fontsdir='{fd}'[vsub]"

    # extra inputs: hook box PNG first, then the music track
    inputs = ["-ss", f"{start:.3f}", "-i", src]
    n = 1
    png_i = mus_i = None
    if hook:
        os.makedirs(config.WORK_DIR, exist_ok=True)
        png = os.path.join(config.WORK_DIR,
                           os.path.basename(out) + ".hook.png")
        geom = captions.hook_png(hook, png, full=not (layout == "split" and box))
        if geom is None:
            raise ValueError("hook does not fit")
        inputs += ["-i", png]
        png_i, n = n, n + 1
    track = music.pick() if music.has_audio(src) else None
    if track:
        inputs += ["-i", track]
        mus_i, n = n, n + 1
        vf += ";" + music.audio_graph(dur, mus_i)
    if png_i is not None:
        top = 0
        vf += (f";[vsub][{png_i}:v]overlay=(main_w-overlay_w)/2:{top}"
               f":format=auto[vout]")
        vout = "[vout]"
    else:
        vout = "[vsub]"

    cmd = ["ffmpeg", "-y", *inputs, "-t", f"{dur:.3f}",
           "-filter_complex", vf, "-map", vout,
           "-map", "[aout]" if track else "0:a?",
           "-c:v", "libx264", "-crf", "20", "-preset", "veryfast",
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
           "-r", "30", out + ".tmp.mp4"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        if os.path.exists(out + ".tmp.mp4"):
            os.remove(out + ".tmp.mp4")   # never leave a half-written file behind
        raise RuntimeError(
            f"ffmpeg failed rc={r.returncode}\nFILTER: {vf}\nSTDERR:\n{r.stderr[-2500:]}")
    os.replace(out + ".tmp.mp4", out)     # atomic: moov atom complete before rename
    if track:
        # track per clip, folded into the sidecar by the render caller
        with open(out + ".music.txt", "w") as f:
            f.write(os.path.basename(track) + "\n")
    return out
