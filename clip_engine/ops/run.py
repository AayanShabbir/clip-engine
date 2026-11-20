"""stream-clipper 30-min loop: ingest -> whisper/LLM -> render -> veto post."""
import glob
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone

from clip_engine.publish import scheduler as assign
from clip_engine import config
from clip_engine.edit import render as edit
from clip_engine.edit import layout as facecam
from clip_engine.sources import twitch_clips as ingest
from clip_engine.pick import comedy as llm
from clip_engine.safety import nsfw
from clip_engine.publish import discord as post_discord
from clip_engine.safety import qa
from clip_engine import store as state
from clip_engine.pick import transcribe as tr


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def free_gb(path=None):
    path = path or config.WORK_DIR
    os.makedirs(path, exist_ok=True)
    return shutil.disk_usage(path).free / 1e9


def probe_wh(src):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", src],
        capture_output=True, text=True)
    try:
        w, h = (int(x) for x in r.stdout.strip().split(",")[:2])
        return w, h
    except ValueError:
        return None, None


def source_usable(src):
    """Drop sources that cannot fill the gameplay panel at MAX_GAME_ZOOM.

    Unreadable files (no ffprobe size) are left for later stages.
    """
    from clip_engine.edit import layout as facecam
    w, h = probe_wh(src)
    if not w or not h:
        return True
    return facecam.fills_panel(w, h)


def download_clip(url, clip_id, streamer):
    os.makedirs(config.WORK_DIR, exist_ok=True)
    if not str(url).startswith("http"):
        from clip_engine.sources import drive
        return drive.fetch_to_work(url, clip_id)
    out = os.path.join(config.WORK_DIR, f"{streamer}_{clip_id}.mp4")
    r = subprocess.run(
        ["yt-dlp", "--no-warnings", "-f",
         "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080]/bv*+ba/b",
         "--merge-output-format", "mp4", "-o", out, url],
        capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not os.path.exists(out):
        raise RuntimeError(f"yt-dlp download failed: {r.stderr[-300:]}")
    return out


def caption_frame(out, t=1.5):
    os.makedirs(config.FRAMES_DIR, exist_ok=True)
    frame = os.path.join(config.FRAMES_DIR, os.path.basename(out) + f".t{t}.png")
    subprocess.run(["ffmpeg", "-y", "-ss", str(t), "-i", out, "-frames:v", "1", frame],
                   capture_output=True)
    return frame if os.path.exists(frame) else None


def probe(out):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration,size", "-of", "csv=p=0", out],
                       capture_output=True, text=True)
    dur, size = (r.stdout.strip().split(",") + ["?", "?"])[:2]
    return dur, size


def render_today(con, now=None):
    now = now or time.time()
    n = 0
    for r in con.execute("SELECT created_at, status FROM posts"):
        # vetoed/dropped posts are not 'good clips' against the daily target
        if r[1] in ("vetoed", "dropped", "failed", "review"):
            continue
        try:
            t = datetime.fromisoformat(r[0]).timestamp()
        except (TypeError, ValueError):
            continue
        if t >= now - 86400:
            n += 1
    return n


def gta_vi_ever_seen(con):
    return con.execute(
        "SELECT 1 FROM clips WHERE category LIKE '%Grand Theft Auto VI%' LIMIT 1"
    ).fetchone() is not None


def previews_recently_made(con, now):
    """True if 3+ [PREVIEW] clips were rendered within the last 24h (render once/day)."""
    n = con.execute(
        "SELECT COUNT(*) FROM clips WHERE reason='preview' AND status='rendered'"
        " AND listed_at >= ?", (int(now) - 86400,)).fetchone()[0]
    return n >= 3


