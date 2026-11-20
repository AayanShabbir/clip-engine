import os

SOURCE = os.environ.get("CLIPPER_SOURCE", "gdrive:GTA6 Clips")
WHISPER_MODEL = os.environ.get("CLIPPER_WHISPER_MODEL", "large-v3-turbo")
MIN_FREE_GB = float(os.environ.get("CLIPPER_MIN_FREE_GB", "20"))
CLIPS_PER_HOUR = float(os.environ.get("CLIPPER_CLIPS_PER_HOUR", "6"))
POLL_SECONDS = int(os.environ.get("CLIPPER_POLL_SECONDS", "300"))
LLM_BASE_URL = os.environ.get("LLM_BASE_URL")
LLM_API_KEY = os.environ.get("LLM_API_KEY")
LLM_MODEL = os.environ.get("LLM_MODEL")

KEYWORDS = ["bro", "no way", "what", "lmao", "lol", "run", "bruh",
            "oh my god", "yo", "dude", "wait"]
