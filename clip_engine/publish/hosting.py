"""Cloudinary signed video upload (stdlib only).
Recipe per docs/authentication_signatures + video_upload_api_reference:
  params sorted alphabetically as k=v joined by &, api_secret appended with no
  separator, SHA-1 hex. api_key, timestamp and signature are sent as form fields
  alongside file; file itself is NOT signed.
Endpoint: POST https://api.cloudinary.com/v1_1/<cloud>/video/upload
"""
import hashlib
import json
import mimetypes
import os
import time
import urllib.request
import uuid

from clip_engine.publish import uploader_config as config


def api_signature(params, secret):
    to_sign = "&".join(f"{k}={params[k]}" for k in sorted(params))
    return hashlib.sha1((to_sign + secret).encode()).hexdigest()


def cloudinary_url(cloud, resource_type="video", action="upload"):
    return f"https://api.cloudinary.com/v1_1/{cloud}/{resource_type}/{action}"


def render_request(path, public_id, conf=None):
    """Build the exact POST we would send. Never contains the secret."""
    conf = conf or config.cloudinary_conf()
    cloud, api_key, _secret = conf
    params = {"public_id": public_id, "timestamp": str(int(time.time()))}
    sig = api_signature(params, conf[2])
    fields = [("file", path)] + [(k, v) for k, v in params.items()]
    fields.append(("api_key", api_key))
    fields.append(("signature", sig))
    return {"method": "POST", "url": cloudinary_url(cloud),
            "resource_type": "video",
            "form_fields": {k: (v if k != "file" else f"<{path}>") for k, v in fields},
            "note": "signature=sha1(public_id=...&timestamp=... + api_secret), not printed"}


def send(fields, url):
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields:
        if k == "file":
            with open(v, "rb") as f:
                data = f.read()
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\";"
                     f" filename=\"{os.path.basename(v)}\"\r\n"
                     f"Content-Type: {mimetypes.guess_type(v)[0] or 'application/octet-stream'}"
                     f"\r\n\r\n").encode() + data + b"\r\n"
        else:
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\""
                     f"\r\n\r\n{v}\r\n").encode()
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)


def upload(path, public_id, dryrun=False, conf=None):
    req = render_request(path, public_id, conf)
    if dryrun:
        printable = dict(req)
        printable["form_fields"] = dict(req["form_fields"], api_key="***")
        print("[cloudinary] DRYRUN would send:")
        print(json.dumps({k: v for k, v in printable.items() if k != "form_fields"}, indent=2))
        print(json.dumps(printable["form_fields"], indent=2))
        return None
    conf = conf or config.cloudinary_conf()
    fields = [("file", path)] + [(k, v) for k, v in req["form_fields"].items()
                                 if k != "file"]
    res = send(fields, req["url"])
    if res.get("secure_url"):
        return res["secure_url"]
    raise RuntimeError(f"cloudinary upload failed: HTTP body keys {list(res)}")