def ingest_tick(con):
    """List top-20 last-24h clips per streamer via one batched GQL pass
    (game name included — replaces yt-dlp listing + per-clip -J), filter,
    store."""
    try:
        from clip_engine.sources import twitch_discover as discover
        discover.update_watchlist()
    except Exception as e:
        print(f"[sc] discover failed: {e.__class__.__name__}: {str(e)[:150]}",
              flush=True)
    streamers = ingest.read_watchlist()
    rows = ingest.gql_clip_rows(streamers)
    listed = {s: [] for s in streamers}
    for r in rows:
        listed[r["streamer"]].append(r)
    ok, dropped = ingest.filter_basic(rows)
    state.mark_clips(con, [r for r, _ in dropped], "skip", reason="duration/24h")
    for r in state.unseen(con, ok):
        if ingest.is_gta_vi_name(r["category"]):
            r["category"] = "Grand Theft Auto VI"
            state.mark_clips(con, [r], "candidate")
        else:
            state.mark_clips(con, [r], "skip",
                             reason="category " + (r["category"] or "unknown"))
    return listed


def score_one(con, clip_row, src=None):
    """Download (unless given), NSFW gate, whisper, language/content gates,
    anchored comedy score (51d2769 prompt) -> clips.comedy. Returns
    (comedy, src); comedy None = hard-dropped (nsfw / no speech / language /
    content filter). Below-floor comedy is marked dropped but still counts
    for the tick's score distribution."""
    cid, streamer = clip_row["id"], clip_row["streamer"]
    try:
        if src is None:
            src = download_clip(clip_row["url"], cid, streamer)
        if not source_usable(src):
            con.execute("UPDATE clips SET status='dropped', "
                        "reason='source too small' WHERE id=?",
                        (cid,)); con.commit()
            print(f"[sc] {cid} dropped: source too small", flush=True)
            return None, src
        status, score, detail = nsfw.gate(src)   # opennsfw2 + vision frames gate
        print(f"[sc] {cid}: nsfw {detail}", flush=True)
        if status != "ok":
            st = "dropped" if status == "drop" else "review"
            con.execute("UPDATE clips SET status=?, reason='nsfw', "
                        "nsfw_score=? WHERE id=?", (st, score, cid))
            con.commit()
            print(f"[sc] {cid} {st}: nsfw ({detail})", flush=True)
            return None, src
        words, segs, dev, meta = tr.transcribe(src)
        print(f"[sc] {cid}: whisper device={dev}", flush=True)
        transcript = " ".join(w["word"] for w in words).strip()
        if not tr.has_speech(words, segs):
            con.execute("UPDATE clips SET status='dropped', reason='no speech' "
                        "WHERE id=?", (cid,)); con.commit()
            print(f"[sc] {cid} dropped: no speech", flush=True)
            return None, src
        if not tr.is_english(meta):
            con.execute("UPDATE clips SET status='dropped', "
                        "reason=? WHERE id=?",
                        (f"language {meta.get('language')} "
                         f"{meta.get('language_probability') or 0:.2f}", cid))
            con.commit()
            print(f"[sc] {cid} dropped: language {meta.get('language')} "
                  f"{meta.get('language_probability') or 0:.2f}", flush=True)
            return None, src
        score = ingest.comedy_score(transcript, clip_row["views"])
        if score.get("comedy") is None:
            con.execute("UPDATE clips SET status='dropped', reason='llm failed' "
                        "WHERE id=?", (cid,)); con.commit()
            print(f"[sc] {cid} dropped: comedy llm failed", flush=True)
            return None, src
        if score["slurs"] or score["sexual"] or masks_has_slur(transcript):
            con.execute("UPDATE clips SET status='dropped', reason='content filter' "
                        "WHERE id=?", (cid,)); con.commit()
            print(f"[sc] {cid} dropped: content filter", flush=True)
            return None, src
        comedy = score["comedy"]
        if comedy < config.MIN_COMEDY:
            con.execute("UPDATE clips SET comedy=?, status='dropped', "
                        f"reason='comedy {comedy:.1f} < floor "
                        f"{config.MIN_COMEDY:.0f}' WHERE id=?", (comedy, cid))
            con.commit()
            print(f"[sc] {cid}: comedy {comedy:.1f} below floor", flush=True)
            return comedy, src
        # words + trim window survive the tick boundary in a sidecar so the
        # pick phase can render without re-whispering (cleaned up with work/)
        start, end = tr.trim_window(words, clip_row["duration"] or 60.0)
        os.makedirs(config.WORK_DIR, exist_ok=True)
        with open(os.path.join(config.WORK_DIR, f"{cid}.words.json"), "w") as f:
            json.dump({"words": words, "start": start, "end": end}, f)
        con.execute("UPDATE clips SET comedy=?, status='scored' WHERE id=?",
                    (comedy, cid)); con.commit()
        print(f"[sc] {cid}: comedy {comedy:.1f}", flush=True)
        return comedy, src
    except Exception as e:
        print(f"[sc] score {cid} failed: {e.__class__.__name__}: "
              f"{str(e)[:200]}", flush=True)
        con.execute("UPDATE clips SET status='error', reason=? WHERE id=?",
                    (str(e)[:120], cid)); con.commit()
        return None, src


