"""Tests for auto-discovery: eligibility filters and watchlist merge order."""
from clip_engine.sources import twitch_discover as discover


def _streams():
    return [
        {"login": "big", "viewers": 50000, "language": "EN", "title": "GTA 6 fun"},
        {"login": "es", "viewers": 90000, "language": "ES", "title": "hola"},
        {"login": "small", "viewers": 100, "language": "EN", "title": "x"},
        {"login": "early", "viewers": 40000, "language": "EN",
         "title": "GTA VI EARLY ACCESS build"},
        {"login": "lacy", "viewers": 4000, "language": "EN", "title": "y"},
    ]


def test_eligible_filters(tmp_path):
    ok = discover.eligible(_streams())
    logins = [s["login"] for s in ok]
    assert "big" in logins and "lacy" in logins
    assert "es" not in logins and "small" not in logins
    assert "early" not in logins
    assert logins[0] == "big"  # sorted by viewers desc


def test_merge_campaign_first_and_exclude(tmp_path, monkeypatch):
    wl = tmp_path / "watchlist.txt"
    wl.write_text("lacy\nnewguy\n")
    ex = tmp_path / "exclude.txt"
    ex.write_text("xqc\nbig\n")
    monkeypatch.setattr(discover, "gql_streams", _streams)
    monkeypatch.setattr(discover, "kick_streams", lambda: None)
    merged = discover.update_watchlist(str(wl))
    assert merged[:2] == ["lacy", "newguy"]          # campaign first, in order
    assert "big" not in merged                        # excluded
    assert "es" not in merged and "early" not in merged
    assert "lacy" in merged
    text = wl.read_text()
    assert text.splitlines()[0].startswith("#")       # header line
    logins = [l for l in text.splitlines() if l and not l.startswith("#")]
    assert logins[0] == "lacy" and "xqc" not in logins
