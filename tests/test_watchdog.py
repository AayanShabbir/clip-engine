"""clip_engine.ops.watchdog tests: check() composition, restart-once, alert only on
status transitions."""
import sys

sys.path.insert(0, "/home/zapitking/code")
sys.path.insert(0, "/home/zapitking/code/stream-clipper")

import pytest

from clip_engine import store as state
from clip_engine.ops import watchdog as wd

NOW = 1_700_000_000.0


@pytest.fixture
def env(tmp_path, monkeypatch):
    con = state.connect(str(tmp_path / "state.db"))
    monkeypatch.setattr(wd, "HEARTBEAT", str(tmp_path / "lastmsg"))
    monkeypatch.setattr(wd, "STATE_FILE", str(tmp_path / "wd.json"))
    return con, tmp_path


def all_active(services):
    return lambda s: s not in services


def _fns(chat=True, rendered=True, failing=False):
    return (lambda now=None: chat,
            lambda con, now: rendered,
            lambda con, now, window=3600: failing)


def test_check_all_ok(env):
    con, tmp = env
    assert wd.check(con, NOW, [], chat_fn=lambda now=None: True,
                    rendered_fn=lambda con, now: True,
                    failing_fn=lambda con, now, window=3600: False) == []


def test_check_dead_services(env):
    con, tmp = env
    got = wd.check(con, NOW, ["sc-queue", "uploader"],
                   chat_fn=lambda now=None: True,
                   rendered_fn=lambda con, now: True,
                   failing_fn=lambda con, now, window=3600: False)
    assert got == ["sc-queue down", "uploader down"]


def test_check_chat_stale(env):
    con, tmp = env
    got = wd.check(con, NOW, [], chat_fn=lambda now=None: False,
                   rendered_fn=lambda con, now: True,
                   failing_fn=lambda con, now, window=3600: False)
    assert got == ["clip-live: no chat messages in 10 min"]


def test_check_render_only_inside_ny_window(env, monkeypatch):
    con, tmp = env
    monkeypatch.setattr(wd, "ny_hour", lambda now: 23)  # inside 12:00-03:00
    got = wd.check(con, NOW, [], chat_fn=lambda now=None: True,
                   rendered_fn=lambda con, now: False,
                   failing_fn=lambda con, now, window=3600: False)
    assert got == ["no clip rendered in 3h"]
    monkeypatch.setattr(wd, "ny_hour", lambda now: 5)   # outside window
    got = wd.check(con, NOW, [], chat_fn=lambda now=None: True,
                   rendered_fn=lambda con, now: False,
                   failing_fn=lambda con, now, window=3600: False)
    assert got == []


def test_check_buffer_failures(env):
    con, tmp = env
    got = wd.check(con, NOW, [], chat_fn=lambda now=None: True,
                   rendered_fn=lambda con, now: True,
                   failing_fn=lambda con, now, window=3600: True)
    assert "Buffer posts failing" in got


def test_run_check_alerts_only_on_transition(env, monkeypatch):
    """Dead service that restart-fixes itself -> still ok (no alert); a
    persistent break -> one alert; recovery -> one more alert."""
    con, tmp = env
    posts = []
    monkeypatch.setattr(wd, "chat_alive", lambda now=None: True)
    monkeypatch.setattr(wd, "ny_hour", lambda now: 5)   # outside render window
    dead = {"clip-live"}

    def active_fn(s):
        return s not in dead

    def restart_fn(s):
        dead.discard(s)                   # restart fixes it
        return True

    # 1st pass: dead -> restart fixes -> ok (was ok) -> no alert
    st, detail = wd.run_check(now=NOW, con=con, active_fn=active_fn,
                              chat_fn=wd.chat_alive, restart_fn=restart_fn,
                              rendered_fn=lambda con, now: True,
                              failing_fn=lambda con, now, window=3600: False,
                              post=posts.append)
    assert st == "ok" and posts == []
    assert not dead
    # 2nd pass: sc-live up but chat heartbeat stale -> broken -> alert
    monkeypatch.setattr(wd, "chat_alive", lambda now=None: False)
    st, detail = wd.run_check(now=NOW, con=con, active_fn=active_fn,
                              chat_fn=wd.chat_alive, restart_fn=restart_fn,
                              rendered_fn=lambda con, now: True,
                              failing_fn=lambda con, now, window=3600: False,
                              post=posts.append)
    assert st == "broken" and len(posts) == 1
    assert posts[0].startswith("[WATCHDOG]")
    assert "no chat messages" in posts[0]
    # 3rd pass: still broken -> NO new alert
    st, _ = wd.run_check(now=NOW, con=con, active_fn=active_fn,
                         chat_fn=wd.chat_alive, restart_fn=restart_fn,
                         rendered_fn=lambda con, now: True,
                         failing_fn=lambda con, now, window=3600: False,
                         post=posts.append)
    assert st == "broken" and len(posts) == 1
    # 4th pass: chat alive again -> broken->ok transition -> one alert
    monkeypatch.setattr(wd, "chat_alive", lambda now=None: True)
    st, _ = wd.run_check(now=NOW, con=con, active_fn=active_fn,
                         chat_fn=wd.chat_alive, restart_fn=restart_fn,
                         rendered_fn=lambda con, now: True,
                         failing_fn=lambda con, now, window=3600: False,
                         post=posts.append)
    assert st == "ok" and len(posts) == 2
    assert posts[1].startswith("[WATCHDOG]")


def test_run_check_restart_once_then_alert(env, monkeypatch):
    """A service restart can't fix -> alerted, and only once (restart_one)."""
    con, tmp = env
    posts = []
    restarts = []
    monkeypatch.setattr(wd, "chat_alive", lambda now=None: True)
    monkeypatch.setattr(wd, "ny_hour", lambda now: 5)
    monkeypatch.setattr(wd, "rendered_recently", lambda con, now: True)
    monkeypatch.setattr(wd, "buffer_failing", lambda con, now, window=3600: False)

    def active_fn(s):
        return s != "clip-publisher"          # clip-publisher never comes back

    def restart_fn(s):
        restarts.append(s)
        return True

    st, detail = wd.run_check(now=NOW, con=con, active_fn=active_fn,
                              chat_fn=wd.chat_alive, restart_fn=restart_fn,
                              rendered_fn=wd.rendered_recently,
                              failing_fn=wd.buffer_failing, post=posts.append)
    assert st == "broken" and restarts == ["clip-publisher"]
    assert posts == ["[WATCHDOG] BROKEN: clip-publisher down"]
    # next pass: no second restart attempt, no second alert
    st, _ = wd.run_check(now=NOW, con=con, active_fn=active_fn,
                         chat_fn=wd.chat_alive, restart_fn=restart_fn,
                         rendered_fn=wd.rendered_recently,
                         failing_fn=wd.buffer_failing, post=posts.append)
    assert restarts == ["clip-publisher"] and posts == ["[WATCHDOG] BROKEN: clip-publisher down"]


def test_chat_alive_reads_heartbeat(env):
    con, tmp = env
    with open(wd.HEARTBEAT, "w") as f:
        f.write(str(NOW - 30))
    assert wd.chat_alive(NOW)
    with open(wd.HEARTBEAT, "w") as f:
        f.write(str(NOW - 700))
    assert not wd.chat_alive(NOW)