def _scored_words(cid, src, clip_row):
    """Words + trim window saved by score_one; falls back to a re-transcribe
    when the sidecar aged out of work/ (>1h)."""
    try:
        with open(os.path.join(config.WORK_DIR, f"{cid}.words.json")) as f:
            d = json.load(f)
        return d["words"], d["start"], d["end"]
    except (OSError, KeyError, TypeError, ValueError):
        words, segs, dev, meta = tr.transcribe(src)
        start, end = tr.trim_window(words, clip_row["duration"] or 60.0)
        return words, start, end


def render_one(con, clip_row, accounts, src=None):
    """Gameplay/face gates -> hook -> render -> final QA gate (one retry with
    the obvious fix — a recomputed face box — when a panel failed) ->
    Discord log + queue row. Returns True if queued for Buffer."""
    cid, streamer = clip_row["id"], clip_row["streamer"]
    try:
        # one-writer transition: only a scored clip may render, so a
        # concurrent transient unit can never double-render
        cur = con.execute("UPDATE clips SET status='processing',"
                          " processing_at=? WHERE id=? AND status='scored'",
                          (time.time(), cid))
        con.commit()
        if cur.rowcount != 1:
            return False
        comedy = (con.execute("SELECT comedy FROM clips WHERE id=?",
                              (cid,)).fetchone()[0] or 0.0)
        if con.execute("SELECT 1 FROM posts WHERE clip_id=?",
                       (cid,)).fetchone():
            con.execute("UPDATE clips SET status='dropped', reason='already "
                        "posted' WHERE id=?", (cid,)); con.commit()
            print(f"[sc] {cid} dropped: already has a posts row", flush=True)
            return False
        if comedy < config.MIN_COMEDY:
            con.execute("UPDATE clips SET status='dropped', "
                        f"reason='comedy {comedy:.1f} < floor "
                        f"{config.MIN_COMEDY:.0f}' WHERE id=?", (cid,))
            con.commit()
            print(f"[sc] {cid} dropped: comedy {comedy:.1f}", flush=True)
            return False
        if src is None or not os.path.exists(src):
            src = download_clip(clip_row["url"], cid, streamer)
        words, start, end = _scored_words(cid, src, clip_row)
        # v3 moment gate: real gameplay only, no menus/loading screens.
        # A burned-in streamer caption overlay in a fixed top/bottom band is
        # cropped out of the gameplay source when the remainder still fills
        # the panel at MAX_GAME_ZOOM; otherwise the clip is dropped.
        moment = qa.moment_gate(src)
        gameplay, captions_overlay = moment[0], moment[1]
        caption_band = moment[2] if len(moment) > 2 else None
        if not gameplay:
            con.execute("UPDATE clips SET status='dropped', "
                        "reason='not live gameplay (menu/loading)' WHERE id=?",
                        (cid,)); con.commit()
            print(f"[sc] {cid} dropped: not live gameplay", flush=True)
            return False
        overlay_band = None
        if captions_overlay:
            band = (caption_band or "").lower()
            sw, sh = probe_wh(src)
            if band in ("top", "bottom") and sw and sh \
                    and facecam.fills_panel(sw, sh, overlay_band=band):
                overlay_band = band
                print(f"[sc] {cid}: crop streamer caption overlay band={band}",
                      flush=True)
            else:
                con.execute("UPDATE clips SET status='dropped', "
                            "reason='streamer caption overlay' WHERE id=?",
                            (cid,)); con.commit()
                print(f"[sc] {cid} dropped: streamer caption overlay", flush=True)
                return False
        # v3 face gate: no confident headshot -> not posted (no full-frame)
        box = facecam.require_face(streamer, src)
        if not box:
            con.execute("UPDATE clips SET status='dropped', "
                        "reason='no confident face' WHERE id=?",
                        (cid,)); con.commit()
            print(f"[sc] {cid} dropped: no confident face", flush=True)
            return False
        transcript = " ".join(w["word"] for w in words).strip()
        payload = llm.hook_for(transcript, streamer=streamer)
        hook = payload["hook"]
        if not hook:
            con.execute("UPDATE clips SET status='dropped', "
                        "reason='no unique hook' WHERE id=?",
                        (cid,)); con.commit()
            print(f"[sc] {cid} dropped: no unique hook", flush=True)
            return False
        from clip_engine.edit import captions as capmod
        os.makedirs(config.WORK_DIR, exist_ok=True)
        probe_png = os.path.join(config.WORK_DIR, f"{cid}.hookfit.png")
        if capmod.hook_png(hook, probe_png) is None:
            con.execute("UPDATE clips SET status='dropped', "
                        "reason='hook does not fit' WHERE id=?",
                        (cid,)); con.commit()
            print(f"[sc] {cid} dropped: hook does not fit", flush=True)
            return False
        out = os.path.join(config.CLIPS_DIR, f"{streamer}_{cid}.mp4")
        os.makedirs(config.CLIPS_DIR, exist_ok=True)
        edit.render(src, out, start, end, words, "split", box, streamer,
                    hook=hook, credit=f"twitch.tv/{streamer}",
                    overlay_band=overlay_band)
        track = ""
        try:
            track = open(out + ".music.txt").read().strip()
        except OSError:
            pass
        dur, size = probe(out)
        try:
            ok_probe = float(dur) > 0
        except ValueError:
            ok_probe = False
        if not ok_probe:
            if os.path.exists(out):
                os.remove(out)
            raise RuntimeError(f"ffprobe cannot read rendered output (dur={dur!r})")
        caption_frame(out, t=min(1.5, (end - start) / 2))
        # v3 final QA gate: FAIL = retry once with the obvious fix, then drop
        passed, letters, verdict = qa.gate(out)
        if not passed:
            # the model's reason in words, for the overseer log
            print(f"[sc] {cid} qa FAIL {''.join(letters)}: {verdict}",
                  flush=True)
            if {"a", "d"} & set(letters):   # face/gameplay panel: stale box
                try:
                    box2 = facecam.facecam_box(streamer, src, force=True)
                    if box2 and facecam.validate_box(box2, src):
                        print(f"[sc] {cid}: qa retry with recomputed face box",
                              flush=True)
                        edit.render(src, out, start, end, words, "split", box2,
                                    streamer, hook=hook,
                                    credit=f"twitch.tv/{streamer}",
                                    overlay_band=overlay_band)
                        passed, letters, verdict = qa.gate(out)
                except edit.NoGameplay:
                    con.execute("UPDATE clips SET status='dropped', "
                                "reason='no gameplay' WHERE id=?",
                                (cid,)); con.commit()
                    print(f"[sc] {cid} dropped: no gameplay (qa retry)", flush=True)
                    return False
                except Exception as e:
                    print(f"[sc] {cid}: qa retry failed: "
                          f"{e.__class__.__name__}", flush=True)
        views = clip_row["views"] or 0
        text = (f"{hook} 🎥 twitch.tv/{streamer} "
                f"#gta6 #gta #twitch #{streamer.lower()} #fyp")
        sidecar = {"clip_id": cid, "streamer": streamer, "title": clip_row["title"],
                   "views": views, "comedy": comedy, "hook": hook, "text": text,
                   "layout": "split", "start": start, "end": end,
                   "credit": f"twitch.tv/{streamer}", "music": track,
                   "qa": verdict, "qa_letters": letters,
                   "candidates": payload["candidates"], "style": "v3"}
        with open(out + ".json", "w") as f:
            json.dump(sidecar, f, indent=1)
        for t in (1, 5):    # v3 frames for the owner's check
            caption_frame(out, t=t)
        if not passed:
            con.execute("UPDATE clips SET status='dropped', reason=? WHERE id=?",
                        (f"qa FAIL {''.join(letters)}: {verdict[:90]}", cid))
            con.commit()
            print(f"[sc] {cid} dropped: qa FAIL {''.join(letters)} "
                  f"after retry", flush=True)
            return False
        idx, ch = assign.pick(con, accounts)
        # NO VETO: checks passed -> straight to the queue (no 45-min wait);
        # queue posts to Buffer then edits this message into the [POSTED] log
        if idx is not None:
            content = f"[STREAM] {hook} | {streamer} | {views} views | account {idx + 1}"
        else:
            # account capped/spacing: still post for approval, but never queue
            content = f"[STREAM] {hook} | {streamer} | {views} views | review"
        row = {"clip_id": cid, "path": out, "streamer": streamer,
               "views": views, "comedy": comedy, "hook": hook,
               "text": text, "layout": "split",
               "start": start, "end": end}
        if idx is not None:
            assign.write_row(con, row, ch["id"], idx, status="ready")
        else:
            assign.write_row(con, row, None, None, status="review")
        if os.environ.get("CLIP_ENGINE_SHADOW") == "1" or os.environ.get("PUBLISH_DRYRUN") == "1":
            print(f"[sc] SHADOW skip discord: {content}", flush=True)
            status, mid = 201, "shadow"
        else:
            try:
                status, mid = post_discord.post_for_review(out, content)
            except Exception as e:
                print(f"[sc] {cid}: discord log failed {e.__class__.__name__}",
                      flush=True)
                status, mid = 0, None
        if mid:
            con.execute(
                "UPDATE posts SET discord_message_id=? WHERE clip_id=?", (mid, cid))
            con.commit()
        if mid and status not in (200, 201):
            print(f"[sc] {cid}: discord post HTTP {status} (row still queued)",
                  flush=True)
        con.execute("UPDATE clips SET status='rendered' WHERE id=?", (cid,))
        con.commit()
        print(f"[sc] rendered {cid} ({streamer}, {views} views, comedy {comedy:.1f}, "
              f"split, {start:.1f}-{end:.1f}s) -> HTTP {status}", flush=True)
        return True
    except edit.NoGameplay:
        con.execute("UPDATE clips SET status='dropped', "
                    "reason='no gameplay' WHERE id=?",
                    (cid,)); con.commit()
        print(f"[sc] {cid} dropped: no gameplay", flush=True)
        return False
    except Exception as e:
        print(f"[sc] render {cid} failed: {e.__class__.__name__}: "
              f"{str(e)[:200]}", flush=True)
        con.execute("UPDATE clips SET status='error', reason=? WHERE id=?",
                    (str(e)[:120], cid)); con.commit()
        return False


