"""The advisory frequency for an airport with no ATC (core/advisory.py, its engine wiring and
its repairs). Invented airports, callsigns and frequencies only."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scenario as a  # noqa: E402
from _harness import PACKAGE_DIR, ROOT, load, make_engine  # noqa: E402

advisory = load("core.advisory")
problems = load("core.problems")
engine_mod = load("core.engine")

DAT = ("[FIRs]\nZZAA|Alpha|ZZA|ZZAA\n"
       "[Airports]\n"
       "KZZB|Bravo Field|30.0|-90.0|ZZB|KZZZ|0\n"
       "KZZB|Bravo Approach|30.0|-90.0|Z9B|KZZZ|1\n"
       "ZZAD|Alpha Field|10.0|22.0||ZZAA|0\n"
       "ZZBAD|Broken|north|22.0||ZZAA|0\n")


def ctrl(callsign, facility):
    return {"callsign": callsign, "facility": facility, "frequency": "199.998"}


def stations(*rows):
    """A VATSIM AIP stations answer: rows of (callsign, frequency, ctaf)."""
    return json.dumps({"data": [{"callsign": c, "name": c, "frequency": f, "ctaf": t} for c, f, t in rows]})


class Parsing(unittest.TestCase):
    def test_airports_give_own_prefixes_and_pseudo_lines_give_approach_prefixes(self):
        airports, approach = advisory.parse_vatspy_airports(DAT)
        self.assertEqual(airports["KZZB"].prefixes, frozenset({"KZZB", "ZZB"}))
        self.assertEqual((airports["KZZB"].lat, airports["KZZB"].lon), (30.0, -90.0))
        self.assertEqual(approach, {"KZZB": frozenset({"Z9B"})})
        self.assertEqual(airports["ZZAD"].prefixes, frozenset({"ZZAD"}))
        self.assertNotIn("ZZBAD", airports)          # a position that is not a number is skipped

    def test_the_flagged_station_is_the_ctaf(self):
        text = stations(("ZZB_CTR", "127.125", False), ("ZZB_TWR", "123.075", True), ("ZZB_GND", "121.625", False))
        self.assertEqual(advisory.parse_aip_stations(text), advisory.AipCtaf("123.075", "ZZB_TWR"))

    def test_a_number_frequency_is_read_too(self):
        text = json.dumps({"data": [{"callsign": "zzb_twr", "frequency": 123.1, "ctaf": True}]})
        self.assertEqual(advisory.parse_aip_stations(text), advisory.AipCtaf("123.100", "ZZB_TWR"))

    def test_no_flagged_station_or_no_stations_is_no_ctaf(self):
        self.assertEqual(advisory.parse_aip_stations(stations(("ZZB_TWR", "123.075", False))), advisory.NO_CTAF)
        self.assertEqual(advisory.parse_aip_stations('{"data": []}'), advisory.NO_CTAF)

    def test_a_row_that_is_not_a_station_is_an_error_not_no_ctaf(self):
        # R71: each of these used to read as "no CTAF" and give 122.800.
        for text in ('{"data": null}', '{"data": [null]}', '{"data": [{}]}', '{"data": ["ZZB_TWR"]}',
                     stations(("ZZB_TWR", "123.075", "true")), stations(("ZZB_TWR", "123.075", None))):
            with self.assertRaises(ValueError, msg=text):
                advisory.parse_aip_stations(text)
        # One bad row spoils the answer even when another row is fine.
        text = json.dumps({"data": [{"callsign": "ZZB_GND", "frequency": "121.625", "ctaf": False}, None]})
        with self.assertRaises(ValueError):
            advisory.parse_aip_stations(text)

    def test_two_flagged_stations_give_the_same_answer_in_any_order(self):
        rows = [("ZZB_TWR", "123.075", True), ("ZZB_A_TWR", "124.225", True)]
        want = advisory.AipCtaf("124.225", "ZZB_A_TWR")
        self.assertEqual(advisory.parse_aip_stations(stations(*rows)), want)
        self.assertEqual(advisory.parse_aip_stations(stations(*reversed(rows))), want)

    def test_another_shape_is_an_error_not_no_ctaf(self):
        for text in ('[]', '{"stations": []}', '{"data": {"x": 1}}', 'not json'):
            with self.assertRaises(ValueError, msg=text):
                advisory.parse_aip_stations(text)

    def test_a_flagged_station_with_no_usable_frequency_is_an_error(self):
        for freq in (None, "", "199.998", "x"):
            with self.assertRaises(ValueError, msg=freq):
                advisory.parse_aip_stations(stations(("ZZB_TWR", freq, True)))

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
    CTAF = advisory.AipCtaf("123.075", "ZZB_TWR")

    def test_online(self):
        out = advisory.advisory("KZZB", "ZZB_TWR", True, self.CTAF)
        self.assertEqual((out["airport_atc"], out["airport_atc_callsign"]), ("online", "ZZB_TWR"))
        self.assertIsNone(out["advisory_frequency"])
        self.assertEqual((out["ctaf_frequency"], out["ctaf_station"]), ("123.075", "ZZB_TWR"))

    def test_offline_with_a_ctaf_is_the_ctaf(self):
        out = advisory.advisory("KZZB", None, True, self.CTAF)
        self.assertEqual(out, {"airport_atc": "offline", "airport_atc_callsign": None,
                               "advisory_frequency": "123.075", "advisory_source": "vatsim_ctaf",
                               "ctaf_frequency": "123.075", "ctaf_station": "ZZB_TWR"})

    def test_offline_with_no_ctaf_listed_is_unicom(self):
        out = advisory.advisory("KZZB", None, True, advisory.NO_CTAF)
        self.assertEqual((out["advisory_frequency"], out["advisory_source"]), ("122.800", "vatsim_unicom"))
        self.assertIsNone(out["ctaf_frequency"])

    def test_offline_before_vatsim_answers_gets_no_guess(self):
        out = advisory.advisory("KZZB", None, True, None)
        self.assertEqual((out["airport_atc"], out["advisory_frequency"], out["advisory_source"]),
                         ("offline", None, "unknown"))

    def test_without_the_area_check_nobody_found_proves_nothing(self):
        out = advisory.advisory("KZZB", None, False, self.CTAF)
        self.assertEqual(out["airport_atc"], "unknown")
        self.assertIsNone(out["advisory_frequency"])

    def test_in_use_only_near_an_airport_with_no_atc(self):
        self.assertEqual(advisory.advisory_in_use("offline", 10.0), "on")
        self.assertEqual(advisory.advisory_in_use("offline", 10.1), "off")
        self.assertEqual(advisory.advisory_in_use("offline", None), "off")
        self.assertEqual(advisory.advisory_in_use("online", 1.0), "off")
        self.assertEqual(advisory.advisory_in_use("unknown", 1.0), "off")


class Engine(unittest.TestCase):
    """The engine on the shared invented world: ZZAD lies inside the ZZAA square, ZZOF outside
    every square. VATSIM's AIP lists a CTAF for ZZOF and nothing for ZZNC."""

    AIP = {"ZZOF": stations(("ZZOF_TWR", "123.075", True), ("ZZOF_GND", "121.625", False)),
           "ZZAD": stations(("ZZAD_TWR", "124.225", True))}

    def setUp(self):
        self.payload = a.feed(23.0, controllers=())
        self.aip_calls = []
        self.aip_fail = None
        self.app = make_engine(fetch=self._fetch, vatspy_boundaries_url=a.BOUNDARIES_URL,
                               vatspy_dat_url=a.DAT_URL, metar_fallback=False, aip_lookup=True)
        self.threads = []
        # Loader threads are collected and run by run_threads(), as a real thread would run
        # them after the publish that started them.
        self.app._start_loader_thread = lambda target, name: self.threads.append((name, target)) or object()

    def _fetch(self, url, timeout, headers=None):
        prefix = "https://my.vatsim.net/api/v2/aip/airports/"
        if url.startswith(prefix):
            icao = url[len(prefix):].split("/")[0]
            self.aip_calls.append(icao)
            if self.aip_fail:
                raise self.aip_fail
            if icao not in self.AIP:
                raise engine_mod.FetchError("404, message='Not Found'", kind="ClientResponseError", status=404)
            return self.AIP[icao]
        return a.serve(url, self.payload)

    def run_threads(self):
        while self.threads:
            self.threads.pop(0)[1]()

    def load(self):
        self.app._load_geometry_worker()

    def attrs(self, icao, controllers=()):
        self.app._last_controllers_all = list(controllers)
        return self.app._advisory_attrs(icao)

    def test_centre_covering_the_field_counts_as_atc(self):
        self.load()
        out = self.attrs("ZZAD", [ctrl("ZZA_CTR", 6)])
        self.assertEqual((out["airport_atc"], out["airport_atc_callsign"]), ("online", "ZZA_CTR"))

    def test_a_centre_elsewhere_does_not_and_the_ctaf_arrives_after_the_lookup(self):
        self.load()
        out = self.attrs("ZZOF", [ctrl("ZZA_CTR", 6)])
        self.assertEqual((out["airport_atc"], out["advisory_frequency"], out["advisory_source"]),
                         ("offline", None, "unknown"))
        self.run_threads()
        out = self.attrs("ZZOF", [ctrl("ZZA_CTR", 6)])
        self.assertEqual((out["advisory_frequency"], out["advisory_source"], out["ctaf_station"]),
                         ("123.075", "vatsim_ctaf", "ZZOF_TWR"))

    def test_an_airport_the_aip_does_not_list_is_unicom(self):
        self.load()
        self.attrs("ZZNC")
        self.run_threads()
        self.assertEqual(self.app._aip_cache["ZZNC"][0], advisory.NO_CTAF)
        self.assertEqual(self.app._compute_aip_status(engine_mod.time.monotonic()), "ok")

    def test_one_lookup_per_airport_while_cached(self):
        self.load()
        for _ in range(3):
            self.attrs("ZZOF")
            self.run_threads()
            # Past the retry wait too: a fresh answer alone must stop the next lookup.
            self.app._aip_last_attempt["ZZOF"] -= engine_mod.AIP_RETRY_SECONDS
        self.assertEqual(self.aip_calls, ["ZZOF"])
        # Six hours later it is asked again.
        icao_entry = self.app._aip_cache["ZZOF"]
        self.app._aip_cache["ZZOF"] = (icao_entry[0], icao_entry[1] - engine_mod.AIP_CACHE_SECONDS)
        self.app._aip_last_attempt["ZZOF"] -= engine_mod.AIP_CACHE_SECONDS
        self.attrs("ZZOF")
        self.run_threads()
        self.assertEqual(self.aip_calls, ["ZZOF", "ZZOF"])

    def test_a_lookup_in_flight_is_not_started_twice_unless_it_is_stuck(self):
        self.load()
        self.attrs("ZZOF")
        # A slow answer, past the retry wait: still in flight, so not started again.
        self.app._aip_last_attempt["ZZOF"] -= engine_mod.AIP_RETRY_SECONDS
        self.attrs("ZZOF")
        self.assertEqual(len(self.threads), 1)
        self.app._aip_inflight["ZZOF"] -= engine_mod.AIP_INFLIGHT_STALE_SECONDS + 1
        self.attrs("ZZOF")
        self.assertEqual(len(self.threads), 2)

    def test_a_failed_lookup_is_reported_retried_later_and_gives_no_frequency(self):
        self.load()
        self.aip_fail = engine_mod.FetchError("503, message='Service Unavailable'", kind="ClientResponseError", status=503)
        self.attrs("ZZOF")
        self.run_threads()
        out = self.attrs("ZZOF")
        self.assertEqual((out["advisory_frequency"], out["advisory_source"]), (None, "unknown"))
        self.assertEqual(self.app._compute_aip_status(engine_mod.time.monotonic()), "error")
        self.assertIn("ZZOF", self.app._aip_current_result()[1])
        self.assertEqual(self.threads, [])             # not again on the next publish
        self.app._aip_last_attempt["ZZOF"] -= engine_mod.AIP_RETRY_SECONDS
        self.aip_fail = None
        self.attrs("ZZOF")
        self.run_threads()
        self.assertEqual(self.attrs("ZZOF")["advisory_frequency"], "123.075")
        self.assertIsNone(self.app._aip_current_result()[1])

    def test_a_failed_refresh_keeps_the_last_answer(self):
        self.load()
        self.attrs("ZZOF")
        self.run_threads()
        entry = self.app._aip_cache["ZZOF"]
        self.app._aip_cache["ZZOF"] = (entry[0], entry[1] - engine_mod.AIP_CACHE_SECONDS)
        self.app._aip_last_attempt["ZZOF"] -= engine_mod.AIP_CACHE_SECONDS
        self.aip_fail = engine_mod.FetchError("timeout", kind="ReadTimeout", is_timeout=True)
        self.attrs("ZZOF")
        self.run_threads()
        self.assertEqual(self.attrs("ZZOF")["advisory_frequency"], "123.075")

    def test_an_unreadable_answer_is_an_error_not_unicom(self):
        self.load()
        self.AIP = dict(self.AIP, ZZOF='{"unexpected": true}')
        self.attrs("ZZOF")
        self.run_threads()
        self.assertEqual(self.attrs("ZZOF")["advisory_source"], "unknown")
        self.assertIn("unreadable", self.app._aip_current_result()[1])

    def test_a_null_row_through_the_engine_is_unknown_not_unicom(self):
        self.load()
        self.AIP = dict(self.AIP, ZZOF='{"data": [null]}')
        self.attrs("ZZOF")
        self.run_threads()
        self.assertEqual(self.attrs("ZZOF")["advisory_source"], "unknown")
        self.assertEqual(self.app._compute_aip_status(engine_mod.time.monotonic()), "error")

    def test_health_follows_the_airport_shown_not_an_old_failure(self):
        # R73: ZZOF answered, ZZBX failed; showing ZZOF again must read ok, with no error.
        self.load()
        self.attrs("ZZOF")
        self.run_threads()
        self.aip_fail = engine_mod.FetchError("503", kind="ClientResponseError", status=503)
        self.attrs("ZZBX")
        self.run_threads()
        now = engine_mod.time.monotonic()
        self.assertEqual(self.app._compute_aip_status(now), "error")
        self.attrs("ZZOF")
        self.assertEqual(self.app._compute_aip_status(now), "ok")
        self.app._publish_feed_health(engine_mod.FeedHealth.HEALTHY, 0.0)
        _, health = self.app.states["sensor.vatsim_feed_health"]
        self.assertEqual((health["aip_status"], health.get("last_aip_error")), ("ok", None))

    def test_old_airports_are_forgotten(self):
        # R74: answers older than the cache time go, and never more than AIP_MAX_AIRPORTS remain.
        self.load()
        self.AIP = {f"ZZ{i:02d}": stations(("X_TWR", "123.075", True)) for i in range(12)}
        for i in range(12):
            self.attrs(f"ZZ{i:02d}")
            self.run_threads()
        self.assertEqual(len(self.app._aip_cache), 12)
        old = engine_mod.AIP_CACHE_SECONDS + 1
        for i in range(6):
            code = f"ZZ{i:02d}"
            self.app._aip_cache[code] = (self.app._aip_cache[code][0], self.app._aip_cache[code][1] - old)
            self.app._aip_last_attempt[code] -= old
        # A new answer prunes on its own; no separate call needed.
        self.AIP["ZZ12"] = stations(("X_TWR", "123.075", True))
        self.attrs("ZZ12")
        self.run_threads()
        self.assertEqual(sorted(self.app._aip_cache), [f"ZZ{i:02d}" for i in range(6, 13)])
        self.assertEqual(sorted(self.app._aip_last_attempt), sorted(self.app._aip_cache))
        self.assertEqual(sorted(self.app._aip_results), sorted(self.app._aip_cache))
        original = engine_mod.AIP_MAX_AIRPORTS
        engine_mod.AIP_MAX_AIRPORTS = 3
        self.addCleanup(setattr, engine_mod, "AIP_MAX_AIRPORTS", original)
        self.attrs("ZZ06")      # the oldest left, shown again from the cache
        self.app._prune_aip(engine_mod.time.monotonic())
        self.assertEqual(len(self.app._aip_cache), 3)
        self.assertIn("ZZ06", self.app._aip_cache)     # the airport shown now is kept

    def test_status_goes_idle_when_no_lookup_is_wanted(self):
        self.assertEqual(self.app._compute_aip_status(0.0), "idle")
        self.load()
        self.attrs("ZZOF")
        now = engine_mod.time.monotonic()
        self.assertEqual(self.app._compute_aip_status(now), "pending")
        self.assertEqual(self.app._compute_aip_status(now + engine_mod.AIP_IDLE_AFTER_SECONDS + 1), "idle")

    def test_switched_off_there_is_no_lookup(self):
        self.app.aip_lookup = False
        self.load()
        self.assertEqual(self.attrs("ZZOF")["advisory_source"], "unknown")
        self.assertEqual(self.threads, [])
        self.assertEqual(self.app._compute_aip_status(0.0), "disabled")

    def test_a_bad_code_is_not_looked_up(self):
        self.load()
        self.attrs("ZZ/OF")
        self.assertEqual(self.threads, [])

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
        self.run_threads()
        self.payload["controllers"] = []
        self.app._run_poll_cycle_body()
        _, attrs = self.app.states["sensor.vatsim_destination"]
        self.assertEqual((attrs["airport_atc"], attrs["advisory_frequency"]), ("offline", "123.075"))

    def test_a_lookup_result_republishes_the_card(self):
        self.load()
        self.app.get_state = lambda entity_id=None, **k: "ZZOF" if entity_id.startswith("input_text") else None
        self.app._run_poll_cycle_body()
        _, attrs = self.app.states["sensor.vatsim_destination"]
        self.assertEqual(attrs["advisory_source"], "unknown")
        self.run_threads()      # no poll in between: the result itself must publish
        _, attrs = self.app.states["sensor.vatsim_destination"]
        self.assertEqual(attrs["advisory_source"], "vatsim_ctaf")

    def test_the_keys_are_always_published(self):
        self.app._publish_destination_state("no_destination", {})
        _, attrs = self.app.states["sensor.vatsim_destination"]
        for key in ("airport_atc", "airport_atc_callsign", "advisory_frequency", "advisory_source",
                    "ctaf_frequency", "ctaf_station"):
            self.assertIn(key, attrs)
        self.assertEqual(attrs["advisory_in_use"], "off")

    def test_in_use_near_an_airport_whose_frequency_is_not_known_yet(self):
        # R72: on with no frequency, so the dashboard can say "not known" instead of 122.800.
        self.app._publish_destination_state("in_range", {
            "airport_atc": "offline", "advisory_frequency": None, "advisory_source": "unknown", "distance_nm": 4.0})
        attrs = self.app.states["sensor.vatsim_destination"][1]
        self.assertEqual((attrs["advisory_in_use"], attrs["advisory_frequency"]), ("on", None))

    def test_in_use_follows_the_distance_on_the_sensor(self):
        self.app._publish_destination_state("in_range", {
            "airport_atc": "offline", "advisory_frequency": "123.075", "distance_nm": 4.0})
        self.assertEqual(self.app.states["sensor.vatsim_destination"][1]["advisory_in_use"], "on")
        self.app._publish_destination_state("in_range", {
            "airport_atc": "offline", "advisory_frequency": "123.075", "distance_nm": 40.0})
        self.assertEqual(self.app.states["sensor.vatsim_destination"][1]["advisory_in_use"], "off")

    def test_health_reports_the_data(self):
        self.load()
        self.attrs("ZZOF")
        self.run_threads()
        self.app._publish_feed_health(engine_mod.FeedHealth.HEALTHY, 0.0)
        _, health = self.app.states["sensor.vatsim_feed_health"]
        self.assertEqual((health["advisory_data_status"], health["aip_status"]), ("ready", "ok"))
        self.assertIsNone(health["last_advisory_error"])
        self.assertNotIn("ctaf_code_count", health)

    def test_vatspy_without_airports_is_reported(self):
        original = a.DAT
        a.DAT = original.split("[Airports]")[0]
        self.addCleanup(setattr, a, "DAT", original)
        self.load()
        self.assertEqual(self.app._compute_advisory_data_status(), "error")
        self.assertIn("airports", self.app._last_advisory_error)


