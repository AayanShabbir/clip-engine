"""TikTok stats. Buffer docs only expose aggregatedPostMetrics
(postCount/reactions/comments baseline; personal API key only; our key is
channel-scoped — organization query is FORBIDDEN), and no TikTok views metric.
So: log the limitation, keep the CSV schema ready."""
import csv
import os

from clip_engine.publish import buffer as buffer_post
from clip_engine.publish import uploader_config as config

CSV_PATH = os.path.join(os.path.dirname(__file__), "scoreboard.csv")
HEADER = ["clip_id", "posted_at", "views", "likes", "comments", "shares", "url"]


def ensure_csv():
    if not os.path.exists(CSV_PATH):
        with open(CSV_PATH, "w", newline="") as f:
            csv.writer(f).writerow(HEADER)
    return CSV_PATH


def stats(con=None, dryrun=True):
    ensure_csv()
    print("[stats] no TikTok metrics endpoint available: Buffer's "
          "aggregatedPostMetrics is personal-API-key-only (our key is channel-scoped) "
          "and returns postCount/reactions/comments only — no TikTok views. "
          f"CSV schema ready at {CSV_PATH}")
    if not dryrun:  # try anyway if explicitly asked (non-dry)
        q = ('query { aggregatedPostMetrics(input: {organizationId: "%s"'
             ' startDateTime: "2026-11-01T00:00:00Z" endDateTime: "2026-12-01T00:00:00Z"'
             ' channelIds: ["%s"]}) { metrics { type value unit } } }'
             % (os.environ.get("BUFFER_ORG_ID", ""), config.TIKTOK_CHANNEL_ID))
        try:
            print("[stats] attempt:", buffer_post.send({"query": q}))
        except Exception as e:
            print("[stats] attempt failed:", type(e).__name__, e)
    return CSV_PATH