def process_one(con, clip_row, accounts, src=None):
    """One clip end to end (live spikes, transient runs, tests): score, then
    render if the floor holds. Deletes the source afterwards."""
    try:
        comedy, src = score_one(con, clip_row, src=src)
        if comedy is None:
            return False
        return render_one(con, clip_row, accounts, src=src)
    finally:
        if src and os.path.exists(src):
            os.remove(src)   # keep disk: source download is deleted after render


def masks_has_slur(text):
    from clip_engine.safety import masks
    return masks.has_slur(text)


def preview_fallback(con, accounts):
    """STOP/ESCALATE path: no GTA VI clips yet — render 3 [PREVIEW] clips from
    best non-GTA-VI clips, posted to Discord but never queued to Buffer."""
    rows = con.execute(
        "SELECT * FROM clips WHERE status='skip' AND reason LIKE 'category%' "
        "ORDER BY views DESC LIMIT 3").fetchall()
    made = 0
    for clip_row in rows:
        src = None
        try:
            src = download_clip(clip_row["url"], clip_row["id"], clip_row["streamer"])
            words, segs, dev, meta = tr.transcribe(src)
            if not tr.has_speech(words, segs) or not tr.is_english(meta):
                continue
            start, end = tr.trim_window(words, clip_row["duration"] or 60.0)
            box = facecam.facecam_box(clip_row["streamer"], src)
            if box and not facecam.validate_box(box, src):
                box = None
            layout = "split" if box else "full"
            hook = edit.hook_for(" ".join(w["word"] for w in words))
            out = os.path.join(config.CLIPS_DIR,
                               f"preview_{clip_row['streamer']}_{clip_row['id']}.mp4")
            st, _, detail = nsfw.gate(src)
            if st != "ok":
                print(f"[sc] preview nsfw skip {clip_row['id']}: {detail}", flush=True)
                continue
            edit.render(src, out, start, end, words, layout, box,
                        clip_row["streamer"], hook=hook,
                        credit=f"twitch.tv/{clip_row['streamer']}")
            passed, letters, verdict = qa.gate(out)
            if not passed:
                print(f"[sc] preview qa FAIL {clip_row['id']}: {verdict}", flush=True)
                continue
            caption_frame(out, t=1.5)
            post_discord.post_for_review(
                out, f"[PREVIEW] {hook} | {clip_row['streamer']} | "
                     f"{clip_row['views']} views | NOT queued (no GTA VI clips yet)")
            con.execute("UPDATE clips SET status='rendered', reason='preview' "
                        "WHERE id=?", (clip_row["id"],))
            con.commit()
            made += 1
        except Exception as e:
            print(f"[sc] preview failed: {e.__class__.__name__}: {str(e)[:200]}",
                  flush=True)
        finally:
            if src and os.path.exists(src):
                os.remove(src)
    return made


