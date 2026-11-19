"""GQL parser (fixture JSON), ranking boost, daily-target stop, claim, NSFW."""
import calendar
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

from clip_engine import config
from clip_engine.sources import twitch_clips as ingest
from clip_engine.safety import nsfw
from clip_engine import store as state
from clip_engine.ops import run as scrun

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "gql_clips.json")
NSFW_FIX = os.path.join(os.path.dirname(__file__), "fixtures",
                        "nsfw_bikini_frame.png")


def rows_from_fixture():
    with open(FIXTURE) as f:
        data = json.load(f)
    return ingest.parse_gql(data, ["kaicenat", "nosuchuser_zzz_999"], now=1700000000)


class TestGqlParse(unittest.TestCase):
    def test_parses_fixture_rows(self):
        rows = rows_from_fixture()
        # 3 edges on kaicenat; unknown user returns data.user=null -> 0 rows
        self.assertEqual(len(rows), 3)
        for r in rows:
            self.assertEqual(r["streamer"], "kaicenat")
            self.assertTrue(r["url"].startswith("https://clips.twitch.tv/"))
            self.assertIn("grand theft auto vi", r["category"].lower())
        r0 = rows[0]
        self.assertEqual(r0["id"], "3534774090")
        self.assertEqual(r0["url"],
                         "https://clips.twitch.tv/SpikyAlertCookieDuDudu-o9wrV5cBrwlNKB_5")
        self.assertEqual(r0["views"], 5264)
        self.assertEqual(r0["duration"], 60)
        # 2026-11-18T10:06:29Z -> UTC epoch
        self.assertEqual(r0["listed_at"], calendar.timegm(
            time.strptime("2026-11-18T10:06:29Z", "%Y-%m-%dT%H:%M:%SZ")))

    def test_batch_chunks_users(self):
        called = []
        with mock.patch.object(ingest, "gql_batch",
                               side_effect=lambda body: called.append(body) or []):
            ingest.gql_clip_rows([f"s{i}" for i in range(21)])
        self.assertEqual([len(b) for b in called], [10, 10, 1])

    def test_batch_network_error_skips_chunk(self):
        with mock.patch.object(ingest, "gql_batch", side_effect=OSError("boom")):
            self.assertEqual(ingest.gql_clip_rows(["s1", "s2"]), [])


class TestRanking(unittest.TestCase):
    def test_campaign_boost_1_5x(self):
        rows = [{"streamer": "lacy", "views": 1000, "id": "1"},
                {"streamer": "randomguy", "views": 1499, "id": "2"}]
        ranked = ingest.rank_candidates(rows, {"lacy"})
        # 1000 * 1.5 = 1500 beats 1499
        self.assertEqual(ranked[0]["streamer"], "lacy")
        self.assertEqual(ingest.rank_score(rows[1], {"lacy"}), 1499)
        self.assertEqual(ingest.rank_score(rows[0], {"lacy"}), 1500)


class TestDailyTarget(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.executescript(
            "CREATE TABLE posts (id INTEGER PRIMARY KEY, clip_id TEXT,"
            " created_at TEXT, status TEXT, channel_id TEXT);")

    def test_under_target(self):
        import datetime
        self.con.execute("INSERT INTO posts (created_at) VALUES (?)",
                         (datetime.datetime.now(datetime.timezone.utc).isoformat(),))
        self.assertFalse(scrun.over_target(self.con))

    def test_target_met(self):
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc)
        for i in range(config.DAILY_TARGET):
            self.con.execute("INSERT INTO posts (created_at) VALUES (?)",
                             (now.isoformat(),))
        self.assertTrue(scrun.over_target(self.con))


