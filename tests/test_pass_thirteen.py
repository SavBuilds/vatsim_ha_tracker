"""Review pass 13 (2.0.0b16 and 2.0.0b17, a52b5c0), fixed in 2.0.0b18: the boundary and naming
findings. The reload findings (R60 to R62) are in test_pass_twelve_reload.py. Each test fails
on a52b5c0 unless marked as a guard. All data is invented."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _harness import load, make_engine  # noqa: E402
import scenario as a  # noqa: E402

geo = load("geo")

FEATURE = {"type": "FeatureCollection", "features": [
    {"type": "Feature", "properties": {"id": "ZZT", "prefix": ["ZZT"], "name": "Example Approach"},
     "geometry": {"type": "Polygon", "coordinates": a.square(21, 9, 22, 10)}}]}


def serve(payload):
    return lambda url, timeout, headers=None: a.serve(url, payload)


class ApproachRetry(unittest.TestCase):
    """R63: the approach-file retry and a full boundary load running at the same time."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "approach.geojson")
        self.app = make_engine(fetch=serve(a.feed(lon=21.0)), vatspy_boundaries_url=a.BOUNDARIES_URL,
                               vatspy_dat_url=a.DAT_URL, metar_fallback=False, simaware_boundaries_path=self.path)
        self.app._load_geometry_worker()                 # no file yet: centres only

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, document):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(document if isinstance(document, str) else json.dumps(document))

    def test_a_retry_finished_after_a_newer_full_load_is_dropped(self):
        self.write(FEATURE)
        held = []
        apply = self.app._apply_simaware_features
        self.app.run_in = lambda cb, delay, **kw: held.append(kw) if cb == apply else cb(kw)
        self.app._load_simaware_worker()                 # read the file, result not yet applied
        os.remove(self.path)
        self.app._load_geometry_worker()                 # newer: the file is gone
        apply(held[0])                                   # the retry's result lands last
        self.assertEqual(self.app._geometry.tracon_features, ())   # a52b5c0: the removed file's boundary
        self.assertEqual(self.app._last_simaware_error, "the configured path does not exist")

    def test_each_load_reports_what_it_read(self):
        self.write("{ not json")
        full_read = self.app._fetch_and_parse_simaware

        def full_then_retry(*args):
            # The retry runs between the full load's read and its swap, on the fixed file.
            result = full_read(*args)
            self.write(FEATURE)
            self.app._load_simaware_worker()
            return result

        self.app._fetch_and_parse_simaware = full_then_retry
        self.app._load_geometry_worker()
        # The snapshot in use is the full load's, read from the broken file: its own report.
        self.assertEqual(self.app._geometry.simaware_load_issue_count, 1)          # a52b5c0: 0
        self.assertTrue(str(self.app._last_simaware_error).startswith("approach.geojson: "))  # a52b5c0: None

    def test_geometry_versions_are_never_reused(self):  # guard
        self.write(FEATURE)
        seen = {self.app._geometry.version}
        self.app._load_simaware_worker()
        seen.add(self.app._geometry.version)
        self.app._load_geometry_worker()
        seen.add(self.app._geometry.version)
        self.assertEqual(len(seen), 3)


class FlightServiceStation(unittest.TestCase):
    """R64: an FSS covering you was named as a centre."""

    def test_an_fss_is_named_radio_and_reported_as_fss(self):
        payload = a.feed(lon=21.0, controllers=())
        payload["controllers"] = [{"callsign": "ZZA_FSS", "facility": 1, "frequency": "130.000"}]
        app = make_engine(fetch=serve(payload), vatspy_boundaries_url=a.BOUNDARIES_URL,
                          vatspy_dat_url=a.DAT_URL, metar_fallback=False)
        app._load_geometry_worker()
        for _ in range(4):
            app._run_poll_cycle_body()
        coverage = app.states["binary_sensor.vatsim_atc_coverage"][1]
        self.assertEqual((coverage["controller_callsign"], coverage["controller_name"], coverage["mode"]),
                         ("ZZA_FSS", "Alpha Radio", "FSS"))                 # a52b5c0: Alpha Center, CTR

    def test_a_centre_is_still_a_centre(self):  # guard
        app = make_engine(fetch=serve(a.feed(lon=21.0)), vatspy_boundaries_url=a.BOUNDARIES_URL,
                          vatspy_dat_url=a.DAT_URL, metar_fallback=False)
        app._load_geometry_worker()
        for _ in range(4):
            app._run_poll_cycle_body()
        coverage = app.states["binary_sensor.vatsim_atc_coverage"][1]
        self.assertEqual((coverage["controller_name"], coverage["mode"]), ("Alpha Center", "CTR"))


