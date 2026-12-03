"""The advisory frequency for an airport with no ATC (core/advisory.py, its engine wiring, its
repair and tools/build_ctaf.py). Invented airports, callsigns and frequencies only."""
import csv
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scenario as a  # noqa: E402
from _harness import PACKAGE_DIR, ROOT, load, make_engine  # noqa: E402

advisory = load("core.advisory")
problems = load("core.problems")

DAT = ("[FIRs]\nZZAA|Alpha|ZZA|ZZAA\n"
       "[Airports]\n"
       "KZZB|Bravo Field|30.0|-90.0|ZZB|KZZZ|0\n"
       "KZZB|Bravo Approach|30.0|-90.0|Z9B|KZZZ|1\n"
       "ZZAD|Alpha Field|10.0|22.0||ZZAA|0\n"
       "ZZBAD|Broken|north|22.0||ZZAA|0\n")


def ctrl(callsign, facility):
    return {"callsign": callsign, "facility": facility, "frequency": "199.998"}


class Parsing(unittest.TestCase):
    def test_airports_give_own_prefixes_and_pseudo_lines_give_approach_prefixes(self):
        airports, approach = advisory.parse_vatspy_airports(DAT)
        self.assertEqual(airports["KZZB"].prefixes, frozenset({"KZZB", "ZZB"}))
        self.assertEqual((airports["KZZB"].lat, airports["KZZB"].lon), (30.0, -90.0))
        self.assertEqual(approach, {"KZZB": frozenset({"Z9B"})})
        self.assertEqual(airports["ZZAD"].prefixes, frozenset({"ZZAD"}))
        self.assertNotIn("ZZBAD", airports)          # a position that is not a number is skipped

    def test_ctaf_table_normalises_and_refuses_a_file_with_no_rows(self):
        table = advisory.parse_ctaf_table("# comment\ncode,mhz\nzzad,122.7\nZZAE,999\nZZAF,\n")
        self.assertEqual(table, {"ZZAD": "122.700"})
        with self.assertRaises(ValueError):
            advisory.parse_ctaf_table("# only a header\ncode,mhz\n")

    def test_airband_limits(self):
        self.assertEqual(advisory.normalise_mhz("118"), "118.000")
        self.assertEqual(advisory.normalise_mhz("136.975"), "136.975")
        self.assertIsNone(advisory.normalise_mhz("117.95"))
        self.assertIsNone(advisory.normalise_mhz("137.0"))
        self.assertIsNone(advisory.normalise_mhz("x"))


class LocalController(unittest.TestCase):
    def setUp(self):
        self.airports, self.approach = advisory.parse_vatspy_airports(DAT)

    def find(self, *controllers, icao="KZZB"):
        return advisory.local_controller(icao, controllers, self.airports, self.approach)

    def test_tower_under_the_faa_code_counts(self):
        self.assertEqual(self.find(ctrl("ZZB_TWR", 4)), "ZZB_TWR")
        self.assertEqual(self.find(ctrl("ZZB_GND", 3)), "ZZB_GND")
        self.assertEqual(self.find(ctrl("KZZB_DEL", 2)), "KZZB_DEL")

    def test_approach_under_a_pseudo_prefix_counts(self):
        self.assertEqual(self.find(ctrl("Z9B_APP", 5)), "Z9B_APP")

    def test_other_airports_and_other_facilities_do_not_count(self):
        self.assertIsNone(self.find(ctrl("ZZC_TWR", 4), ctrl("ZZB_CTR", 6), ctrl("ZZB_OBS", 0)))
        # A pseudo prefix names an approach, not a tower.
        self.assertIsNone(self.find(ctrl("Z9B_TWR", 4)))

    def test_an_airport_vatspy_does_not_list_drops_the_k(self):
        self.assertEqual(self.find(ctrl("ZZQ_TWR", 4), icao="KZZQ"), "ZZQ_TWR")

    def test_the_answer_does_not_depend_on_feed_order(self):
        self.assertEqual(self.find(ctrl("ZZB_TWR", 4), ctrl("ZZB_GND", 3)), "ZZB_GND")
        self.assertEqual(self.find(ctrl("ZZB_GND", 3), ctrl("ZZB_TWR", 4)), "ZZB_GND")