def cleanup(con):
    # rendered clips older than 7 days + stale work files
    cutoff = time.time() - config.KEEP_RENDERED_DAYS * 86400
    keep = set()
    for (path,) in con.execute(
            "SELECT path FROM posts WHERE status NOT IN "
            "('sent','vetoed','dropped','failed') AND path IS NOT NULL"):
        keep.add(os.path.abspath(path))
    for p in glob.glob(os.path.join(config.CLIPS_DIR, "*.mp4")):
        if os.path.getmtime(p) < cutoff and os.path.abspath(p) not in keep:
            os.remove(p)
            print(f"[sc] cleanup: removed old clip {os.path.basename(p)}", flush=True)
    for p in glob.glob(os.path.join(config.WORK_DIR, "*")):
        if os.path.isdir(p):
            continue                  # work/live etc. are the watcher's dirs
        if os.path.getmtime(p) < time.time() - 3600:
            os.remove(p)


def over_target(con):
    """Day's target of rendered good clips already met."""
    return render_today(con) >= config.DAILY_TARGET


def rel_rank(row):
    """Relative pick key, best first: (comedy, chat-spike strength, views).
    Spike tokens are the confirmed laugh signal; views are the fallback."""
    try:
        spike = json.loads(row["spike"]).get("tokens", 0) if row["spike"] else 0
    except (ValueError, TypeError):
        spike = 0
    return (row["comedy"] or 0.0, spike or 0, row["views"] or 0)


