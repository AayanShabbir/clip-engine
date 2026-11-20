"""uploader CLI: poll | upload-approved | stats | run (loop)"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

from clip_engine.publish import buffer as buffer_post
from clip_engine.publish import hosting as cloudinary_up
from clip_engine.publish import uploader_config as config
from clip_engine.publish import uploader_db as db
from clip_engine.publish import discord_poll
from clip_engine.publish import stats


def cmd_poll(args):
    added = discord_poll.poll()
    print(f"[poll] {len(added)} newly approved")
    from clip_engine.publish import veto_poll
    queued = veto_poll.poll_veto()
    print(f"[veto] {len(queued)} auto-queued from stream-clipper")


def cmd_upload(args):
    config.load_secrets()
    dry = config.dryrun()
    con = db.connect()
    rows = db.approved_rows(con)
    print(f"[upload] {len(rows)} queued, DRYRUN={dry}")
    extra_taken = []   # dueAts picked this loop: Buffer readback lags behind
    for r in rows:
        clip = r["clip_path"]
        if not os.path.exists(clip):
            db.set_status(con, r["id"], "failed")
            print(f"[upload] {clip} missing, failed")
            continue
        public_id = os.path.splitext(os.path.basename(clip))[0]
        if dry:
            url = f"https://res.cloudinary.com/{config.cloudinary_conf()[0]}/video/upload/{public_id}.mp4"
            cloudinary_up.upload(clip, public_id, dryrun=True)
        else:
            url = cloudinary_up.upload(clip, public_id)
        if dry:
            print(f"[upload] dryrun: post {r['id']} left queued (nothing sent)")
            continue
        db.set_status(con, r["id"], "hosted", cloudinary_url=url)
        sidecar = json.load(open(clip + ".json")) if os.path.exists(clip + ".json") else {}
        text = r["text"] or config.post_text(sidecar.get("hook") or r["hook"],
                                             sidecar.get("credit"))
        # explicit dueAt (shared picker); extra_taken keeps same-loop posts spaced
        due = buffer_post.due_for_channel(
            r["channel_id"] or config.TIKTOK_CHANNEL_ID, extra_taken=extra_taken)
        if due:
            extra_taken.append(datetime.fromisoformat(due.replace("Z", "+00:00")))
        pid = buffer_post.create_post(text, r["channel_id"] or config.TIKTOK_CHANNEL_ID,
                                      url, due_at=due, dryrun=dry)
        if pid:
            db.set_status(con, r["id"], "buffered", buffer_post_id=str(pid))
        elif dry:
            print(f"[upload] dryrun: post {r['id']} left queued (nothing sent)")


def cmd_stats(args):
    config.load_secrets()
    stats.stats()


def cmd_run(args):
    while True:
        try:
            cmd_poll(args)
            cmd_upload(args)
        except Exception as e:
            print("[run] error:", type(e).__name__, config.sanitize(str(e)), flush=True)
        time.sleep(120)


def main(argv=None):
    p = argparse.ArgumentParser(prog="uploader")
    sub = p.add_subparsers(required=True)
    for name, fn in [("poll", cmd_poll), ("upload-approved", cmd_upload),
                     ("stats", cmd_stats), ("run", cmd_run)]:
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main(sys.argv[1:])
