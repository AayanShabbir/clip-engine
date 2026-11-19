"""Low phonk bed under every clip: NCS royalty-free tracks only (see
assets/music/LICENSES.md). Rotation keeps consecutive clips on different
tracks; the mix ducks the music under speech and loudness-normalises to
~-14 LUFS."""
import json
import os
import subprocess

from clip_engine import config

_ROTATE_STATE = os.path.join(config.WORK_DIR, ".music_rotate.json")


def list_tracks():
    return sorted(f for f in os.listdir(config.MUSIC_DIR) if f.endswith(".mp3"))


def pick():
    """Next track in rotation (ring over sorted filenames); None if empty."""
    tracks = list_tracks()
    if not tracks:
        return None
    idx = 0
    try:
        with open(_ROTATE_STATE) as f:
            idx = json.load(f).get("idx", 0) % len(tracks)
    except Exception:
        pass
    try:
        os.makedirs(config.WORK_DIR, exist_ok=True)
        with open(_ROTATE_STATE, "w") as f:
            json.dump({"idx": (idx + 1) % len(tracks)}, f)
    except OSError:
        pass   # rotation is best-effort: a wiped dir just restarts the ring
    return os.path.join(config.MUSIC_DIR, tracks[idx])


def audio_graph(dur, mus_i=1):
    """Audio filter fragment: [0:a] speech split into signal + duck key,
    [mus_i:a] music (intro skipped, faded, -24 dB), sidechain ducking, then
    loudnorm to ~-14 LUFS on the final mix."""
    f_out = max(dur - config.MUSIC_FADE_OUT, 0.0)
    return (
        "[0:a]asplit=2[speech][key];"
        f"[{mus_i}:a]atrim=start={config.MUSIC_SKIP_S:.3f},asetpts=PTS-STARTPTS,"
        f"afade=t=in:st=0:d={config.MUSIC_FADE_IN},"
        f"afade=t=out:st={f_out:.3f}:d={config.MUSIC_FADE_OUT},"
        f"volume={config.MUSIC_DUCK_DB}dB[mus];"
        "[mus][key]sidechaincompress=threshold=0.02:ratio=6:attack=20:"
        "release=400[dm];"
        "[speech][dm]amix=inputs=2:duration=first:dropout_transition=0,"
        f"loudnorm=I={config.LOUDNORM_I}:TP=-1.5:LRA=11,aresample=48000[aout]"
    )


def has_audio(src):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
         "stream=codec_type", "-of", "csv=p=0", src],
        capture_output=True, text=True)
    return bool(r.stdout.strip())
