"""Live chat-spike watcher: anonymous Twitch IRC -> ring buffer -> spike clips.

sc-live.service (Restart=always): every 5 min refresh the target list (top EN
GTA VI streams >= 3000 viewers, watchlist/campaign streamers first, cap 20
channels). One anonymous IRC connection (justinfan<rand>, read-only) reads
every watched channel; per-channel 10 s buckets track message rate and
laugh/hype tokens. A spike = token rate >= 4x that channel's rolling 10-min
median AND >= 8 tokens in 10 s; 3-min cooldown per channel. Every watched
channel records the live HLS (1080p60 / 1080p / best) into 10-second MPEG-TS
segments in a ring that keeps the last 90 s; if more than 8 channels would
record at once only the highest-viewer 8 do; CPU load + disk + ring size are
logged each refresh. On a spike the window [spike-25 s, spike+8 s] is concat'd
from the ring and pushed through the same pipeline as a viewer clip (whisper,
English check, comedy >= bar, NSFW gate, hook, render, queue) with
source='live' and the spike stats recorded in the clips table.
"""
import glob
import json
import os
import queue as _queue
import random
import re
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time

from clip_engine import config
from clip_engine.sources import twitch_discover as discover
from clip_engine.sources import twitch_clips as ingest
from clip_engine import store as state

IRC_HOST, IRC_PORT = "irc.chat.twitch.tv", 6667
SEG_LEN = 10
RING_KEEP = 90
CUT_BEFORE, CUT_AFTER = 25, 8
RECORD_MAX = 8
TARGET_CAP = 20
SPIKE_MULT, SPIKE_MIN_TOKENS, COOLDOWN = 4, 8, 180
REFRESH_SEC = 300
HEARTBEAT = os.path.join(config.WORK_DIR, "live", "lastmsg")

# lulw/kekw/omegalul/icant/kekl (longer forms first), lmao/lmfao, bro, bare W,
# "no way", and the two emotes-as-emoji
LAUGH_RE = re.compile(
    r"\b(?:lulw|kekw|omegalul|icant|kekl|lmao|lmfao|no way|bro|lul|w)\b|💀|😭",
    re.I)
LINE_RE = re.compile(r":([^ !]+)![^ ]+ PRIVMSG ([^ :]+) :(.*)")


def count_tokens(text):
    return len(LAUGH_RE.findall(text or ""))


def parse_line(line):
    """('#channel', 'text') for PRIVMSG lines, else None (PING handled by caller)."""
    m = LINE_RE.match(line.strip())
    return (m.group(2)[1:], m.group(3)) if m else None


def join_msg(logins):
    """One JOIN line; Twitch accepts comma-separated channels."""
    return "JOIN " + ",".join("#" + l for l in logins) + "\r\n"


