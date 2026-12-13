import contextlib
import io
import os
import tempfile
import unittest

from playback_governor import config as config_module
from playback_governor.actions.ceph_scrub import CephScrubAction
from playback_governor.core import Governor
from playback_governor.metrics import Metrics
from playback_governor.sources import make_source
from playback_governor.state import CephKeyStore, FileStore, MemoryStore
from playback_governor.util import ConfigError, secret

from .fakes import Clock, FakeCeph, FakeWorld

A, B, C, D = "a" * 40, "b" * 40, "c" * 40, "d" * 40


class Base(unittest.TestCase):
    def setUp(self):
        self.world = FakeWorld()
        self.addCleanup(self.world.close)
        self.clock = Clock()
        self.metrics = Metrics()
        self.store = MemoryStore()
        self.out = io.StringIO()
        redirect = contextlib.redirect_stdout(self.out)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def cfg(self, *actions):
        return {
            "poll_interval": 20, "release_grace": 180, "heartbeat_interval": 300,
            "metrics_port": 0,
            "sources": [{"name": "main", "type": "emby", "url": self.world.url,
                         "api_key": "embykey"}],
            "actions": list(actions),
        }

    def governor(self, *actions):
        gov = Governor(self.cfg(*actions), self.store, self.metrics, clock=self.clock)
        gov.start()
        return gov

    def step(self, gov, seconds=20):
        self.clock.advance(seconds)
        gov.tick()

    def metric(self, name, **labels):
        return self.metrics.get("playback_governor_" + name, labels)


class QbittorrentTest(Base):
    def setUp(self):
        super().setUp()
        self.world.torrents = {
            A: {"state": "stalledUP", "force_start": False},
            B: {"state": "forcedUP", "force_start": True},
            C: {"state": "stoppedUP", "force_start": False},   # stopped by the user
            D: {"state": "downloading", "force_start": False},
        }
        self.action = {"name": "seeding", "type": "qbittorrent", "url": self.world.url}

    def test_idle_changes_nothing(self):
        gov = self.governor(self.action)
        self.step(gov)
        self.assertEqual(self.world.calls, [])
        self.assertEqual(self.metric("action_engaged", action="seeding"), 0)

    def test_stops_seeding_only_and_puts_everything_back(self):
        gov = self.governor(self.action)
        self.world.play(2)
        self.step(gov)
        self.assertEqual(self.world.states(), {
            A: "stoppedUP", B: "stoppedUP", C: "stoppedUP", D: "downloading"})
        self.assertEqual(self.metric("qbittorrent_stopped_torrents", action="seeding"), 2)

        # the download finishes during the film: it must not start seeding
        self.world.torrents[D]["state"] = "uploading"
        self.step(gov)
        self.assertEqual(self.world.states()[D], "stoppedUP")

        # playback ends; nothing happens inside the grace period
        self.world.play()
        self.step(gov, 100)
        self.assertEqual(self.world.states()[A], "stoppedUP")
        self.step(gov, 100)
        self.assertEqual(self.world.states(), {
            A: "stalledUP", B: "forcedUP", C: "stoppedUP", D: "stalledUP"})
        self.assertTrue(self.world.torrents[B]["force_start"])
        self.assertEqual(self.store.data["seeding"]["stopped"], [])

    def test_a_restart_during_playback_keeps_the_list(self):
        gov = self.governor(self.action)
        self.world.play(2)
        self.step(gov)
        gov.shutdown()  # does not start the torrents
        self.assertEqual(self.world.states()[A], "stoppedUP")

        self.world.play()  # the film ended while the governor was down
        gov = self.governor(self.action)
        self.step(gov)
        self.assertEqual(self.world.states(), {
            A: "stalledUP", B: "forcedUP", C: "stoppedUP", D: "downloading"})

    def test_a_failed_stop_is_tried_again(self):
        gov = self.governor(self.action)
        self.world.play(2)
        self.world.fail = {"torrents/stop"}
        self.step(gov)
        self.assertEqual(self.world.states()[A], "stalledUP")
        self.assertEqual(self.metric("action_errors_total", action="seeding"), 1)
        self.world.fail = set()
        self.step(gov)
        self.assertEqual(self.world.states()[A], "stoppedUP")

    def test_a_failed_start_keeps_the_list_and_is_tried_again(self):
        gov = self.governor(self.action)
        self.world.play(2)
        self.step(gov)
        self.world.play()
        self.world.fail = {"torrents/start"}
        self.step(gov, 200)
        self.assertEqual(sorted(self.store.data["seeding"]["stopped"]), [A, B])
        self.world.fail = set()
        self.step(gov)
        self.assertEqual(self.world.states()[A], "stalledUP")
        self.assertEqual(self.world.states()[B], "forcedUP")

    def test_scope_all_stops_downloads_too(self):
        gov = self.governor(dict(self.action, scope="all"))
        self.world.play(2)
        self.step(gov)
        self.assertEqual(self.world.states()[D], "stoppedDL")
        self.world.play()
        self.step(gov, 200)
        self.assertEqual(self.world.states()[D], "downloading")
        self.assertEqual(self.world.states()[C], "stoppedUP")

    def test_qbittorrent_4_uses_pause_and_resume(self):
        self.world.api_version = "2.9.3"
        self.world.torrents[C]["state"] = "pausedUP"
        gov = self.governor(self.action)
        self.world.play(2)
        self.step(gov)
        self.world.play()
        self.step(gov, 200)
        verbs = [v for v, _ in self.world.calls]
        self.assertEqual(verbs, ["pause", "resume", "setForceStart"])
        self.assertEqual(self.world.states()[C], "pausedUP")

    def test_min_bitrate(self):
        gov = self.governor(dict(self.action, min_bitrate_mbps=8))
        self.world.play(2)
        self.step(gov)
        self.assertEqual(self.world.calls, [])
        self.world.play(2, 20)
        self.step(gov)
        self.assertEqual(self.world.states()[A], "stoppedUP")