class TestClaim(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.executescript(
            "CREATE TABLE clips (id TEXT PRIMARY KEY, status TEXT, reason TEXT,"
            " processing_at REAL);")
        self.con.execute("INSERT INTO clips VALUES ('c1','candidate',NULL,NULL)")

    def test_claim_once(self):
        self.assertTrue(state.claim(self.con, "c1"))
        self.assertFalse(state.claim(self.con, "c1"))

    def test_stale_claim_recovers(self):
        state.claim(self.con, "c1")
        self.con.execute("UPDATE clips SET processing_at=? WHERE id='c1'",
                         (time.time() - 7200,))
        self.con.commit()
        state.reset_stale_claims(self.con, max_age=1)
        self.assertEqual(self.con.execute(
            "SELECT status FROM clips WHERE id='c1'").fetchone()[0], "candidate")


class TestNsfw(unittest.TestCase):
    def test_verdict_threshold(self):
        with mock.patch.object(nsfw, "THRESHOLD", 0.5):
            self.assertTrue(nsfw.verdict(0.55))
            self.assertFalse(nsfw.verdict(0.45))

    def test_bikini_frame_scores_high(self):
        # fixture frame from a vetoed bikini clip (real opennsfw2 model, CPU)
        try:
            score = nsfw._model()(NSFW_FIX)
        except Exception:
            self.skipTest("opennsfw2 unavailable in test env")
        self.assertGreater(score, 0.5)
        self.assertTrue(nsfw.verdict(score))


def _fake_urlopen(contents_by_model, requested):
    """urlopen stub: returns the stubbed reply per requested model name."""
    def fake(req, timeout=None):
        body = json.loads(req.data.decode())
        model = body["model"]
        requested.append(model)
        if model not in contents_by_model:
            raise OSError("model unavailable")
        content = contents_by_model[model].pop(0) if \
            isinstance(contents_by_model[model], list) \
            else contents_by_model[model]
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = json.dumps(
            {"choices": [{"message": {"content": content}}]}).encode()
        return resp
    return fake


class TestVisionGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.media = os.path.join(self.tmp, "clip.mp4")
        self.frame = os.path.join(self.tmp, "frame.jpg")
        self._patchers = [
            mock.patch.object(nsfw, "_model", return_value=lambda p: 0.1),
            mock.patch.object(
                nsfw, "sample_frames",
                side_effect=lambda m, n=6, ext="png", scale=None:
                    ([open(os.path.join(self.tmp, f"f{i}.{ext}"), "wb")
                      .write(b"\xff\xd8fake") for i in range(n)],
                     [os.path.join(self.tmp, f"f{i}.{ext}") for i in range(n)])[1])]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in self._patchers:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_gate(self, contents):
        requested = []
        with mock.patch.object(
                nsfw.urllib.request, "urlopen",
                side_effect=_fake_urlopen(contents, requested)):
            status, score, detail = nsfw.gate(self.media)
        return status, requested, detail

    def test_one_unsafe_frame_drops(self):
        status, requested, detail = self._run_gate(
            {"gemini-4-argon": ["SAFE", "SAFE", "UNSAFE", "SAFE"]})
        self.assertEqual(status, "drop")
        self.assertEqual(requested.count("gemini-4-argon"), 4)
        self.assertIn("UNSAFE", detail)

    def test_all_safe_passes(self):
        status, requested, _ = self._run_gate({"gemini-4-argon": "SAFE"})
        self.assertEqual(status, "ok")
        self.assertEqual(requested.count("gemini-4-argon"), 4)

    def test_fallback_model_on_gemini_error(self):
        status, requested, detail = self._run_gate({"qwen3.8-flash": "SAFE"})
        self.assertEqual(status, "ok")
        self.assertEqual(requested,
                         [nsfw.config.VISION_MODEL] + ["gemini-4-argon"] +
                         ["qwen3.8-flash"] * 4)
        self.assertIn("qwen3.8-flash", detail)

    def test_both_models_error_fails_closed(self):
        status, requested, detail = self._run_gate({})
        self.assertEqual(status, "review")
        self.assertEqual(set(requested),
                         {nsfw.config.VISION_MODEL, "gemini-4-argon",
                          "qwen3.8-flash"})
        self.assertIn("error", detail)

    def test_opennsfw2_over_threshold_skips_vision(self):
        with mock.patch.object(nsfw, "_model", return_value=lambda p: 0.9):
            requested = []
            with mock.patch.object(
                    nsfw.urllib.request, "urlopen",
                    side_effect=_fake_urlopen({}, requested)):
                status, score, detail = nsfw.gate(self.media)
        self.assertEqual(status, "drop")
        self.assertEqual(requested, [])
        self.assertIn("0.9", detail)
