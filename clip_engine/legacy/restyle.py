"""One-off: re-render the 3 most recent good clips in style v2 (same clip
ids), update their sidecars + posts rows with the new hook/post caption/music
track, extract t=1s and t=5s frames, and post "[STYLE v2]" previews to
#clip-approvals for the owner to compare.

Run as a systemd --user transient unit (long renders):
  systemd-run --user --unit=sc-style-restyle -p WorkingDirectory=<root> \
      <python> -m sc.restyle
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clip_engine.publish import scheduler as assign  # noqa: E402
from clip_engine import config
from clip_engine.edit import render as edit
from clip_engine.edit import layout as facecam
from clip_engine.pick import comedy as llm
from clip_engine.edit import music
from clip_engine import store as state
from clip_engine.publish import discord as post_discord
from clip_engine.pick import transcribe as tr  # noqa: E402
from clip_engine.ops import run as runner  # noqa: E402

TARGETS = os.environ.get(
    "SC_RESTYLE_TARGETS",
    "3754385558,1192304498,1638259227").split(",")


def _envfile(path):
    try:
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    except OSError:
        pass


def main():
    _envfile("/home/zapitking/.config/gta-clipper/secrets.env")
    _envfile(os.path.join(os.path.expanduser("~"),
                          ".hermes/profiles/engineer/.env"))
    con = state.connect()
    for cid in TARGETS:
        row = con.execute("SELECT * FROM clips WHERE id=?", (cid,)).fetchone()
        post = con.execute("SELECT * FROM posts WHERE clip_id=?",
                           (cid,)).fetchone()
        streamer = row["streamer"]
        src = None
        try:
            src = runner.download_clip(row["url"], cid, streamer)
            words, segs, dev, meta = tr.transcribe(src)
            transcript = " ".join(w["word"] for w in words).strip()
            box = facecam.facecam_box(streamer, src)
            if box and not facecam.validate_box(box, src):
                print(f"[restyle] {cid}: cached facecam box failed; full-frame",
                      flush=True)
                box = None
            layout = "split" if box else "full"
            # keep the approved cut window
            start, end = float(post["start"]), float(post["end"])
            payload = llm.hook_for(transcript, streamer=streamer)
            out = os.path.join(config.CLIPS_DIR, f"{streamer}_{cid}.mp4")
            edit.render(src, out, start, end, words, layout, box, streamer,
                        hook=payload["hook"], credit=f"twitch.tv/{streamer}")
            track = ""
            try:
                track = open(out + ".music.txt").read().strip()
            except OSError:
                pass
            # frames at t=1s and t=5s for the owner comparison
            for t in (1, 5):
                runner.caption_frame(out, t=t)
            side = json.load(open(out + ".json"))
            side.update({
                "hook": payload["hook"], "candidates": payload["candidates"],
                "text": payload["post_caption"], "music": track,
                "layout": layout, "start": start, "end": end,
                "credit": f"twitch.tv/{streamer}",
                "style": "v2"})
            with open(out + ".json", "w") as f:
                json.dump(side, f, indent=1)
            # queue reads hook/text from the posts row: keep them in sync
            con.execute("UPDATE posts SET hook=?, text=? WHERE clip_id=?",
                        (payload["hook"], payload["post_caption"], cid))
            con.execute("UPDATE clips SET status='rendered' WHERE id=?", (cid,))
            con.commit()
            status, mid = post_discord.post_for_review(
                out, f"[STYLE v2] {payload['hook']} | {streamer}")
            print(f"[restyle] {cid}: {streamer} {start:.1f}-{end:.1f}s "
                  f"{layout} hook={payload['hook']!r} music={track} "
                  f"discord={status} msg={mid}", flush=True)
        except Exception as e:
            print(f"[restyle] {cid} failed: {e.__class__.__name__}: "
                  f"{str(e)[:300]}", flush=True)
        finally:
            if src and os.path.exists(src):
                os.remove(src)
    con.close()


if __name__ == "__main__":
    main()