class Advisory(unittest.TestCase):
    CTAF = {"KZZB": "122.725", "YZZC": "126.625"}

    def test_online(self):
        out = advisory.advisory("KZZB", "ZZB_TWR", True, self.CTAF)
        self.assertEqual((out["airport_atc"], out["airport_atc_callsign"]), ("online", "ZZB_TWR"))
        self.assertIsNone(out["advisory_frequency"])
        self.assertEqual(out["real_world_ctaf"], "122.725")

    def test_offline_outside_a_ctaf_region_is_unicom_with_the_real_ctaf_as_information(self):
        out = advisory.advisory("KZZB", None, True, self.CTAF)
        self.assertEqual(out, {"airport_atc": "offline", "airport_atc_callsign": None,
                               "advisory_frequency": "122.800", "advisory_source": "vatsim_unicom",
                               "real_world_ctaf": "122.725"})

    def test_offline_in_a_ctaf_region_is_the_published_ctaf(self):
        out = advisory.advisory("YZZC", None, True, self.CTAF)
        self.assertEqual((out["advisory_frequency"], out["advisory_source"]), ("126.625", "published_ctaf"))

    def test_a_ctaf_region_airport_missing_from_the_data_gets_no_guess(self):
        out = advisory.advisory("YZZD", None, True, self.CTAF)
        self.assertEqual((out["advisory_frequency"], out["advisory_source"]), (None, "published_ctaf_unknown"))

    def test_without_the_area_check_nobody_found_proves_nothing(self):
        out = advisory.advisory("KZZB", None, False, self.CTAF)
        self.assertEqual(out["airport_atc"], "unknown")
        self.assertIsNone(out["advisory_frequency"])