class HostStatus(unittest.TestCase):
    def test_fetch_error_carries_the_http_status(self):
        self.assertEqual(engine_mod.FetchError("x", status=404).status, 404)
        self.assertIsNone(engine_mod.FetchError("x").status)


class Repair(unittest.TestCase):
    HEALTHY = {"last_success_ts": 1.0, "consecutive_failures": 0, "timestamp_status": "ok",
               "geometry_status": "ready", "navdata_status": "disabled", "metar_status": "idle"}

    def test_raised_after_the_hold_and_seen_fixed_when_ready(self):
        watch = problems.ProblemWatch(started=0.0)
        broken = dict(self.HEALTHY, advisory_data_status="error", last_advisory_error="airports: gone")
        self.assertNotIn("advisory_data_not_loaded", watch.evaluate(0.0, ("healthy", broken), False, 0.0))
        raised = watch.evaluate(301.0, ("healthy", broken), False, 301.0)
        self.assertEqual(raised["advisory_data_not_loaded"], {"error": "airports: gone"})
        fixed = dict(self.HEALTHY, advisory_data_status="ready")
        self.assertNotIn("advisory_data_not_loaded", watch.evaluate(331.0, ("healthy", fixed), False, 331.0))
        self.assertIn("advisory_data_not_loaded", watch.healthy)

    def test_loading_is_not_a_fault(self):
        watch = problems.ProblemWatch(started=0.0)
        loading = dict(self.HEALTHY, advisory_data_status="loading")
        for t in (0.0, 3600.0):
            self.assertNotIn("advisory_data_not_loaded", watch.evaluate(t, ("healthy", loading), False, t))
        self.assertNotIn("advisory_data_not_loaded", watch.healthy)

    def test_aip_failing_is_raised_after_15_minutes_and_seen_fixed_on_ok(self):
        watch = problems.ProblemWatch(started=0.0)
        broken = dict(self.HEALTHY, aip_status="error", last_aip_error="ZZOF: ReadTimeout: no answer")
        self.assertNotIn("aip_lookup_failing", watch.evaluate(0.0, ("healthy", broken), False, 0.0))
        self.assertNotIn("aip_lookup_failing", watch.evaluate(899.0, ("healthy", broken), False, 899.0))
        raised = watch.evaluate(901.0, ("healthy", broken), False, 901.0)
        self.assertEqual(raised["aip_lookup_failing"], {"error": "ZZOF: ReadTimeout: no answer"})
        fixed = dict(self.HEALTHY, aip_status="ok")
        self.assertNotIn("aip_lookup_failing", watch.evaluate(931.0, ("healthy", fixed), False, 931.0))
        self.assertIn("aip_lookup_failing", watch.healthy)

    def test_aip_idle_or_pending_is_not_a_fault(self):
        watch = problems.ProblemWatch(started=0.0)
        for status in ("idle", "pending"):
            quiet = dict(self.HEALTHY, aip_status=status)
            for t in (0.0, 3600.0):
                self.assertNotIn("aip_lookup_failing", watch.evaluate(t, ("healthy", quiet), False, t))
        self.assertNotIn("aip_lookup_failing", watch.healthy)


if __name__ == "__main__":
    unittest.main()
