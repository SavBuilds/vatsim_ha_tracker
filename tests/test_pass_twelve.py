"""Review pass 12 (the whole tree at 2.0.0b15, 39d743c), fixed in 2.0.0b16. Each test fails on
39d743c unless marked as a guard. All data is invented."""
import asyncio
import json
import os
import re
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _harness import PACKAGE_DIR, ROOT, load, make_engine  # noqa: E402
import scenario as a  # noqa: E402

engine = load("core.engine")
geo = load("geo")
problems = load("core.problems")
rules = load("core.alerts")
const = load("const")


def serve(payload):
    return lambda url, timeout, headers=None: a.serve(url, payload)


def coverage(app):
    return app.states["binary_sensor.vatsim_atc_coverage"]


class SameControllerDetails(unittest.TestCase):
    """R51: a new frequency (or boundary) for the controller already covering you reaches the
    entity, without reading as a new controller."""

    def setUp(self):
        self.payload = a.feed(lon=21.0)
        self.app = make_engine(fetch=serve(self.payload), vatspy_boundaries_url=a.BOUNDARIES_URL,
                               vatspy_dat_url=a.DAT_URL, metar_fallback=False)
        self.app._load_geometry_worker()
        for _ in range(4):
            self.app._run_poll_cycle_body()

    def test_a_new_frequency_under_the_same_callsign_is_published(self):
        state, attrs = coverage(self.app)
        self.assertEqual((state, attrs["controller_callsign"], attrs["frequency"]), ("on", "ZZA_CTR", "130.000"))
        reason = attrs["last_change_reason"]
        self.payload["controllers"][0]["frequency"] = "135.500"
        for _ in range(5):
            self.app._run_poll_cycle_body()
        state, attrs = coverage(self.app)
        self.assertEqual(attrs["frequency"], "135.500")                 # 39d743c: still 130.000
        self.assertEqual(attrs["last_change_reason"], reason)          # not a new controller

    def test_a_reloaded_boundary_is_published(self):
        before = coverage(self.app)[1]["boundary_geojson"]
        bigger = json.loads(json.dumps(a.BOUNDARIES))
        bigger["features"][0]["geometry"]["coordinates"] = a.square(19, 7, 24, 12)
        original = a.BOUNDARIES
        a.BOUNDARIES = bigger
        try:
            self.app._load_geometry_worker()
        finally:
            a.BOUNDARIES = original
        self.app._run_poll_cycle_body()
        after = coverage(self.app)[1]["boundary_geojson"]
        self.assertNotEqual(after, before)                             # 39d743c: the old outline

    def test_nothing_changed_publishes_nothing(self):  # guard
        writes = len(self.app.writes)
        self.app._run_poll_cycle_body()
        self.assertFalse([w for w in self.app.writes[writes:] if w[0] == "binary_sensor.vatsim_atc_coverage"])