class SabnzbdTest(Base):
    def setUp(self):
        super().setUp()
        self.action = {"name": "usenet", "type": "sabnzbd", "url": self.world.url,
                       "api_key": "sabkey"}

    def test_pause_and_resume(self):
        gov = self.governor(self.action)
        self.world.play(2)
        self.step(gov)
        self.assertTrue(self.world.sab_paused)
        self.step(gov)  # a second poll does not call SABnzbd again
        self.assertEqual(self.world.sab_calls, ["queue", "pause"])
        self.world.play()
        self.step(gov, 200)
        self.assertFalse(self.world.sab_paused)

    def test_a_queue_the_user_paused_is_not_resumed(self):
        self.world.sab_paused = True
        gov = self.governor(self.action)
        self.world.play(2)
        self.step(gov)
        self.world.play()
        self.step(gov, 200)
        self.assertTrue(self.world.sab_paused)
        self.assertNotIn("resume", self.world.sab_calls)

    def test_the_api_key_is_never_logged(self):
        gov = self.governor(dict(self.action, url="http://127.0.0.1:1"))
        self.world.play(2)
        self.step(gov)
        self.assertIn("WARN usenet", self.out.getvalue())
        self.assertNotIn("sabkey", self.out.getvalue())


class CephScrubTest(Base):
    def governor(self, **cfg):
        self.ceph = getattr(self, "ceph", None) or FakeCeph()
        gov = Governor(self.cfg({"name": "scrub", "type": "ceph-scrub"}), self.store,
                       self.metrics, clock=self.clock, actions=[])
        state = gov.states.setdefault("scrub", {})
        gov.actions = [CephScrubAction("scrub", cfg, state, gov.save, runner=self.ceph)]
        gov.last_active = {"scrub": None}
        gov.start()
        return gov

    def test_pause_and_resume(self):
        gov = self.governor(min_bitrate_mbps=8)
        self.world.play(2)
        self.step(gov)
        self.assertEqual(self.ceph.flags, set())  # below the threshold
        self.world.play(20)
        self.step(gov)
        self.assertEqual(self.ceph.flags, {"noscrub", "nodeep-scrub"})
        self.world.play()
        self.step(gov, 200)
        self.assertEqual(self.ceph.flags, set())
        self.assertAlmostEqual(gov.states["scrub"]["suppressed_today"], 200, delta=1)

    def test_backlog_guard_refuses_and_releases(self):
        gov = self.governor(pg_check_interval=0)
        self.world.play(20)
        self.step(gov)
        self.assertTrue(self.ceph.flags)
        self.ceph.ages = [1, 9, 9, 9]  # 75% of PGs past the 7-day interval
        self.step(gov)
        self.assertEqual(self.ceph.flags, set())
        self.assertEqual(self.metric("action_guard_tripped", action="scrub"), 1)
        self.step(gov)
        self.assertEqual(self.ceph.flags, set())

    def test_age_guard(self):
        self.ceph = FakeCeph()
        self.ceph.ages = [1, 1, 1, 1, 1, 1, 1, 1, 1, 50]
        gov = self.governor()
        self.world.play(20)
        self.step(gov)
        self.assertEqual(self.ceph.flags, set())

    def test_daily_cap(self):
        gov = self.governor(daily_cap_seconds=100)
        self.world.play(20)
        self.step(gov)
        self.step(gov, 150)
        self.step(gov)
        self.assertEqual(self.ceph.flags, set())

    def test_an_unreadable_backlog_counts_as_tripped(self):
        self.ceph = FakeCeph()
        self.ceph.fail = {"pg"}
        gov = self.governor()
        self.world.play(20)
        self.step(gov)
        self.assertEqual(self.ceph.flags, set())

    def test_flags_set_by_someone_else_are_left_alone(self):
        self.ceph = FakeCeph()
        self.ceph.flags = {"noscrub", "nodeep-scrub"}
        gov = self.governor()
        self.step(gov, 200)
        gov.shutdown()
        self.assertEqual(self.ceph.flags, {"noscrub", "nodeep-scrub"})

    def test_releases_at_shutdown_and_adopts_after_a_crash(self):
        gov = self.governor()
        self.world.play(20)
        self.step(gov)
        # a crash: no shutdown. The next run finds its own flags.
        gov = self.governor()
        self.assertTrue(gov.actions[0].engaged)
        gov.shutdown()
        self.assertEqual(self.ceph.flags, set())

    def test_a_failed_set_is_tried_again(self):
        self.ceph = FakeCeph()
        gov = self.governor()
        self.world.play(20)
        self.ceph.fail = {"osd set"}
        self.step(gov)
        self.assertEqual(self.ceph.flags, set())
        self.ceph.fail = set()
        self.step(gov)
        self.assertEqual(self.ceph.flags, {"noscrub", "nodeep-scrub"})


