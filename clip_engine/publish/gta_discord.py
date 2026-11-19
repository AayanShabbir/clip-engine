import json, os, subprocess, time, urllib.request, uuid

API = "https://discord.com/api/v10"
SIZE_LIMIT = 9_500_000


def _env(name):
    v = os.environ.get(name)
    if not v:
        raise RuntimeError(f"missing env {name}")
    return v


def make_preview(mp4, out):
    for crf in (28, 32):
        subprocess.run(["ffmpeg", "-y", "-i", mp4, "-vf", "scale=720:1280",
                        "-c:v", "libx264", "-crf", str(crf), "-preset", "fast",
                        "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out],
                       check=True, capture_output=True)
        if os.path.getsize(out) <= SIZE_LIMIT:
            break
    return out


def _request(req):
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def post_for_review(mp4, sidecar):
    with open(sidecar) as f:
        meta = json.load(f)
    channel = _env("DISCORD_APPROVAL_CHANNEL")
    token = _env("DISCORD_BOT_TOKEN")
    base = f"{API}/channels/{channel}"
    preview = mp4 + ".preview.mp4"
    make_preview(mp4, preview)
    content = (f"[{meta['style'].upper()}] {meta['hook']} | "
               f"{os.path.basename(meta['source'])} | "
               f"{meta['start']:.0f}-{meta['end']:.0f}s | clip id {meta.get('clip_id')}")
    boundary = uuid.uuid4().hex
    pre = (f"--{boundary}\r\n"
           f"Content-Disposition: form-data; name=\"payload_json\"\r\n\r\n"
           f"{json.dumps({'content': content})}\r\n"
           f"--{boundary}\r\n"
           f"Content-Disposition: form-data; name=\"files[0]\"; "
           f"filename=\"{os.path.basename(preview)}\"\r\n"
           f"Content-Type: video/mp4\r\n\r\n")
    with open(preview, "rb") as f:
        body = pre.encode() + f.read() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(base + "/messages", data=body, headers={
        "Authorization": "Bot " + token,
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "User-Agent": "gta-clipper/1.0"})
    status, resp = _request(req)
    print(f"[clipper] discord POST /channels/{channel}/messages -> HTTP {status}",
          flush=True)
    mid = None
    if status in (200, 201):
        mid = json.loads(resp)["id"]
        for emoji in ("%E2%9C%85", "%E2%9D%8C"):
            req2 = urllib.request.Request(
                f"{base}/messages/{mid}/reactions/{emoji}/@me", method="PUT",
                headers={"Authorization": "Bot " + token, "User-Agent": "gta-clipper/1.0"})
            s2, _ = _request(req2)
            if s2 == 429:
                time.sleep(1.5)
                s2, _ = _request(req2)
            print(f"[clipper] reaction -> HTTP {s2}", flush=True)
            time.sleep(0.6)
    os.remove(preview)
    return status, mid