class ApproachBoundaries(unittest.TestCase):
    """R52: a configured approach file that gives nothing is retried on its own and reported."""

    FEATURE = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"id": "ZZT", "prefix": ["ZZT"], "name": "Example Approach"},
         "geometry": {"type": "Polygon", "coordinates": a.square(21, 9, 22, 10)}}]}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "approach.geojson")
        self.app = make_engine(fetch=serve(a.feed(lon=21.0)), vatspy_boundaries_url=a.BOUNDARIES_URL,
                               vatspy_dat_url=a.DAT_URL, metar_fallback=False, simaware_boundaries_path=self.path)
        self.app._load_geometry_worker()
        self.app._run_poll_cycle_body()

    def tearDown(self):
        self.tmp.cleanup()

    def health(self):
        return self.app.states["sensor.vatsim_feed_health"][1]

    def test_a_missing_file_is_retried_alone_and_picked_up_once_fixed(self):
        self.assertEqual(self.health()["app_dep_status"], "configured_but_empty")
        self.assertEqual(self.health()["last_simaware_error"], "the configured path does not exist")
        started = []
        self.app._start_loader_thread = lambda target, name: started.append(name)
        self.app._retry_missing_loads({})
        self.assertEqual(started, ["vatsim-simaware-retry"])           # 39d743c: no retry at all
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(self.FEATURE, fh)
        self.app._load_simaware_worker()
        self.app._run_poll_cycle_body()
        self.assertEqual(self.health()["app_dep_status"], "active")
        self.assertIsNone(self.health()["last_simaware_error"])

    def test_it_becomes_a_repair_after_five_minutes_and_clears_when_loaded(self):
        watch = problems.ProblemWatch(started=0.0)
        health = ("healthy", dict(self.health(), last_success_ts=time.time()))
        self.assertNotIn("approach_boundaries_not_loaded", watch.evaluate(0.0, health, True, 0.0))
        raised = watch.evaluate(301.0, health, True, 301.0)
        self.assertEqual(raised.get("approach_boundaries_not_loaded"),  # 39d743c: never raised
                         {"error": "the configured path does not exist"})
        fixed = ("healthy", dict(health[1], app_dep_status="active", last_simaware_error=None))
        self.assertNotIn("approach_boundaries_not_loaded", watch.evaluate(331.0, fixed, True, 331.0))
        self.assertIn("approach_boundaries_not_loaded", watch.healthy)

    def test_no_approach_file_set_is_not_a_problem(self):  # guard
        watch = problems.ProblemWatch(started=0.0)
        health = ("healthy", {"app_dep_status": "disabled", "last_success_ts": 1.0, "timestamp_status": "ok"})
        for t in (0.0, 400.0):
            self.assertNotIn("approach_boundaries_not_loaded", watch.evaluate(t, health, True, t))


def write_navdata(folder, fixes, airports=()):
    with open(os.path.join(folder, "earth_fix.dat"), "w", encoding="utf-8") as fh:
        fh.write("I\n1200 Version\n" + "".join(f"{lat} {lon} {ident} ENRT ZZ\n" for ident, lat, lon in fixes))
    with open(os.path.join(folder, "earth_nav.dat"), "w", encoding="utf-8") as fh:
        fh.write("I\n1200 Version\n")
    with open(os.path.join(folder, "earth_aptmeta.dat"), "w", encoding="utf-8") as fh:
        fh.write("".join(f"{ident} ZZ {lat} {lon} 0\n" for ident, lat, lon in airports))
    with open(os.path.join(folder, "earth_awy.dat"), "w", encoding="utf-8") as fh:
        fh.write("I\n1200 Version\n")


class NavdataRefresh(unittest.TestCase):
    """R53: a refresh that parses to nothing keeps the data that worked, and says so."""

    def test_an_empty_refresh_keeps_the_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            write_navdata(folder, [("FIXAA", 10.0, 20.0)])
            app = make_engine(fetch=serve(a.feed(lon=21.0)), vatspy_boundaries_url=a.BOUNDARIES_URL,
                              vatspy_dat_url=a.DAT_URL, metar_fallback=False, navdata_path=folder)
            app._load_navdata_worker()
            good = app._navdata
            self.assertIn("FIXAA", good.fix_coords)
            write_navdata(folder, [])                                  # files present, nothing usable
            app._load_navdata_worker()
        self.assertIs(app._navdata, good)                              # 39d743c: replaced by an empty one
        self.assertIn("no usable fixes", app._last_navdata_refresh_error)

    def test_a_first_load_that_is_empty_still_reports_empty(self):  # guard
        with tempfile.TemporaryDirectory() as folder:
            write_navdata(folder, [])
            app = make_engine(fetch=serve(a.feed(lon=21.0)), vatspy_boundaries_url=a.BOUNDARIES_URL,
                              vatspy_dat_url=a.DAT_URL, metar_fallback=False, navdata_path=folder)
            app._load_navdata_worker()
        self.assertEqual(app._compute_navdata_status(), "configured_but_empty")