def slots_needed(con, accounts, now=None):
    """How many good clips to render now: keep the next SLOTS_PER_ACCOUNT
    posting slots of every account filled (upcoming = rows rendered/queued
    within the 24h cap window), never above the account's daily cap."""
    now = now if now is not None else time.time()
    need = 0
    for ch in accounts:
        cap = ch.get("cap_per_day", config.DAILY_CAP_PER_ACCOUNT)
        upcoming = 0
        posted_today = 0
        for r in con.execute(
                "SELECT status, created_at FROM posts WHERE channel_id=?",
                (ch["id"],)):
            if r["status"] not in ("pending_veto", "ready", "hosted",
                                   "buffered", "sent"):
                continue
            try:
                t = datetime.fromisoformat(r["created_at"]).timestamp()
            except (TypeError, ValueError):
                t = now
            if t >= now - 86400:
                posted_today += 1
                if r["status"] != "sent":
                    upcoming += 1      # still waiting to be sent by Buffer
        # render to fill the free upcoming slots, never past the daily cap
        need += max(0, min(config.SLOTS_PER_ACCOUNT, cap - posted_today)
                    - upcoming)
    return need


def tick(process_limit=None):
    con = state.connect()
    accounts = assign.load_accounts()
    if free_gb() < config.MIN_FREE_GB:
        print(f"[sc] disk {free_gb():.0f}GB < {config.MIN_FREE_GB}GB; cleaning only",
              flush=True)
        cleanup(con)
        return
    counts = ingest_tick(con)
    state.reset_stale_claims(con)
    cands = con.execute(
        "SELECT * FROM clips WHERE status IN ('candidate','scored')").fetchall()
    ranked = ingest.rank_candidates(cands, set(ingest.read_watchlist()))
    print(f"[sc] tick: {len(counts)} streamers listed, "
          f"{sum(len(v) for v in counts.values())} clips in 24h, "
          f"{len(cands)} candidates (scoring all, cap {config.SCORE_PER_TICK}/tick)",
          flush=True)
    if not ranked and not gta_vi_ever_seen(con) and not previews_recently_made(con, time.time()):
        made = preview_fallback(con, accounts)
        if made:
            print(f"[sc] ESCALATE: no GTA VI clips yet; made {made} [PREVIEW] clips",
                  flush=True)
    # scoring phase: whisper + the anchored comedy prompt on every candidate
    srcs = {}                     # clip_id -> downloaded source this tick
    vals = []                     # comedy scores seen this tick
    for clip_row in ranked:
        if len(srcs) >= config.SCORE_PER_TICK:
            break
        if clip_row["status"] == "scored":
            if clip_row["comedy"] is not None:
                vals.append(clip_row["comedy"])
            continue
        if clip_row["listed_at"] and state.live_overlap(
                con, clip_row["streamer"], clip_row["listed_at"]):
            # never post the same moment twice: a live clip already covers it
            con.execute("UPDATE clips SET status='skip',"
                        " reason='overlaps live clip' WHERE id=?",
                        (clip_row["id"],))
            con.commit()
            print(f"[sc] {clip_row['id']}: overlaps a live clip, skipping",
                  flush=True)
            continue
        if not state.claim(con, clip_row["id"]):
            print(f"[sc] {clip_row['id']}: already claimed, skipping", flush=True)
            continue
        comedy, src = score_one(con, clip_row)
        if src:
            srcs[clip_row["id"]] = src
        if comedy is not None:
            vals.append(comedy)
    # overseer log: the tick's score distribution
    if vals:
        v = sorted(vals)
        p90 = v[min(len(v) - 1, int(0.9 * (len(v) - 1)))]
        print(f"[sc] comedy distribution: n={len(v)} min={v[0]:.1f} "
              f"median={statistics.median(v):.1f} p90={p90:.1f} "
              f"(floor {config.MIN_COMEDY:.0f})", flush=True)
    # relative pick: render the top-ranked scored clips (comedy, spike, views)
    # until each account's next 2 posting slots are filled
    need = slots_needed(con, accounts)
    if process_limit is not None:
        need = min(need, process_limit)
    picked = [r for r in (dict(x) for x in con.execute(
        "SELECT * FROM clips WHERE status='scored'").fetchall())
        if (r["comedy"] or 0) >= config.MIN_COMEDY]
    picked.sort(key=rel_rank, reverse=True)
    if over_target(con):
        need = 0
        print("[sc] daily target met", flush=True)
    print(f"[sc] relative pick: {len(picked)} scored >= floor "
          f"{config.MIN_COMEDY:.0f}, {need} posting slots to fill", flush=True)
    done = 0
    for clip_row in picked:
        if done >= need:
            break
        if render_one(con, clip_row, accounts, src=srcs.get(clip_row["id"])):
            done += 1
    for p in srcs.values():       # sources do not survive the tick
        if os.path.exists(p):
            os.remove(p)
    cleanup(con)
    con.close()


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("once", "--once"):
        n = int(sys.argv[2]) if len(sys.argv) > 2 else config.RENDER_PER_TICK
        tick(process_limit=n)
        return
    print("[sc] stream-clipper loop started", flush=True)
    while True:
        try:
            tick()
        except Exception as e:
            print(f"[sc] tick failed: {e.__class__.__name__}: {str(e)[:300]}",
                  flush=True)
        time.sleep(1800)


if __name__ == "__main__":
    main()
