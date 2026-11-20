"""720p sources cannot fill the 1.35x gameplay panel; recorder prefers 1080p."""
from clip_engine import config
from clip_engine.edit import layout as facecam
from clip_engine.sources import live_chat as live


def test_gameplay_window_720p_cannot_fill():
    game_h = config.H - int(config.H * config.SPLIT_FACE_FRAC)
    assert facecam.gameplay_window(1280, 720, (0, 0, 2, 2), config.W, game_h) is None
    assert facecam.fills_panel(1280, 720) is False
    assert facecam.gameplay_window(1600, 900, (0, 0, 2, 2), config.W, game_h) is None
    assert facecam.fills_panel(1920, 1080) is True


def test_recorder_prefers_1080p_not_720p60():
    cmds = live.recorder_cmds("somechannel")
    quality = cmds[0][-1]
    assert "720p60" not in quality
    assert "1080p" in quality