class RouteStart(unittest.TestCase):
    """R54 and R55: the first fix is chosen near the departure; NAT expiry redraws the route."""

    def make(self, folder, payload):
        app = make_engine(fetch=serve(payload), vatspy_boundaries_url=a.BOUNDARIES_URL,
                          vatspy_dat_url=a.DAT_URL, metar_fallback=False, navdata_path=folder)
        app._load_navdata_worker()
        return app

    def test_a_duplicated_first_fix_is_taken_near_the_departure(self):
        with tempfile.TemporaryDirectory() as folder:
            write_navdata(folder, [("DUPEE", 0.0, 0.0), ("DUPEE", 50.0, 50.0), ("NEXTT", 51.0, 51.0)],
                          airports=[("ZZDP", 49.0, 49.0), ("ZZAR", 52.0, 52.0)])
            payload = a.feed(lon=49.5, lat=49.5)
            payload["pilots"][0]["flight_plan"] = {"route": "DUPEE NEXTT", "departure": "ZZDP", "arrival": "ZZAR"}
            app = self.make(folder, payload)
            app._maybe_publish_route(payload["pilots"][0])
        attrs = app.states["sensor.vatsim_flight_route"][1]
        coords = json.loads(attrs["route_geojson"])["coordinates"]
        self.assertEqual(coords[1], [50.0, 50.0])                      # 39d743c: [0.0, 0.0]

    def test_tracks_expiring_with_no_new_snapshot_redraw_the_route(self):
        payload = a.feed(lon=21.0)
        payload["pilots"][0]["flight_plan"] = {"route": "DCT", "departure": "", "arrival": ""}
        app = make_engine(fetch=serve(payload), vatspy_boundaries_url=a.BOUNDARIES_URL, vatspy_dat_url=a.DAT_URL,
                          metar_fallback=False)
        calls = []
        app._publish_route_state = lambda *args, **kwargs: calls.append(args[0])
        status = {"value": "active"}
        app._compute_nat_track_status = lambda: status["value"]
        app._maybe_publish_route(payload["pilots"][0])
        app._maybe_publish_route(payload["pilots"][0])
        self.assertEqual(len(calls), 1)                                # unchanged: not redrawn (guard)
        status["value"] = "expired"
        app._maybe_publish_route(payload["pilots"][0])
        self.assertEqual(len(calls), 2)                                # 39d743c: still 1


class MetarAge(unittest.TestCase):
    """R56 and R58: a report too old to show asks the fallback; METAR text is capped."""

    def worker(self, vatsim_line, awc_rows):
        def fetch(url, timeout, headers=None):
            if "aviationweather" in url:
                fetch.urls.append("awc")
                return json.dumps(awc_rows)
            fetch.urls.append("vatsim")
            return vatsim_line
        fetch.urls = []
        app = make_engine(fetch=fetch, vatspy_boundaries_url=a.BOUNDARIES_URL, vatspy_dat_url=a.DAT_URL)
        results = []
        app.run_in = lambda callback, delay, **kwargs: results.append(kwargs.get("result"))
        app._fetch_metar_worker("ZZDD")
        return fetch.urls, results[0]

    @staticmethod
    def stamp(seconds_ago):
        return time.strftime("%d%H%MZ", time.gmtime(time.time() - seconds_ago))

    def test_a_stale_primary_report_asks_the_fallback(self):
        urls, result = self.worker(f"ZZDD {self.stamp(2 * 3600)} 27010KT 9999 FEW030 15/10 Q1015",
                                   [{"rawOb": f"ZZDD {self.stamp(600)} 27012KT 9999 SCT030 15/10 Q1015",
                                     "obsTime": time.time() - 600}])
        self.assertEqual(urls, ["vatsim", "awc"])                      # 39d743c: vatsim only
        self.assertEqual(result["source"], "metar_awc")

    def test_when_every_report_is_too_old_it_is_not_found_rather_than_ok(self):
        old = self.stamp(3 * 3600)
        _urls, result = self.worker(f"ZZDD {old} 27010KT 9999 FEW030 15/10 Q1015",
                                    [{"rawOb": f"ZZDD {old} 27010KT 9999 FEW030 15/10 Q1015",
                                      "obsTime": time.time() - 3 * 3600}])
        self.assertIsNone(result["raw"])
        self.assertTrue(result["not_found"])                           # 39d743c: ok with nothing shown

    def test_a_fresh_primary_report_is_used_alone(self):  # guard
        urls, result = self.worker(f"ZZDD {self.stamp(600)} 27010KT 9999 FEW030 15/10 Q1015", [])
        self.assertEqual((urls, result["source"]), (["vatsim"], "metar_vatsim"))

    def test_metar_text_is_capped_like_atis_text(self):
        app = make_engine(fetch=serve(a.feed(lon=21.0)), vatspy_boundaries_url=a.BOUNDARIES_URL,
                          vatspy_dat_url=a.DAT_URL)
        app._metar_cache["ZZDD"] = {"source": "metar_vatsim", "raw": "ZZDD " + "X" * 20000,
                                    "observed_ts": time.time(), "flight_category": None, "fetched_at": time.time()}
        app._metar_last_attempt["ZZDD"] = time.time()               # no fetch from this test
        attrs = app._metar_attrs("ZZDD")
        self.assertTrue(attrs["metar_text"].startswith("ZZDD XXX"))
        size = len(json.dumps(attrs["metar_text"], ensure_ascii=False).encode("utf-8"))
        self.assertLessEqual(size, engine.MAX_FEED_TEXT_BYTES)        # 39d743c: about 20,000


