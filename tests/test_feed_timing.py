"""2.0.0b15: each feed fetch is aimed at the next snapshot (core/polling.py), never sooner than
15 s after the last one; and the version in const.py matches manifest.json. The feed here is
simulated: snapshots every 15 s, each fetchable some seconds after its own timestamp."""
import json
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _harness import PACKAGE_DIR, load, make_engine  # noqa: E402
import scenario as a  # noqa: E402

polling = load("core.polling")
engine = load("core.engine")
const = load("const")


class FakeFeed:
    """Snapshots stamped t0 + 15 n; one is fetchable once the client's clock reads its stamp
    plus visible_after (which also absorbs any clock difference). Frozen: no new snapshots."""

    def __init__(self, visible_after, t0=1000.0, frozen_after=None):
        self.visible_after, self.t0, self.frozen_after = visible_after, t0, frozen_after

    def latest(self, now):
        n = int((now - self.visible_after - self.t0) // 15.0)
        if self.frozen_after is not None:
            n = min(n, self.frozen_after)
        return self.t0 + 15.0 * n


def run(clock, feed, start, fetches):
    """Fetch, observe, wait clock.delay(), repeat. Returns (fetch times, snapshot stamps)."""
    times, stamps, now = [], [], start
    for _ in range(fetches):
        ts = feed.latest(now)
        clock.observe(ts)
        times.append(now)
        stamps.append(ts)
        now += clock.delay(now)
    return times, stamps


def shown_age(times, stamps, horizon):
    """Mean age of the snapshot on screen over [times[0], horizon), sampled every 0.1 s."""
    total, count, i = 0.0, 0, 0
    t = times[0]
    while t < horizon:
        while i + 1 < len(times) and times[i + 1] <= t:
            i += 1
        total += t - stamps[i]
        count += 1
        t += 0.1
    return total / count


class FeedClockRules(unittest.TestCase):
    def test_no_fetch_is_ever_sooner_than_15_s(self):
        rng = random.Random(7)
        for visible_after in (3.0, 12.4, 14.0, 20.0, 29.0):
            for _ in range(20):
                times, _ = run(polling.FeedClock(), FakeFeed(visible_after), 1000 + rng.uniform(0, 60), 200)
                gaps = [b - a for a, b in zip(times, times[1:])]
                self.assertGreaterEqual(min(gaps), 15.0 - 1e-9, visible_after)

    def test_a_frozen_feed_is_still_fetched_no_sooner_than_every_15_s(self):
        times, stamps = run(polling.FeedClock(), FakeFeed(12.4, frozen_after=3), 1000.0, 100)
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertGreaterEqual(min(gaps), 15.0 - 1e-9)
        self.assertLessEqual(max(gaps[5:]), 30.0)

    def test_after_settling_every_fetch_gets_a_new_snapshot_and_the_map_is_fresher(self):
        rng = random.Random(3)
        for _ in range(20):
            feed, start = FakeFeed(12.4), 1000 + rng.uniform(0, 60)
            times, stamps = run(polling.FeedClock(), feed, start, 400)
            # A probe 0.5 s earlier every 20 new snapshots may miss once; nothing else does.
            late = stamps[40:]
            repeats = sum(1 for x, y in zip(late, late[1:]) if y == x)
            self.assertLessEqual(repeats / len(late), 0.06)
            new = shown_age(times[40:], stamps[40:], times[-1])
            # The old fixed timer, 18 s with +-2 s jitter, on the same feed.
            old_times, now = [], start
            for _ in range(400):
                old_times.append(now)
                now += 18 + rng.uniform(-2, 2)
            old_stamps = [feed.latest(t) for t in old_times]
            old = shown_age(old_times[40:], old_stamps[40:], old_times[-1])
            self.assertLess(new, old - 5.0, (new, old))   # measured about 21 s against 29 s

    def test_a_slower_feed_moves_the_aim_later_until_fetches_stop_coming_too_early(self):
        clock = polling.FeedClock()
        times, stamps = run(clock, FakeFeed(20.0), 1000.0, 300)
        self.assertGreaterEqual(clock.visible_after, 20.0)
        late = stamps[100:]
        self.assertLessEqual(sum(1 for x, y in zip(late, late[1:]) if y == x) / len(late), 0.06)

    def test_a_fetch_that_returns_an_older_snapshot_than_aimed_moves_the_aim_later(self):
        clock = polling.FeedClock()
        self.assertTrue(clock.observe(1000.0))
        self.assertEqual(clock.delay(1014.0), 15.0)     # aimed at the 1015 snapshot
        self.assertFalse(clock.observe(1000.0))         # got the old one: too early
        self.assertEqual((clock.repeats, clock.visible_after),
                         (1, polling.DEFAULT_VISIBLE_AFTER_SECONDS + polling.STEP_LATER_SECONDS))

    def test_a_long_run_of_snapshots_as_aimed_tries_slightly_earlier(self):
        clock = polling.FeedClock()
        for n in range(polling.PROBE_EARLIER_AFTER + 1):
            clock.observe(1000.0 + 15.0 * n)
            clock.delay(1000.0 + 15.0 * n + 14.0)
        self.assertEqual(clock.visible_after,
                         polling.DEFAULT_VISIBLE_AFTER_SECONDS - polling.STEP_EARLIER_SECONDS)

    def test_a_newer_snapshot_than_aimed_changes_nothing(self):
        clock = polling.FeedClock()
        clock.observe(1000.0)
        clock.delay(1014.0)                             # aimed at 1015
        clock.observe(1030.0)                           # held back, got a later one
        self.assertEqual(clock.visible_after, polling.DEFAULT_VISIBLE_AFTER_SECONDS)

    def test_the_aim_stays_between_its_floor_and_ceiling(self):
        clock = polling.FeedClock()
        clock.observe(1000.0)
        for n in range(100):
            clock.delay(1014.0 + 15.0 * n)
            clock.observe(1000.0)
        self.assertEqual(clock.visible_after, polling.VISIBLE_AFTER_CEILING_SECONDS)
        clock = polling.FeedClock()
        for n in range(100 * polling.PROBE_EARLIER_AFTER):
            clock.observe(1000.0 + 15.0 * n)
            clock.delay(1000.0 + 15.0 * n + clock.visible_after)   # fetched when aimed
        self.assertEqual(clock.visible_after, polling.VISIBLE_AFTER_FLOOR_SECONDS)

    def test_before_any_snapshot_the_delay_is_the_minimum_interval(self):
        self.assertEqual(polling.FeedClock().delay(5000.0), 15.0)


class EngineScheduling(unittest.TestCase):
    def poll(self, **args):
        payload = a.feed(lon=21.0)
        app = make_engine(fetch=lambda url, timeout, headers=None: a.serve(url, payload),
                          vatspy_boundaries_url=a.BOUNDARIES_URL, vatspy_dat_url=a.DAT_URL,
                          metar_fallback=False, **args)
        app._load_geometry_worker()
        app._run_poll_cycle_body()
        return app, [d for name, d in app.scheduled if name == "_poll_cycle"]

    def test_by_default_a_fresh_fetch_aims_at_the_next_snapshot(self):
        app, delays = self.poll()
        self.assertEqual(engine.DEFAULT_POLL_INTERVAL_SECONDS, 15)
        self.assertEqual(len(delays), 1)
        # The test feed's stamp is about now (whole seconds), so the aim is 15 + 14 s after it.
        self.assertTrue(15.0 <= delays[0] <= 30.0, delays)
        self.assertIsNotNone(app._feed_clock.last_snapshot_ts)   # the fetch was observed
        attrs = app.states["sensor.vatsim_feed_health"][1]
        self.assertEqual(attrs["feed_fetch_aim_seconds"], polling.DEFAULT_VISIBLE_AFTER_SECONDS)
        self.assertEqual(attrs["feed_repeat_fetches"], 0)

    def test_the_delay_comes_from_the_feed_clock(self):
        saved = polling.FeedClock.delay
        polling.FeedClock.delay = lambda self, now: 23.5
        try:
            _app, delays = self.poll()
        finally:
            polling.FeedClock.delay = saved
        self.assertEqual(delays, [23.5])

    def test_a_poll_interval_below_the_feed_period_keeps_the_plain_timer(self):  # guard
        _app, delays = self.poll(poll_interval_seconds=0.15)
        self.assertEqual(len(delays), 1)
        self.assertLess(delays[0], 3.0)

    def test_retry_jitter_never_makes_a_fetch_sooner_than_the_interval(self):
        app, _ = self.poll()
        del app.scheduled[:]
        for _ in range(200):
            app._schedule_next_poll(app.poll_interval)
        self.assertGreaterEqual(min(d for _n, d in app.scheduled), 15.0)


class VersionAgreement(unittest.TestCase):
    def test_const_version_matches_the_manifest(self):
        with open(os.path.join(PACKAGE_DIR, "manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(const.VERSION, manifest["version"])


if __name__ == "__main__":
    unittest.main()
