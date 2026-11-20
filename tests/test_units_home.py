"""Require CLIP_ENGINE_HOME on every installed unit."""
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
UNITS = [
    "clip-live.service",
    "clip-worker.service",
    "clip-publisher.service",
    "clip-watchdog.service",
]


def test_every_unit_sets_clip_engine_home():
    for name in UNITS:
        text = (DEPLOY / name).read_text()
        assert "CLIP_ENGINE_HOME=/home/zapitking/clip-engine-data" in text, name
        assert "CLIP_ENGINE_SECRETS=" in text, name
        assert "CLIP_ENGINE_REQUIRE_HOME=1" in text, name


def test_update_sh_does_not_restart_uploader():
    text = (DEPLOY / "update.sh").read_text()
    assert "clip-uploader" not in text


def test_legacy_uploader_unit_removed():
    assert not (DEPLOY / "clip-uploader.service").exists()
