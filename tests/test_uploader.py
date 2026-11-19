import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from clip_engine.publish import buffer as buffer_post  # noqa: E402
from clip_engine.publish import hosting as cloudinary_up
from clip_engine.publish import uploader_config as config
from clip_engine.publish import uploader_db as db
from clip_engine.publish import discord_poll

# --- fixtures (no secrets) ---
REACTS_OWNER_BOT = [
    {"id": "111", "username": "owner", "avatar": None},
    {"id": "999", "username": "gta-clipper", "bot": True},
]
REACTS_BOT_ONLY = [{"id": "999", "username": "gta-clipper", "bot": True}]
REACTS_EMPTY = []
MSG_FIXTURE = [
    {"id": "1572491969375244298", "owner_check": REACTS_OWNER_BOT},
    {"id": "1572491930930253910", "owner_check": REACTS_BOT_ONLY},
    {"id": "1572491881290530816", "owner_check": REACTS_EMPTY},
]


def test_parse_owner_vs_bot():
    assert discord_poll.parse_reactions(REACTS_OWNER_BOT, "999") == "111 owner"


def test_parse_bot_only_and_empty():
    assert discord_poll.parse_reactions(REACTS_BOT_ONLY, "999") is None
    assert discord_poll.parse_reactions(REACTS_EMPTY, "999") is None


def test_poller_fixture(tmp_path, monkeypatch):
    # poll() against a saved message fixture: only the owner-approved message queues
    monkeypatch.setenv("CLIP_ENGINE_SECRETS", str(tmp_path / "no-such-secrets.env"))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "posts.db"))
    monkeypatch.setattr(discord_poll, "bot_user_id", lambda token: "999")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "x")
    monkeypatch.setenv("DISCORD_APPROVAL_CHANNEL", "x")
    monkeypatch.delenv("CLOUDINARY_URL", raising=False)
    con = db.connect()
    added = discord_poll.poll(con=con, messages=MSG_FIXTURE)
    assert added == [("1572491969375244298", "111 owner")]
    rows = con.execute("SELECT * FROM posts WHERE status='queued'").fetchall()
    assert len(rows) == 1 and rows[0]["approved_by"].startswith("111 ")


def test_cloudinary_signature_docs_vectors():
    # from cloudinary.com/documentation/authentication_signatures (secret=abcd)
    assert cloudinary_up.api_signature({"timestamp": "1315060510"}, "abcd") == \
        "a21ad0f63beb4de2e5575204b79ab90bffb02c10"
    assert cloudinary_up.api_signature(
        {"eager": "w_400,h_300,c_pad|w_260,h_200,c_crop",
         "public_id": "sample_image", "timestamp": "1315060510"}, "abcd") == \
        "bfd09f95f331f558cbd1320e67aa8d488770583e"


def test_cloudinary_request_has_no_secret():
    req = cloudinary_up.render_request(
        "x.mp4", "x", conf=("demo", "1234", "shhh"))
    assert req["url"].endswith("/video/upload")
    assert "shhh" not in json.dumps(req)
    assert req["form_fields"]["api_key"] == "1234"
    assert "signature" in req["form_fields"]


def test_buffer_payload_matches_docs_example():
    p = buffer_post.build_payload("Hello there!", "some_channel_id",
                                  "example.com/video.mp4")
    q = p["query"]
    assert "mutation CreatePost" in q
    assert 'createPost(input:' in q
    assert '"some_channel_id"' in q and '"Hello there!"' in q
    assert 'assets: [{video: {url: "example.com/video.mp4" metadata: {thumbnailOffset: 2000}}}]' in q
    assert "schedulingType: automatic" in q and "mode: addToQueue" in q
    assert "PostActionSuccess" in q and "MutationError" in q


def test_dryrun_blocks_network_send(tmp_path, monkeypatch, capsys):
    import clip_engine.publish.hosting as cu
    import clip_engine.publish.buffer as bp
    # any real send must abort before creating a request
    called = []

    def boom(*a, **k):
        called.append(1)
        raise AssertionError("network send attempted in DRYRUN")

    monkeypatch.setattr(cu, "send", boom)
    monkeypatch.setattr(bp, "send", boom)
    (tmp_path / "c.mp4").write_bytes(b"x")
    out = cu.upload(str(tmp_path / "c.mp4"), "c", dryrun=True, conf=("demo", "k", "s"))
    assert out is None
    out2 = bp.create_post("text", "chan", "https://x/v.mp4", dryrun=True)
    assert out2 is None
    text = capsys.readouterr().out
    assert "video/upload" in text and "createPost" in text
    assert not called


def test_dryrun_masks_api_key(capsys):
    import clip_engine.publish.hosting as cu
    cu.upload("x.mp4", "x", dryrun=True, conf=("demo", "1234", "shhh"))
    out = capsys.readouterr().out
    assert "1234" not in out and "shhh" not in out and 'api_key": "***"' in out


def test_post_text(tmp_path, monkeypatch):
    monkeypatch.delenv("CLOUDINARY_URL", raising=False)
    assert config.post_text("HOOK", "made by me") == "HOOK | made by me #gta #gta5 #shorts #fyp"
    assert config.post_text("HOOK", None) == "HOOK #gta #gta5 #shorts #fyp"