class Antimeridian(unittest.TestCase):
    """R65: an outline drawn across the antimeridian (179.5, then -179.5)."""

    ACROSS = {"type": "Polygon", "coordinates": [[[179, 10], [-179, 10], [-179, 12], [179, 12], [179, 10]]]}

    def setUp(self):
        self.box = geo.boundary_from_geojson(self.ACROSS)

    def test_inside_on_both_sides_of_the_line(self):
        for lon in (179.5, -179.5, 180.0, -180.0):
            self.assertTrue(self.box.covers(lon, 11.0), lon)               # a52b5c0: False
        for lon in (0.0, 178.0, -178.0):
            self.assertFalse(self.box.covers(lon, 11.0), lon)              # a52b5c0: True for 0

    def test_a_track_meets_the_near_edge_from_either_side(self):
        self.assertEqual(geo.first_crossing(self.box, (178.0, 11.0), (178.9, 11.0)), None)
        self.assertEqual(geo.first_crossing(self.box, (178.0, 11.0), (179.5, 11.0)), (179.0, 11.0))
        self.assertEqual(geo.first_crossing(self.box, (-178.0, 11.0), (-179.5, 11.0)), (-179.0, 11.0))
        self.assertEqual(geo.first_crossing(self.box, (170.0, 11.0), (-170.0, 11.0)), (179.0, 11.0))
        # Nowhere near: an edge taken as running round the globe used to be met here.
        self.assertIsNone(geo.first_crossing(self.box, (0.0, 9.0), (1.0, 13.0)))     # a52b5c0: met

    def test_an_outline_away_from_the_line_is_unchanged(self):  # guard
        box = geo.boundary_from_geojson({"type": "Polygon", "coordinates": a.square(10, 10, 12, 12)})
        self.assertEqual(box.bbox, (10.0, 10.0, 12.0, 12.0))
        self.assertTrue(box.covers(11.0, 11.0))
        self.assertFalse(box.covers(-349.0, 11.0))
        self.assertEqual(geo.first_crossing(box, (9.0, 11.0), (13.0, 11.0)), (10.0, 11.0))


if __name__ == "__main__":
    unittest.main()


class PassFourteen(unittest.TestCase):
    """Review pass 14 (2.0.0b18, 699202c). Each fails on 699202c unless marked as a guard."""

    def test_r70_a_ring_round_a_pole_stays_closed(self):
        ring = [[-135, 75], [-45, 80], [45, 85], [135, 80], [-135, 75]]
        box = geo.boundary_from_geojson({"type": "Polygon", "coordinates": [ring]})
        for tolerance in (0.0, 0.01):
            out = geo.boundary_to_geojson(box, tolerance)["coordinates"][0]
            self.assertEqual(out[0], out[-1], tolerance)             # 699202c: (-135, 75) .. (225, 75)

    def test_r66_health_is_published_before_the_first_coverage(self):  # guard for the R66 rule
        # The R66 hold reads approach status from health, so health must come first.
        app = make_engine(fetch=serve(a.feed(lon=21.0)), vatspy_boundaries_url=a.BOUNDARIES_URL,
                          vatspy_dat_url=a.DAT_URL, metar_fallback=False)
        app._load_geometry_worker()
        for _ in range(4):
            app._run_poll_cycle_body()
        order = [w[0] for w in app.writes]
        first_coverage = order.index("binary_sensor.vatsim_atc_coverage")
        self.assertIn("sensor.vatsim_feed_health", order[:first_coverage])
