"""Drive ingest lands in the main clips table; cli no longer dispatches twins."""
import os

from clip_engine.sources import drive
from clip_engine import store as state
from clip_engine import cli


def test_drive_ingest_uses_main_store(tmp_path, monkeypatch):
    src = tmp_path / "friends"
    src.mkdir()
    (src / "clip1.mp4").write_bytes(b"x")
    (src / "ignore.txt").write_text("no")
    con = state.connect(str(tmp_path / "state.db"))
    rows = drive.ingest(con, source=str(src))
    assert len(rows) == 1
    assert rows[0]["streamer"] == "friends"
    assert rows[0]["source"] == "drive"
    got = con.execute("SELECT id, source, status FROM clips").fetchone()
    assert got["source"] == "drive" and got["status"] == "candidate"


def test_cli_rejects_gta_and_uploader():
    assert cli.main(["gta"]) == 2
    assert cli.main(["uploader"]) == 2
    assert cli.main(["clipper"]) == 2


def test_legacy_not_on_cli_doc():
    assert "uploader" not in cli.__doc__
    assert "gta" not in cli.__doc__.split("Usage", 1)[-1].lower()