class DateLine(unittest.TestCase):
    """R57: a track across the antimeridian meets a boundary the short way."""

    def test_an_eastbound_crossing_of_the_date_line(self):
        sector = geo.boundary_from_geojson({"type": "Polygon", "coordinates": a.square(-180, 5, -178, 15)})
        hit = geo.first_crossing(sector, (179.0, 10.0), (-179.0, 10.0))
        self.assertIsNotNone(hit)
        self.assertAlmostEqual(abs(hit[0]), 180.0, places=6)           # the line itself; 39d743c: -178
        self.assertAlmostEqual(hit[1], 10.0, places=6)

    def test_a_westbound_crossing_meets_a_sector_east_of_the_line(self):
        sector = geo.boundary_from_geojson({"type": "Polygon", "coordinates": a.square(178, 5, 180, 15)})
        hit = geo.first_crossing(sector, (-179.0, 10.0), (179.0, 10.0))
        self.assertAlmostEqual(abs(hit[0]), 180.0, places=6)

    def test_an_ordinary_segment_is_unchanged(self):  # guard
        sector = geo.boundary_from_geojson({"type": "Polygon", "coordinates": a.square(20, 8, 24, 12)})
        self.assertEqual(geo.first_crossing(sector, (18.0, 10.0), (22.0, 10.0)), (20.0, 10.0))


class ReloadKeepsWhatWasSaid(unittest.TestCase):
    """R50, through the rule: the controller that was already covering you is not "online"."""

    def test_the_same_controller_reported_as_became_controlled_again_is_not_new(self):
        before = ("on", {"controller_callsign": "ZZA_CTR", "last_change_reason": "controller_changed"})
        after = ("on", {"controller_callsign": "ZZA_CTR", "last_change_reason": "became_controlled"})
        self.assertFalse(rules.controller_online_started(before, after))   # 39d743c: True

    def test_a_controller_coming_online_is_still_new(self):  # guard
        before = ("off", {"controller_callsign": None, "last_change_reason": "still_uncontrolled"})
        after = ("on", {"controller_callsign": "ZZA_CTR", "last_change_reason": "became_controlled"})
        self.assertTrue(rules.controller_online_started(before, after))


class Docs(unittest.TestCase):
    def test_the_readme_status_line_names_this_version(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn(f"**Status: beta ({const.VERSION}).**", readme)  # 39d743c: said 2.0.0b11

    def test_no_screenshot_of_a_real_flight_is_shipped(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "docs", "images", "dashboard_main.png")))
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            self.assertNotIn("Captured in flight on the author", fh.read())

    def test_the_notices_give_the_fetch_interval(self):
        with open(os.path.join(ROOT, "THIRD_PARTY_NOTICES.md"), encoding="utf-8") as fh:
            notices = fh.read()
        self.assertNotIn("about every 18", notices)
        self.assertRegex(notices, r"every 15 seconds, timed to just after each update")


if __name__ == "__main__":
    unittest.main()
