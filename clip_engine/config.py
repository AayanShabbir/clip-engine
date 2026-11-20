"""Paths and constants for stream-clipper."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.environ.get("CLIP_ENGINE_HOME") or ROOT


def _cfg(name):
    for base in (HOME, ROOT):
        p = os.path.join(base, name)
        if os.path.isfile(p):
            return p
    return os.path.join(ROOT, name)


STATE_DB = os.path.join(HOME, "state.db")
WATCHLIST = _cfg("watchlist.txt")
ACCOUNTS = _cfg("accounts.json")
FACECAM_JSON = _cfg("facecam.json")
CLIPS_DIR = os.path.join(HOME, "clips")
WORK_DIR = os.path.join(HOME, "work")
FRAMES_DIR = os.path.join(HOME, "frames" if os.environ.get("CLIP_ENGINE_HOME") else "_frames")
RECORDINGS_DIR = os.path.join(HOME, "recordings")

GTA_CLIPPER = "/home/zapitking/code/gta-clipper"
UPLOADER_DB = "/home/zapitking/code/uploader/posts.db"
CATEGORIES_OK = {"grand theft auto vi", "gta vi"}
MIN_DUR, MAX_DUR = 8.0, 60.0
MIN_CLIP_LEN, MAX_CLIP_LEN = 7.0, 35.0
MIN_COMEDY = 5.0                # relative-pick FLOOR only (v3): the absolute
                                # >=7 bar dropped 185 candidates in 2h with
                                # 0 posted; strictness lives in the face + QA
                                # gates now
RENDER_PER_TICK = int(os.environ.get("SC_RENDER_PER_TICK", "15"))
SCORE_PER_TICK = int(os.environ.get("SC_SCORE_PER_TICK", "24"))
SLOTS_PER_ACCOUNT = 2           # render until every account's next 2 posting
                                # slots are filled
MAX_PER_DAY = 10
DAILY_TARGET = int(os.environ.get("DAILY_TARGET", "30"))  # 3 accounts x cap 10
PASS_TOP_N = int(os.environ.get("SC_TOP_N", "15"))
DOWNLOAD_PER_TICK = 6
VETO_SECONDS = 45 * 60
POST_SPACING_MIN = 90           # v3: 90 min spacing per account (was 60)
# Buffer scheduling: explicit dueAt per post (picker lives in the shared
# uploader/buffer_post.next_slot; window/tz/cap constants are there too)
DAILY_CAP_PER_ACCOUNT = int(os.environ.get("DAILY_CAP_PER_ACCOUNT", "10"))
BUFFER_ORG_ID = os.environ.get("BUFFER_ORG_ID", "6afd323e388d26ff2df26161")
KEEP_RENDERED_DAYS = 7
MIN_FREE_GB = 25

# caption layout v3: headshot panel on top ~42% (owner standard), gameplay below
W, H = 1080, 1920
SPLIT_FACE_FRAC = 0.42

# style v2 (owner feedback): crop the game's own subtitles, TikTok hook box,
# low phonk bed
GAME_SUB_CROP_FRAC = 0.13        # bottom of gameplay source cut before scaling
GAME_TOP_CROP_FRAC = 0.10        # top of gameplay source cut (radio/HUD text)
MAX_GAME_ZOOM = 1.35             # gameplay panel vs native crop, cap
OVERLAY_BAND_FRAC = 0.18         # streamer caption bar; reallocates HUD/sub crop
HOOK_FONT_SIZE = 74
HOOK_MAX_LINE_CHARS = 26
HOOK_PAD_X, HOOK_PAD_Y = 60, 34
HOOK_LINE_GAP = 18
HOOK_TOP_SPLIT = 0               # hook box begins at frame top
HOOK_TOP_FULL = 0                # hook box starts at the top edge
MUSIC_DIR = os.path.join(ROOT, "assets", "music")
MUSIC_DUCK_DB = -22              # music level relative to speech (owner: ~-22 dB)
MUSIC_SKIP_S = 15.0              # start past the intro, at a beat-ish point
MUSIC_FADE_IN, MUSIC_FADE_OUT = 0.3, 0.8
LOUDNORM_I = -14                 # final mix target, LUFS
CAPTION_FONT = os.path.join(ROOT, "assets", "fonts", "Montserrat-Black.ttf")
EMOJI_FONT = "/usr/share/fonts/noto/NotoColorEmoji.ttf"
DEJAVU_BOLD = "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://opencode.ai/zen/go/v1")
AI_PROVIDERS = os.environ.get("AI_PROVIDERS", "github,opencode")
LLM_MODEL = os.environ.get("LLM_MODEL", "gemini-3.8-flash-medium")
PINNED_VISION_MODEL = "gemini-3.8-flash-medium"
VISION_BASE_URL = os.environ.get("VISION_BASE_URL", LLM_BASE_URL)
VISION_MODEL = os.environ.get("VISION_MODEL", PINNED_VISION_MODEL)
LLM_SESSION = "stream-clipper"
WHISPER_MODEL = os.environ.get("CLIPPER_WHISPER_MODEL", "large-v3-turbo")

if os.environ.get("CLIP_ENGINE_REQUIRE_HOME") == "1" and not os.environ.get("CLIP_ENGINE_HOME"):
    raise SystemExit("CLIP_ENGINE_HOME is required")


def _is_text_llm(name):
    n = (name or "").lower()
    return n.startswith("glm") or n.startswith("gpt-oss") or n.startswith("deepseek")


def vision_models():
    """Vision-capable models only. Never the text LLM (glm-*)."""
    env = (os.environ.get("VISION_MODEL") or "").strip() or PINNED_VISION_MODEL
    out = []
    for m in (env, PINNED_VISION_MODEL, "gemini-4-argon"):
        if not m or _is_text_llm(m):
            continue
        if m not in out:
            out.append(m)
    return tuple(out) or (PINNED_VISION_MODEL,)