class Engine(unittest.TestCase):
    """The engine on the shared invented world: ZZAD lies inside the ZZAA square, ZZOF outside
    every square."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctaf_path = os.path.join(self.tmp.name, "ctaf.csv")
        with open(self.ctaf_path, "w", encoding="utf-8") as fh:
            fh.write("code,mhz\nZZOF,122.725\n")
        self.payload = a.feed(23.0, controllers=())
        self.app = make_engine(fetch=self._fetch, vatspy_boundaries_url=a.BOUNDARIES_URL,
                               vatspy_dat_url=a.DAT_URL, metar_fallback=False,
                               ctaf_table_path=self.ctaf_path)

    def _fetch(self, url, timeout, headers=None):
        return a.serve(url, self.payload)

    def load(self):
        self.app._load_geometry_worker()

    def attrs(self, icao, controllers=()):
        self.app._last_controllers_all = list(controllers)
        return self.app._advisory_attrs(icao)

    def test_centre_covering_the_field_counts_as_atc(self):
        self.load()
        out = self.attrs("ZZAD", [ctrl("ZZA_CTR", 6)])
        self.assertEqual((out["airport_atc"], out["airport_atc_callsign"]), ("online", "ZZA_CTR"))

    def test_a_centre_elsewhere_does_not(self):
        self.load()
        out = self.attrs("ZZOF", [ctrl("ZZA_CTR", 6)])
        self.assertEqual(out["airport_atc"], "offline")
        self.assertEqual((out["advisory_frequency"], out["real_world_ctaf"]), ("122.800", "122.725"))

    def test_a_tower_is_seen_although_coverage_ignores_towers(self):
        self.load()
        out = self.attrs("ZZAD", [ctrl("ZZAD_TWR", 4)])
        self.assertEqual(out["airport_atc_callsign"], "ZZAD_TWR")

    def test_boundaries_not_loaded_is_unknown_not_offline(self):
        out = self.attrs("ZZOF")
        self.assertEqual(out["airport_atc"], "unknown")
        self.assertIsNone(out["advisory_frequency"])

    def test_an_airport_with_no_known_position_is_unknown(self):
        self.load()
        self.assertEqual(self.attrs("ZZNO")["airport_atc"], "unknown")

    def test_the_destination_sensor_carries_it_and_a_poll_reads_every_facility(self):
        self.load()
        self.app.get_state = lambda entity_id=None, **k: "ZZOF" if entity_id.startswith("input_text") else None
        self.payload["controllers"] = [ctrl("ZZOF_TWR", 4)]
        self.app._run_poll_cycle_body()
        state, attrs = self.app.states["sensor.vatsim_destination"]
        self.assertEqual(state, "selected")
        self.assertEqual(attrs["airport_atc_callsign"], "ZZOF_TWR")
        self.payload["controllers"] = []
        self.app._run_poll_cycle_body()
        _, attrs = self.app.states["sensor.vatsim_destination"]
        self.assertEqual((attrs["airport_atc"], attrs["advisory_frequency"]), ("offline", "122.800"))

    def test_the_keys_are_always_published(self):
        self.app._publish_destination_state("no_destination", {})
        _, attrs = self.app.states["sensor.vatsim_destination"]
        for key in ("airport_atc", "airport_atc_callsign", "advisory_frequency", "advisory_source",
                    "real_world_ctaf"):
            self.assertIn(key, attrs)

    def test_health_reports_the_data(self):
        self.load()
        self.app._publish_feed_health(load("core.engine").FeedHealth.HEALTHY, 0.0)
        _, health = self.app.states["sensor.vatsim_feed_health"]
        self.assertEqual((health["advisory_data_status"], health["ctaf_code_count"]), ("ready", 1))
        self.assertIsNone(health["last_advisory_error"])

    def test_an_unreadable_table_is_reported_and_unicom_still_works(self):
        os.remove(self.ctaf_path)
        self.load()
        self.app._publish_feed_health(load("core.engine").FeedHealth.HEALTHY, 0.0)
        _, health = self.app.states["sensor.vatsim_feed_health"]
        self.assertEqual(health["advisory_data_status"], "error")
        self.assertIn("CTAF table", health["last_advisory_error"])
        out = self.attrs("ZZOF")
        self.assertEqual((out["advisory_frequency"], out["real_world_ctaf"]), ("122.800", None))

    def test_vatspy_without_airports_is_reported(self):
        original = a.DAT
        a.DAT = original.split("[Airports]")[0]
        self.addCleanup(setattr, a, "DAT", original)
        self.load()
        self.assertEqual(self.app._compute_advisory_data_status(), "error")
        self.assertIn("airports", self.app._last_advisory_error)


class Repair(unittest.TestCase):
    HEALTHY = {"last_success_ts": 1.0, "consecutive_failures": 0, "timestamp_status": "ok",
               "geometry_status": "ready", "navdata_status": "disabled", "metar_status": "idle"}

    def test_raised_after_the_hold_and_seen_fixed_when_ready(self):
        watch = problems.ProblemWatch(started=0.0)
        broken = dict(self.HEALTHY, advisory_data_status="error", last_advisory_error="CTAF table: gone")
        self.assertNotIn("advisory_data_not_loaded", watch.evaluate(0.0, ("healthy", broken), False, 0.0))
        raised = watch.evaluate(301.0, ("healthy", broken), False, 301.0)
        self.assertEqual(raised["advisory_data_not_loaded"], {"error": "CTAF table: gone"})
        fixed = dict(self.HEALTHY, advisory_data_status="ready")
        self.assertNotIn("advisory_data_not_loaded", watch.evaluate(331.0, ("healthy", fixed), False, 331.0))
        self.assertIn("advisory_data_not_loaded", watch.healthy)

    def test_loading_is_not_a_fault(self):
        watch = problems.ProblemWatch(started=0.0)
        loading = dict(self.HEALTHY, advisory_data_status="loading")
        for t in (0.0, 3600.0):
            self.assertNotIn("advisory_data_not_loaded", watch.evaluate(t, ("healthy", loading), False, t))
        self.assertNotIn("advisory_data_not_loaded", watch.healthy)


class BuildTool(unittest.TestCase):
    AIRPORTS = [("ZZA1", "small_airport", "", ""), ("ZZA2", "small_airport", "", ""),
                ("ZZA3", "small_airport", "", ""), ("ZZA4", "closed", "", ""),
                ("ZZA5", "small_airport", "", ""), ("Z06", "small_airport", "", "KZ06"),
                ("ZZA6", "small_airport", "", "")]
    FREQUENCIES = [("ZZA1", "UNIC", "122.95"), ("ZZA1", "CTAF", "122.7"),      # CTAF wins
                   ("ZZA2", "CTAF", "122.8"), ("ZZA2", "CTAF", "123.0"),       # two: left out
                   ("ZZA3", "CTAF", "1122.8"),                                 # out of band: left out
                   ("ZZA4", "CTAF", "122.9"),                                  # closed: left out
                   ("ZZA5", "TWR", "118.3"),                                   # not a CTAF
                   ("Z06", "UNIC", "123.05"),
                   ("ZZA6", "CTAF", "122.9"), ("ZZA6", "CTAF", "1229")]       # one typo: all left out

    def build(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: [os.remove(os.path.join(tmp, f)) for f in os.listdir(tmp)] and os.rmdir(tmp))
        with open(os.path.join(tmp, "airports.csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["ident", "type", "icao_code", "gps_code"])
            w.writerows(self.AIRPORTS)
        with open(os.path.join(tmp, "airport-frequencies.csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["airport_ident", "type", "frequency_mhz"])
            w.writerows(self.FREQUENCIES)
        out = os.path.join(tmp, "ctaf.csv")
        subprocess.run([sys.executable, "-B", os.path.join(ROOT, "tools", "build_ctaf.py"), tmp, out],
                       check=True, capture_output=True, text=True)
        with open(out, encoding="utf-8") as fh:
            return fh.read()

    def test_choices(self):
        text = self.build()
        self.assertEqual(advisory.parse_ctaf_table(text),
                         {"ZZA1": "122.700", "Z06": "123.050", "KZ06": "123.050"})
        self.assertEqual(text, self.build())        # deterministic

    def test_the_shipped_table_parses(self):
        with open(os.path.join(PACKAGE_DIR, "data", "ctaf.csv"), encoding="utf-8") as fh:
            table = advisory.parse_ctaf_table(fh.read())
        self.assertGreater(len(table), 5000)


if __name__ == "__main__":
    unittest.main()