class SourceTest(Base):
    def test_paused_sessions_do_not_count(self):
        source = make_source(self.cfg()["sources"][0])
        self.world.play(5, paused=True)
        self.assertEqual(source.poll(), ([], True))
        self.world.play(5, 7)
        sessions, up = source.poll()
        self.assertEqual([s.bitrate for s in sessions], [5e6, 7e6])
        self.assertEqual(self.world.headers.get("X-Emby-Token"), "embykey")

    def test_jellyfin_sends_the_authorization_header(self):
        source = make_source({"type": "jellyfin", "url": self.world.url, "api_key": "k"})
        source.poll()
        self.assertEqual(self.world.headers.get("Authorization"),
                         'MediaBrowser Token="k"')

    def test_a_source_that_is_down(self):
        gov = self.governor({"name": "usenet", "type": "sabnzbd",
                             "url": self.world.url, "api_key": "sabkey"})
        self.world.fail = {"/Sessions"}
        self.step(gov)
        self.assertEqual(self.metric("source_up", source="main"), 0)
        self.assertEqual(self.metric("source_errors_total", source="main"), 1)


class ConfigAndStateTest(unittest.TestCase):
    def write(self, text):
        fh = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
        fh.write(text)
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_defaults_and_errors(self):
        cfg = config_module.load(self.write(
            "sources: [{type: emby, url: 'http://e', api_key: k}]\n"
            "actions: [{type: sabnzbd, url: 'http://s', api_key: k}]\n"))
        self.assertEqual(cfg["release_grace"], 180)
        self.assertEqual(cfg["actions"][0]["name"], "sabnzbd")
        for bad in ("sources: []\nactions: []\n",
                    "sources: [{type: emby}]\n",
                    "- a\n",
                    "sources: [{type: emby}, {type: emby}]\nactions: [{type: sabnzbd}]\n"):
            with self.assertRaises(ConfigError):
                config_module.load(self.write(bad))

    def test_the_example_file_is_valid(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cfg = config_module.load(os.path.join(here, "config.example.yaml"))
        self.assertTrue(cfg["sources"] and cfg["actions"])

    def test_secret_forms(self):
        path = self.write("from-file\n")
        self.assertEqual(secret({"api_key_file": path}, "api_key"), "from-file")
        self.assertEqual(secret({"api_key": "inline"}, "api_key"), "inline")
        with self.assertRaises(ConfigError):
            secret({}, "api_key", required=True)

    def test_file_store(self):
        with tempfile.TemporaryDirectory() as d:
            store = FileStore(os.path.join(d, "state.json"))
            self.assertEqual(store.load(), {})
            store.save({"a": {"stopped": ["x"]}})
            self.assertEqual(store.load(), {"a": {"stopped": ["x"]}})

    def test_ceph_key_store(self):
        ceph = FakeCeph()
        store = CephKeyStore("k", runner=ceph)
        self.assertEqual(store.load(), {})
        store.save({"a": 1})
        self.assertEqual(store.load(), {"a": 1})


if __name__ == "__main__":
    unittest.main()
