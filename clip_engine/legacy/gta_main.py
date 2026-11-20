import argparse, json, os, subprocess, sys, time, traceback
from clip_engine.legacy import gta_config as config
from clip_engine.legacy import gta_db as db
from clip_engine.legacy import gta_discord as discord_post
from clip_engine.sources import drive as ingest
from clip_engine.sources import detect
from clip_engine.legacy import rank
from clip_engine.legacy import gta_edit as edit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "state.db")
WORK = os.path.join(ROOT, "work")
EDITS = os.path.join(ROOT, "edits")


def probe_duration(src):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", src], capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def process_file(con, jid, src, context=None, credit=None, style="action"):
    os.makedirs(WORK, exist_ok=True)
    os.makedirs(EDITS, exist_ok=True)
    con.execute("UPDATE jobs SET status='processing', updated_at=? WHERE id=?",
                (time.time(), jid))
    con.commit()
    raw = os.path.join(WORK, jid + ".raw")
    detect.wav_to_raw(src, raw)
    peaks = detect.find_peaks(raw)
    med, mad = detect.loudness_stats(raw)
    print(f"[clipper] {len(peaks)} loud peaks", flush=True)
    words, segs, device = detect.transcribe(src)
    print(f"[clipper] {len(words)} words, whisper device={device}", flush=True)
    cuts = detect.scene_cuts(src)
    duration = probe_duration(src)
    wins = detect.candidate_windows([p[0] for p in peaks], duration, segs=segs)
    motion = detect.motion_scores(src, wins) if style == "gameplay" else None
    n = max(3, int(config.CLIPS_PER_HOUR * duration / 3600))
    best = detect.best_windows(peaks, wins, cuts, words, med, mad, n,
                               style=style, motion=motion)
    print(f"[clipper] {len(best)} candidate windows: {best}", flush=True)
    if not best:
        raise RuntimeError("no candidate windows found")
    try:
        for i, (start, end, score) in enumerate(best):
            win_words = [w for w in words if start <= w["start"] < end]
            win_segs = [[w for w in words if s <= w["start"] < e]
                        for (s, e) in segs if s < end and e > start]
            hook = rank.hook_for(win_words, win_segs, context, style=style)
            if len(win_words) < 3 or (style == "gameplay" and len(win_words) < 5):
                events = []
            else:
                events = edit.caption_events(win_words, offset=start)
            ass = os.path.join(WORK, f"{jid[:8]}_{i}.ass")
            edit.build_ass(events, ass, style=style)
            out = os.path.join(EDITS, f"{jid[:8]}_{i}.mp4")
            edit.render(src, start, end, hook, out, ass, style=style)
            cur = con.execute(
                "INSERT INTO clips (job_id,start,end,score,hook,path,status,created_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (jid, start, end, score, hook, out, "made", time.time()))
            clip_id = cur.lastrowid
            with open(out + ".json", "w") as f:
                json.dump({"source": src, "start": start, "end": end, "score": score,
                           "hook": hook, "hook_source": rank.HOOK_SOURCE,
                           "style": style, "credit": credit, "clip_id": clip_id,
                           "transcript": win_words}, f)
            print(f"[clipper] made {out} {start:.1f}-{end:.1f}s score={score:.2f} "
                  f"style={style} hook={hook!r}", flush=True)
    finally:
        for f in os.listdir(WORK):
            if f == jid + ".raw" or (f.startswith(jid[:8])
                                     and (f.endswith(".ass") or ".hook" in f)):
                os.remove(os.path.join(WORK, f))
    con.execute("UPDATE jobs SET status='done', updated_at=? WHERE id=?",
                (time.time(), jid))
    con.commit()


def process(path, context=None, credit=None, style="action"):
    con = db.connect(DB_PATH)
    jid = db.add_job(con, os.path.abspath(path))
    process_file(con, jid, os.path.abspath(path), context, credit, style)


def _post_clip(con, cid, path):
    status, mid = discord_post.post_for_review(path, path + ".json")
    if mid:
        con.execute("UPDATE clips SET discord_message_id=? WHERE id=?", (mid, cid))
        con.commit()
    return status, mid


def review_one(path):
    con = db.connect(DB_PATH)
    row = con.execute("SELECT id, path FROM clips WHERE path=? AND status='made'",
                      (os.path.abspath(path),)).fetchone()
    if not row:
        print(f"[clipper] no made clip at {path}", flush=True)
        return
    _post_clip(con, row[0], row[1])


def review_all():
    con = db.connect(DB_PATH)
    rows = con.execute("SELECT id, path FROM clips WHERE status='made' "
                       "AND discord_message_id IS NULL ORDER BY id").fetchall()
    print(f"[clipper] review-all: {len(rows)} clips to post", flush=True)
    for cid, path in rows:
        try:
            _post_clip(con, cid, path)
        except Exception as e:
            print(f"[clipper] review failed for clip {cid}: "
                  f"{e.__class__.__name__}: {e}", flush=True)


def run():
    con = db.connect(DB_PATH)
    print(f"[clipper] loop starting, source={config.SOURCE}", flush=True)
    while True:
        try:
            srcs = ingest.ingest(con)
            print(f"[clipper] ingest: {len(srcs)} videos", flush=True)
        except Exception as e:
            print(f"[clipper] source unavailable ({config.SOURCE}): {e}; "
                  f"staying up, will retry in {config.POLL_SECONDS}s", flush=True)
        jid = db.next_new(con)
        if jid:
            try:
                dst = ingest.fetch(con, jid, WORK)
                print(f"[clipper] processing job {jid[:8]} from {dst}", flush=True)
                process_file(con, jid, dst)
                if os.path.dirname(dst) == WORK:
                    os.remove(dst)
            except Exception as e:
                traceback.print_exc()
                con.execute("UPDATE jobs SET status='failed', error=?, updated_at=? "
                            "WHERE id=?", (str(e)[:500], time.time(), jid))
                con.commit()
        time.sleep(config.POLL_SECONDS)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "process":
        p = argparse.ArgumentParser(prog="clipper process")
        p.add_argument("file")
        p.add_argument("--context")
        p.add_argument("--credit")
        p.add_argument("--style", default="action",
                       choices=["action", "comedy", "gameplay"])
        a = p.parse_args(sys.argv[2:])
        process(a.file, a.context, a.credit, a.style)
    elif cmd == "review":
        p = argparse.ArgumentParser(prog="clipper review")
        p.add_argument("file")
        a = p.parse_args(sys.argv[2:])
        review_one(a.file)
    elif cmd == "review-all":
        review_all()
    elif cmd == "ingest":
        ingest.ingest(db.connect(DB_PATH))
    elif cmd == "run":
        run()
    else:
        print("usage: python -m clipper process <file> [--style S] | review <mp4> | "
              "review-all | ingest | run")
        sys.exit(2)
