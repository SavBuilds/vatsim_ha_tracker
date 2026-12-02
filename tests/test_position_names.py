"""2.0.0b17: positions named as they are heard ("Miami Center"), next to the callsign. All
names, codes and callsigns here are invented."""
import asyncio
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _harness import load, make_engine  # noqa: E402
import scenario as a  # noqa: E402

names = load("core.names")
rules = load("core.alerts")

DAT = """[Countries]
Exampleland|ZX|Control
Otherland|ZY|
[Airports]
ZXXX|Somewhere|1.0|1.0|ZXAA|ZXAA|0
[FIRs]
ZXAA|Alpha|ALP|ZXAA
ZXAA|Alpha Duplicate|ALP2|ZXAA
ZXAB|Bravo ACC (North) - Bravo|BRV_N|ZXAB-N
ZYAA|Corvus|COR|ZYAA
KZZZ|Delta|DEL|KZZZ
ZXOC|Echo Oceanic|ECO|ZXOC
ZXZ1|Wrong Name|WRG|ZXZZ
ZXZZ|Zulu|ZUL|ZXZZ
ZXLL|An extraordinarily long name that nobody would ever say on frequency|LNG|ZXLL
[UIRs]
ZXUU|Ignored Upper|ZXAA
"""


class Names(unittest.TestCase):
    def setUp(self):
        self.centres = names.parse_vatspy(DAT)
        self.approaches = {"ZXT": "Example Approach", "ZXU": "Example Terminal"}

    def name(self, facility, polygon):
        return names.position_name(facility, polygon, self.centres, self.approaches)

    def test_a_centre_takes_its_countrys_word(self):
        self.assertEqual(self.name("CTR", "ZXAA"), "Alpha Control")       # first name for a boundary wins

    def test_a_boundarys_own_line_names_it(self):
        self.assertEqual(self.name("CTR", "ZXZZ"), "Zulu Control")

    def test_a_sector_description_is_dropped(self):
        self.assertEqual(self.name("CTR", "ZXAB-N"), "Bravo Control")

    def test_a_blank_or_missing_country_word_falls_back_to_center(self):
        self.assertEqual(self.name("CTR", "ZYAA"), "Corvus Center")
        self.assertEqual(self.name("CTR", "KZZZ"), "Delta Center")

    def test_a_name_that_is_already_complete_gets_nothing_added(self):
        self.assertEqual(self.name("CTR", "ZXOC"), "Echo Oceanic")

    def test_a_flight_service_station_is_radio(self):
        self.assertEqual(self.name("FSS", "ZXAA"), "Alpha Radio")

    def test_approach_and_departure_names(self):
        self.assertEqual(self.name("APP", "ZXT"), "Example Approach")
        self.assertEqual(self.name("DEP", "ZXT"), "Example Departure")
        self.assertEqual(self.name("DEP", "ZXU"), "Example Terminal")    # only a trailing "Approach" changes

    def test_no_name_rather_than_a_wrong_one(self):
        for facility, polygon in (("CTR", "UNKNOWN"), ("CTR", None), ("CTR", "ZXLL"), ("APP", "ZXAA"),
                                  ("TWR", "ZXAA")):
            self.assertIsNone(self.name(facility, polygon), (facility, polygon))

    def test_upper_regions_are_not_read_as_centres(self):
        self.assertNotIn("ZXUU", self.centres)

    def test_label_shows_both_or_the_callsign(self):
        self.assertEqual(names.label("Alpha Control", "ALP_CTR"), "Alpha Control (ALP_CTR)")
        self.assertEqual(names.label(None, "ALP_CTR"), "ALP_CTR")


class Published(unittest.TestCase):
    def test_coverage_and_next_sector_carry_the_name(self):
        payload = a.feed(lon=21.0)
        app = make_engine(fetch=lambda url, timeout, headers=None: a.serve(url, payload),
                          vatspy_boundaries_url=a.BOUNDARIES_URL, vatspy_dat_url=a.DAT_URL, metar_fallback=False)
        app._load_geometry_worker()
        for _ in range(4):
            app._run_poll_cycle_body()
        coverage = app.states["binary_sensor.vatsim_atc_coverage"][1]
        self.assertEqual((coverage["controller_callsign"], coverage["controller_name"]), ("ZZA_CTR", "Alpha Center"))
        nxt = app.states["sensor.vatsim_next_sector"][1]
        expected = {"ZZA_CTR": "Alpha Center", "ZZB_CTR": "Bravo Center"}
        self.assertIn(nxt["next_controller_callsign"], expected)
        self.assertEqual(nxt["next_controller_name"], expected[nxt["next_controller_callsign"]])
        self.assertEqual(nxt["controller_name"], nxt["next_controller_name"])

    def test_an_approach_name_comes_from_the_approach_file(self):
        app = make_engine(fetch=lambda url, timeout, headers=None: a.serve(url, a.feed(lon=21.0)),
                          vatspy_boundaries_url=a.BOUNDARIES_URL, vatspy_dat_url=a.DAT_URL, metar_fallback=False)
        feature = app._parse_tracon_feature(
            {"type": "Feature", "properties": {"id": "ZZT", "prefix": ["ZZT"], "name": "Example Approach"},
             "geometry": {"type": "Polygon", "coordinates": a.square(21, 9, 22, 10)}}, 0,
            load("core.engine").SimawareReport())
        self.assertEqual(feature.name, "Example Approach")


class Wording(unittest.TestCase):
    def test_written_text_names_both_and_speech_names_the_position(self):
        before = ("matches", {"controller_callsign": None})
        after = ("differs", {"controller_callsign": "ZZB_CTR", "controller_name": "Bravo Center"})
        self.assertEqual(rules.next_controller_message(before, after),
                         ("VATSIM Next ATC", "Heads up. Next likely controller: Bravo Center (ZZB_CTR).",
                          "Heads up. Next likely controller: Bravo Center."))
        self.assertEqual(rules.controller_online_message(("on", {"controller_callsign": "ZZA_CTR",
                                                                 "controller_name": "Alpha Center"})),
                         ("VATSIM ATC Online", "Attention. ATC is now online: Alpha Center (ZZA_CTR).",
                          "Attention. ATC is now online: Alpha Center."))

    def test_without_a_name_the_wording_is_unchanged(self):  # guard
        after = ("differs", {"controller_callsign": "ZZB_CTR", "controller_name": None})
        self.assertEqual(rules.next_controller_message(None, after),
                         ("VATSIM Next ATC", "Heads up. Next likely controller: ZZB_CTR."))


sys.path.insert(0, os.path.join(HERE, ".."))
from test_alerts_with_stubs import Base  # noqa: E402


class Sending(Base):
    async def test_the_speaker_hears_the_name_and_the_push_shows_both(self):
        self.alerts.mode = rules.MODE_PUSH_AND_SPEAKER
        self.publish(rules.NEXT_SECTOR, "matches", controller_callsign=None)
        self.publish(rules.NEXT_SECTOR, "differs", controller_callsign="ZZB_CTR", controller_name="Bravo Center")
        await asyncio.sleep(0.05)
        pushed = [c[2]["message"] for c in self.calls("notify") if c[1] == "mobile_app_example_phone"]
        spoken = [c[2]["message"] for c in self.calls("tts")]
        self.assertEqual(pushed, ["Heads up. Next likely controller: Bravo Center (ZZB_CTR)."])
        self.assertTrue(spoken)
        self.assertEqual(set(spoken), {"Heads up. Next likely controller: Bravo Center."})


if __name__ == "__main__":
    unittest.main()