class Channel:
    """Per-channel chat stats: message + token rate over 10 s buckets."""

    def __init__(self, login, viewers=0):
        self.login = login
        self.viewers = viewers
        self.msgs = []            # [(ts, token_count)]
        self.cooldown_until = 0

    def add(self, now, text):
        self.msgs.append((now, count_tokens(text)))

    def prune(self, now, span=600):
        cut = now - span - 10
        i = 0
        while i < len(self.msgs) and self.msgs[i][0] < cut:
            i += 1
        if i:
            self.msgs = self.msgs[i:]

    def tokens_10s(self, now):
        return sum(t for ts, t in self.msgs if ts >= now - 10)

    def msgs_10s(self, now):
        return sum(1 for ts, _ in self.msgs if ts >= now - 10)

    def buckets_10s(self, now, span=600):
        """Token count per 10 s bucket across the last `span` (empty = 0)."""
        out = []
        for b in range(int((now - span) // 10), int(now // 10) + 1):
            lo, hi = b * 10, b * 10 + 10
            out.append(sum(t for ts, t in self.msgs if lo <= ts < hi))
        return out


def is_spike(ch, now, mult=SPIKE_MULT, min_tokens=SPIKE_MIN_TOKENS):
    if now < ch.cooldown_until:
        return False
    cur = ch.tokens_10s(now)
    if cur < min_tokens:
        return False
    return cur >= mult * statistics.median(ch.buckets_10s(now))


def _on_chat(channels, spike_q, name, now, text):
    """Chat callback: store the message, fire a spike event (with stats +
    cooldown) into the worker queue."""
    ch = channels.get(name)
    if ch is None:
        return
    ch.add(now, text)
    if is_spike(ch, now):
        stats = json.dumps({"tokens": ch.tokens_10s(now),
                            "median": statistics.median(ch.buckets_10s(now)),
                            "msgs": ch.msgs_10s(now)})
        ch.cooldown_until = now + COOLDOWN
        print(f"[sc-live] SPIKE {name}: {stats}", flush=True)
        spike_q.put((ch, now, stats))


class Chat(threading.Thread):
    """Anonymous read-only IRC reader for all watched channels (auto-reconnect)."""

    daemon = True

    def __init__(self, on_msg, host=IRC_HOST, port=IRC_PORT, nick=None):
        super().__init__()
        self.on_msg = on_msg
        self.host, self.port = host, port
        self.nick = nick or "justinfan%d" % random.randint(10000, 99999)
        self.logins = []
        self.sock = None
        self.lock = threading.Lock()

    def set_logins(self, logins):
        with self.lock:
            new = [l for l in logins if l not in self.logins]
            self.logins = list(logins)
        if new and self.sock:
            try:
                self.sock.sendall(join_msg(new).encode())
            except OSError:
                pass                      # reconnect loop re-joins everything

    def run(self):
        while True:
            try:
                self._run()
            except OSError as e:
                print(f"[sc-live] irc {e.__class__.__name__}; reconnect 5s",
                      flush=True)
            self.sock = None
            time.sleep(5)

    def _run(self):
        s = socket.create_connection((self.host, self.port), timeout=30)
        s.settimeout(180)
        self.sock = s
        s.sendall(f"NICK {self.nick}\n".encode())
        with self.lock:
            want = list(self.logins)
        if want:
            s.sendall(join_msg(want).encode())
        buf = b""
        while True:
            data = s.recv(4096)
            if not data:
                return
            buf += data
            while b"\r\n" in buf:
                line, buf = buf.split(b"\r\n", 1)
                line = line.decode("utf-8", "replace")
                if line.startswith("PING"):
                    s.sendall(("PONG " + line.split(":", 1)[-1] + "\n").encode())
                    continue
                got = parse_line(line)
                if got:
                    name, text = got
                    now = time.time()
                    try:
                        with open(HEARTBEAT, "w") as f:
                            f.write(str(now))
                    except OSError:
                        pass
                    self.on_msg(name, now, text)


# ---- ring buffer -----------------------------------------------------------

def seg_dir(login):
    return os.path.join(config.WORK_DIR, "live", login)


def recorder_cmds(login):
    """[downloader, ffmpeg segmenter] writing 10 s .ts segments (strftime names)."""
    seg = os.path.join(seg_dir(login), "seg_%Y%m%d_%H%M%S.ts")
    ffmpeg = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
              "-c", "copy", "-f", "segment", "-segment_time", str(SEG_LEN),
              "-reset_timestamps", "1", "-strftime", "1", seg]
    return [["/home/zapitking/code/gta-clipper/.venv/bin/python", "-m",
             "streamlink_cli", "--stdout", f"twitch.tv/{login}",
             "1080p60,1080p,best"], ffmpeg]


class Recorder:
    def __init__(self, login):
        self.login = login
        self.p1 = self.p2 = None

    def start(self):
        os.makedirs(seg_dir(self.login), exist_ok=True)
        dl, enc = recorder_cmds(self.login)
        self.p1 = subprocess.Popen(dl, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
        self.p2 = subprocess.Popen(enc, stdin=self.p1.stdout,
                                   stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.p1.stdout.close()            # ffmpeg owns the pipe now

    def stop(self):
        for p in (self.p2, self.p1):
            if p and p.poll() is None:
                p.terminate()

    def alive(self):
        return bool(self.p1 and self.p2
                    and self.p1.poll() is None and self.p2.poll() is None)


def seg_epoch(name):
    try:
        return time.mktime(time.strptime(name[4:-3], "%Y%m%d_%H%M%S"))
    except ValueError:
        return None


def ring_segments(login):
    out = []
    for p in glob.glob(os.path.join(seg_dir(login), "seg_*.ts")):
        t = seg_epoch(os.path.basename(p))
        if t:
            out.append((t, p))
    return sorted(out)


def prune_all_rings(now=None, keep=RING_KEEP):
    """Prune every login dir under WORK_DIR/live, even if GQL is down."""
    root = os.path.join(config.WORK_DIR, "live")
    if not os.path.isdir(root):
        return 0
    n = 0
    for name in os.listdir(root):
        if os.path.isdir(os.path.join(root, name)):
            n += prune_ring(name, now=now, keep=keep)
    return n


def prune_ring(login, now=None, keep=RING_KEEP):
    """Delete ring segments older than `keep` seconds."""
    now = now if now is not None else time.time()
    removed = 0
    for t, p in ring_segments(login):
        if t + SEG_LEN + keep < now:
            os.remove(p)
            removed += 1
    return removed


def window_segments(login, spike_ts, before=CUT_BEFORE, after=CUT_AFTER):
    """Ring segments overlapping [spike-before, spike+after], chronological."""
    lo, hi = spike_ts - before, spike_ts + after
    return [p for t, p in ring_segments(login) if t <= hi and t + SEG_LEN > lo]


def cut_window(login, spike_ts, out, before=CUT_BEFORE, after=CUT_AFTER):
    """ffmpeg concat of the ring segments covering the spike window."""
    segs = window_segments(login, spike_ts, before, after)
    if not segs:
        raise RuntimeError("no ring segments cover the spike window")
    lst = out + ".list.txt"
    with open(lst, "w") as f:
        f.writelines(f"file '{s}'\n" for s in segs)
    try:
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat",
                            "-safe", "0", "-i", lst, "-c", "copy",
                            "-movflags", "+faststart", out],
                           capture_output=True, text=True)
    finally:
        os.remove(lst)
    if r.returncode != 0 or not os.path.exists(out):
        raise RuntimeError(f"ring concat failed: {r.stderr[-300:]}")


def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


# ---- targets + spike clip pipeline ----------------------------------------

def excluded():
    p = os.path.join(os.path.dirname(config.WATCHLIST), "exclude.txt")
    if os.path.exists(p):
        return {l.strip().lower() for l in open(p)
                if l.strip() and not l.startswith("#")}
    return set()


def targets(cap=TARGET_CAP):
    """Top EN GTA VI streams >= 3000 viewers; watchlist (campaign) order
    first, then the rest by viewers; cap 20 channels."""
    order = {l.lower(): i for i, l in enumerate(ingest.read_watchlist())}
    excl = excluded()
    elig = [s for s in discover.eligible(discover.gql_streams())
            if s["login"].lower() not in excl]
    elig.sort(key=lambda s: (order.get(s["login"].lower(), 10 ** 9),
                             -s["viewers"]))
    return elig[:cap]


def handle_spike(con, ch, spike_ts, stats, viewer_overlap=None):
    """Wait out the +8 s tail, cut the window, run the normal clip pipeline."""
    from clip_engine.publish import scheduler as assign
    from clip_engine.ops import run
    if viewer_overlap is None:
        viewer_overlap = state.viewer_overlap
    cid = f"live_{ch.login}_{int(spike_ts)}"
    if viewer_overlap(con, ch.login, int(spike_ts)):
        state.mark_clips(con, [{
            "id": cid, "streamer": ch.login,
            "title": "chat spike (viewer clip overlap)",
            "url": f"https://twitch.tv/{ch.login}", "views": ch.viewers,
            "listed_at": int(spike_ts), "category": "Grand Theft Auto VI",
            "source": "live", "spike": stats}],
            "skip", reason="overlaps viewer clip")
        return None
    if not ring_segments(ch.login):
        # only the top-8 viewer channels are recorded; a spike on a chat-only
        # channel has no material — skip cleanly instead of erroring
        state.mark_clips(con, [{
            "id": cid, "streamer": ch.login, "title": "chat spike",
            "url": f"https://twitch.tv/{ch.login}", "views": ch.viewers,
            "listed_at": int(spike_ts), "category": "Grand Theft Auto VI",
            "source": "live", "spike": stats}],
            "skip", reason="channel not recorded (top-8 only)")
        return None
    time.sleep(max(0.0, spike_ts + CUT_AFTER - time.time()))
    out = os.path.join(config.WORK_DIR, "live", f"cut_{cid}.mp4")
    try:
        cut_window(ch.login, spike_ts, out)
    except RuntimeError as e:
        state.mark_clips(con, [{
            "id": cid, "streamer": ch.login, "title": "chat spike",
            "url": f"https://twitch.tv/{ch.login}", "views": ch.viewers,
            "listed_at": int(spike_ts), "category": "Grand Theft Auto VI",
            "source": "live", "spike": stats}], "error", reason=str(e)[:100])
        print(f"[sc-live] {cid}: {e}", flush=True)
        return None
    row = {"id": cid, "streamer": ch.login,
           "title": f"live chat spike {stats}",
           "url": f"https://twitch.tv/{ch.login}", "views": ch.viewers,
           "duration": duration(out), "listed_at": int(spike_ts),
           "category": "Grand Theft Auto VI", "source": "live",
           "spike": stats}
    state.mark_clips(con, [row], "candidate")
    print(f"[sc-live] {cid}: window cut ({row['duration']:.1f}s); pipeline",
          flush=True)
    if not run.source_usable(out):
        state.mark_clips(con, [row], "dropped", reason="source too small")
        print(f"[sc-live] {cid}: dropped source too small before whisper",
              flush=True)
        try:
            os.remove(out)
        except OSError:
            pass
        return None
    return run.process_one(con, row, assign.load_accounts(), src=out)


def spike_worker(spike_q):
    while True:
        ch, ts, stats = spike_q.get()
        con = state.connect()
        try:
            handle_spike(con, ch, ts, stats)
        except Exception as e:
            print(f"[sc-live] spike {ch.login} failed: "
                  f"{e.__class__.__name__}: {str(e)[:200]}", flush=True)
        finally:
            con.close()


def _ring_mb():
    total = 0
    for p in glob.glob(os.path.join(config.WORK_DIR, "live", "*", "seg_*.ts")):
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return total / 1e6


def tick(chat, recs, channels):
    """Refresh targets, join chats, reconcile recorders, prune rings, report."""
    tgs = targets()
    print("[sc-live] targets: " + ", ".join(
        f"{t['login']}({t['viewers']})" for t in tgs), flush=True)
    for t in tgs:
        ch = channels.get(t["login"])
        if ch is None:
            channels[t["login"]] = Channel(t["login"], t["viewers"])
        else:
            ch.viewers = t["viewers"]
    chat.set_logins([t["login"] for t in tgs])
    rec_want = [t["login"] for t in sorted(tgs, key=lambda s: -s["viewers"])
                [:RECORD_MAX]]
    for login in list(recs):
        if login not in rec_want or not recs[login].alive():
            recs[login].stop()
            del recs[login]
            prune_ring(login)
    for login in rec_want:
        if login not in recs:
            r = Recorder(login)
            try:
                r.start()
                recs[login] = r
            except OSError as e:
                print(f"[sc-live] recorder {login} failed: "
                      f"{e.__class__.__name__}", flush=True)
    for login in recs:
        prune_ring(login)
    print(f"[sc-live] rec={len(recs)}/{RECORD_MAX} "
          f"load={os.getloadavg()[0]:.2f} "
          f"disk_free={shutil.disk_usage(config.WORK_DIR).free / 1e9:.0f}GB "
          f"ring={_ring_mb():.0f}MB", flush=True)
    return tgs


def main():
    os.makedirs(os.path.join(config.WORK_DIR, "live"), exist_ok=True)
    spike_q = _queue.Queue()
    channels = {}
    chat = Chat(on_msg=lambda name, now, text:
                _on_chat(channels, spike_q, name, now, text))
    chat.start()
    threading.Thread(target=spike_worker, args=(spike_q,), daemon=True).start()
    recs = {}
    print("[sc-live] live watcher started", flush=True)
    while True:
        try:
            prune_all_rings()
        except Exception as e:
            print(f"[sc-live] prune failed: {e.__class__.__name__}: {str(e)[:200]}",
                  flush=True)
        try:
            from clip_engine.ops import run as scrun
            if scrun.free_gb(config.WORK_DIR) < config.MIN_FREE_GB:
                for login in list(recs):
                    recs[login].stop()
                    del recs[login]
                print("[sc-live] disk low on WORK_DIR; recorders stopped",
                      flush=True)
        except Exception as e:
            print(f"[sc-live] disk check failed: {e.__class__.__name__}",
                  flush=True)
        try:
            tick(chat, recs, channels)
        except Exception as e:
            print(f"[sc-live] tick failed: {e.__class__.__name__}: {str(e)[:200]}",
                  flush=True)
        time.sleep(REFRESH_SEC)


if __name__ == "__main__":
    main()
