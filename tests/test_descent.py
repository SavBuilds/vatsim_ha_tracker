"""Top of descent: the estimate and its arming rules (core/descent.py), the alert's wording and
timing rules (core/alerts.py), and how the engine feeds and publishes it. No Home Assistant.

Every airport code, route and figure here is invented."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import load, make_engine  # noqa: E402

descent = load("core.descent")
rules = load("core.alerts")
engine_mod = load("core.engine")

ARR = "ZZAA"


def sample(alt, remaining=500.0, gs=450.0, sid=None, airborne=True, arrival=ARR, tas=450.0, basis="direct"):
    sample.n += 1
    return descent.Sample(airborne=airborne, arrival=arrival, altitude_ft=alt, groundspeed_kt=gs,
                          sample_id=sample.n if sid is None else sid, remaining_nm=remaining,
                          distance_basis=basis, filed_tas_kt=tas)


sample.n = 0


def level_at(watch, alt, remaining=500.0, **kw):
    """Three distinct feed updates at one altitude: level."""
    result = None
    for _ in range(descent.LEVEL_SAMPLES):
        result = watch.update(sample(alt, remaining, **kw))
    return result


class Estimate(unittest.TestCase):
    def test_three_to_one_with_the_slowdown_allowance(self):
        self.assertAlmostEqual(descent.descent_distance_nm(35000, 0, 1.0), 115.0)
        self.assertAlmostEqual(descent.descent_distance_nm(35000, 5000, 1.0), 100.0)   # elevation counts
        self.assertAlmostEqual(descent.descent_distance_nm(9000, 0, 1.0), 27.0)        # no allowance below 10,000
        self.assertAlmostEqual(descent.descent_distance_nm(35000, 0, 1.2), 136.0)      # tailwind: longer

    def test_wind_factor_is_groundspeed_over_filed_airspeed_within_limits(self):
        self.assertAlmostEqual(descent.wind_factor(540, 450), 1.2)
        self.assertEqual(descent.wind_factor(900, 450), 1.4)
        self.assertEqual(descent.wind_factor(200, 450), 0.7)
        self.assertEqual(descent.wind_factor(450, None), 1.0)

    def test_filed_airspeed_formats(self):
        self.assertEqual(descent.parse_tas("450"), 450.0)
        self.assertEqual(descent.parse_tas("N0450"), 450.0)
        self.assertEqual(descent.parse_tas(" 0450 "), 450.0)
        self.assertEqual(descent.parse_tas(450), 450.0)
        for bad in ("", None, "X0450", "0", "abc", True):
            self.assertIsNone(descent.parse_tas(bad), bad)

    def test_lead_time_is_held_to_its_range(self):
        self.assertEqual(descent.DescentWatch(0).lead_minutes, 1.0)
        self.assertEqual(descent.DescentWatch(99).lead_minutes, 15.0)


class Arming(unittest.TestCase):
    def setUp(self):
        self.watch = descent.DescentWatch(5)

    def test_no_flight_is_inactive(self):
        self.assertEqual(self.watch.update(sample(35000, airborne=False))[0], descent.INACTIVE)
        self.assertEqual(self.watch.update(sample(35000, arrival=""))[0], descent.INACTIVE)

    def test_climbing_is_not_level(self):
        for alt in (20000, 21000, 22000, 23000):
            state, _ = self.watch.update(sample(alt))
        self.assertEqual(state, descent.NOT_LEVEL)

    def test_the_same_feed_update_seen_twice_is_not_a_second_sample(self):
        self.watch.update(sample(35000, sid="a"))
        self.watch.update(sample(35000, sid="a"))
        self.assertEqual(self.watch.update(sample(35000, sid="b"))[0], descent.NOT_LEVEL)
        self.assertEqual(self.watch.update(sample(35000, sid="c"))[0], descent.CRUISE)

    def test_a_level_below_ten_thousand_is_not_a_cruise(self):
        self.assertEqual(level_at(self.watch, 8000)[0], descent.NOT_LEVEL)

    def test_cruise_then_approaching_then_descend_now_then_descending(self):
        # FL350, still air: 115 nm to descend; 5 min at 450 kt is 37.5 nm.
        state, attrs = level_at(self.watch, 35000, remaining=300)
        self.assertEqual(state, descent.CRUISE)
        self.assertEqual((attrs["cruise_level_ft"], attrs["descent_distance_nm"], attrs["distance_to_tod_nm"]),
                         (35000, 115, 185))
        self.assertEqual(attrs["minutes_to_tod"], 25)
        self.assertTrue(attrs["field_elevation_assumed"])
        self.assertEqual(self.watch.update(sample(35000, remaining=153))[0], descent.CRUISE)
        state, attrs = self.watch.update(sample(35000, remaining=150))
        self.assertEqual((state, attrs["distance_to_tod_nm"], attrs["minutes_to_tod"]), (descent.APPROACHING, 35, 5))
        self.assertEqual(self.watch.update(sample(35000, remaining=114))[0], descent.DESCEND_NOW)
        self.assertEqual(self.watch.update(sample(34000, remaining=110))[0], descent.DESCEND_NOW)
        self.assertEqual(self.watch.update(sample(32900, remaining=105))[0], descent.DESCENDING)

    def test_a_level_off_in_the_descent_does_not_start_a_second_countdown(self):
        level_at(self.watch, 35000, remaining=150)                        # approaching
        state, attrs = level_at(self.watch, 24000, remaining=80)
        self.assertEqual((state, attrs["cruise_level_ft"]), (descent.DESCENDING, 35000))

    def test_a_step_down_before_the_alert_becomes_the_new_cruise(self):
        level_at(self.watch, 37000, remaining=600)
        self.assertEqual(self.watch.update(sample(34000, remaining=590))[0], descent.DESCENDING)
        state, attrs = level_at(self.watch, 35000, remaining=580)
        self.assertEqual((state, attrs["cruise_level_ft"]), (descent.CRUISE, 35000))

    def test_a_step_climb_after_the_alert_starts_a_new_one(self):
        self.assertEqual(level_at(self.watch, 33000, remaining=140)[0], descent.APPROACHING)   # 109 nm needed
        self.assertEqual(self.watch.update(sample(34500, remaining=138))[0], descent.NOT_LEVEL)
        state, attrs = level_at(self.watch, 35000, remaining=300)
        self.assertEqual((state, attrs["cruise_level_ft"]), (descent.CRUISE, 35000))

    def test_a_small_drift_does_not_move_the_cruise_level(self):
        level_at(self.watch, 35000)
        state, attrs = level_at(self.watch, 35600)
        self.assertEqual(attrs["cruise_level_ft"], 35000)

    def test_a_diversion_starts_again_for_the_new_field(self):
        level_at(self.watch, 35000, remaining=150)                        # approaching
        state, attrs = self.watch.update(sample(35000, remaining=400, arrival="ZZBB"))
        self.assertEqual((state, attrs["arrival"]), (descent.CRUISE, "ZZBB"))

    def test_a_diversion_in_the_descent_counts_down_from_where_you_level(self):
        level_at(self.watch, 35000, remaining=150)                        # approaching, level held at FL350
        self.assertEqual(level_at(self.watch, 24000, remaining=90)[0], descent.DESCENDING)
        state, attrs = level_at(self.watch, 24000, remaining=300, arrival="ZZBB")
        self.assertEqual((state, attrs["cruise_level_ft"]), (descent.CRUISE, 24000))

    def test_no_distance_when_the_arrival_cannot_be_placed(self):
        self.assertEqual(level_at(self.watch, 35000, remaining=None)[0], descent.NO_DISTANCE)

    def test_landing_and_a_new_flight_reset_everything(self):
        level_at(self.watch, 35000, remaining=150)
        self.watch.update(sample(500, airborne=False))
        self.assertEqual(self.watch.update(sample(35000))[0], descent.NOT_LEVEL)

    def test_tailwind_brings_the_top_of_descent_earlier(self):
        # 540 kt over 450 filed: factor 1.2, 136 nm to descend; lead 45 nm at 540 kt.
        state, attrs = level_at(self.watch, 35000, remaining=180, gs=540)
        self.assertEqual((state, attrs["descent_distance_nm"], attrs["wind_factor"]), (descent.APPROACHING, 136, 1.2))


class Route(unittest.TestCase):
    POINTS = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0)]                         # 60 nm legs along the equator

    def test_distance_left_along_the_route(self):
        progress = descent.RouteProgress(self.POINTS)
        left, off = progress.remaining(0.0, 0.5)
        self.assertAlmostEqual(left, 90.0, delta=0.5)
        self.assertAlmostEqual(off, 0.0, delta=0.01)
        left, off = progress.remaining(0.25, 1.5)
        self.assertAlmostEqual(left, 30.0, delta=0.5)
        self.assertAlmostEqual(off, 15.0, delta=0.5)

    def test_progress_does_not_go_back_to_an_earlier_leg(self):
        # A dogleg out and back: the third leg passes over the first one.
        progress = descent.RouteProgress([(0.0, 0.0), (0.0, 2.0), (1.0, 2.0), (1.0, 0.0), (0.0, 0.0)])
        progress.remaining(1.0, 1.0)                                       # on the third leg
        left, _ = progress.remaining(0.3, 1.0)                             # nearer the first leg than the third
        self.assertAlmostEqual(left, 120.0, delta=1.0)                     # still the third leg: 60 + 60 to go
        self.assertLess(left, 4 * 60.0)                                    # not measured from the first leg


class AlertRules(unittest.TestCase):
    def state(self, value, **attrs):
        return value, {"arrival": ARR, "cruise_level_ft": 35000, **attrs}

    def test_key_only_for_due_states(self):
        self.assertEqual(rules.descent_key(self.state("approaching")), (ARR, 35000))
        self.assertEqual(rules.descent_key(self.state("descend_now")), (ARR, 35000))
        for value in ("cruise", "not_level", "descending", "inactive", "no_distance"):
            self.assertIsNone(rules.descent_key(self.state(value)), value)
        self.assertIsNone(rules.descent_key(None))

    def test_wording(self):
        msg = rules.descent_message(self.state("approaching", minutes_to_tod=5, distance_to_tod_nm=38))
        self.assertEqual(msg, ("VATSIM Top of Descent", f"Top of descent for {ARR} in about 5 minutes, 38 nm.",
                               f"Top of descent for {ARR} in about 5 minutes, 38 miles."))
        self.assertIn("1 minute,", rules.descent_message(
            self.state("approaching", minutes_to_tod=1, distance_to_tod_nm=8))[1])
        self.assertEqual(rules.descent_message(self.state("descend_now"))[1],
                         f"At top of descent for {ARR}. Request descent.")
        self.assertIsNone(rules.descent_message(self.state("cruise")))

    def test_still_due_needs_the_flight_and_the_state(self):
        published = {rules.PILOT_CONNECTED: ("on", {}), rules.DESCENT: self.state("approaching")}
        self.assertTrue(rules.still_due(rules.TOP_OF_DESCENT, published))
        self.assertFalse(rules.still_due(rules.TOP_OF_DESCENT, {**published, rules.DESCENT: self.state("descending")}))
        self.assertFalse(rules.still_due(rules.TOP_OF_DESCENT, {**published, rules.PILOT_CONNECTED: ("off", {})}))

    def test_finished_only_when_inactive(self):
        self.assertTrue(rules.descent_finished(("inactive", {})))
        self.assertFalse(rules.descent_finished(self.state("descending")))
        self.assertFalse(rules.descent_finished(None))


class Engine(unittest.TestCase):
    def setUp(self):
        self.app = make_engine(tod_lead_minutes=5)
        self.app._airborne_latched = True
        self.n = 0

    def pilot(self, lat, lon, alt=35000, gs=450):
        self.n += 1
        return {"latitude": lat, "longitude": lon, "altitude": alt, "groundspeed": gs, "last_updated": str(self.n),
                "flight_plan": {"arrival": ARR, "cruise_tas": "450"}}

    def run_polls(self, lat, lon, count=3):
        for _ in range(count):
            pilot = self.pilot(lat, lon)
            self.app._publish_top_of_descent(engine_mod.Point(lon, lat), 35000.0, 450.0, pilot)
        return self.app.states[engine_mod.TOP_OF_DESCENT_ENTITY_ID]

    def with_vatspy(self, lat, lon):
        airport = load("core.advisory").Airport(lat, lon, frozenset({ARR}))
        self.app._geometry = types.SimpleNamespace(ctr_raw=types.SimpleNamespace(airports={ARR: airport}))

    def test_the_lead_time_option_reaches_the_estimate(self):
        self.assertEqual(make_engine(tod_lead_minutes=9)._descent.lead_minutes, 9.0)

    def test_straight_line_to_a_vatspy_airport_without_navdata(self):
        self.with_vatspy(0.0, 5.0)                                         # 300 nm east
        state, attrs = self.run_polls(0.0, 0.0)
        self.assertEqual((state, attrs["distance_basis"], attrs["remaining_nm"]), ("cruise", "direct", 300))

    def test_along_the_route_while_on_it(self):
        self.with_vatspy(0.0, 2.0)
        # A route that bends north: longer than the straight line.
        self.app._route_progress = descent.RouteProgress([(0.0, 0.0), (0.4, 1.0), (0.0, 2.0)])
        state, attrs = self.run_polls(0.0, 0.0)
        self.assertEqual(attrs["distance_basis"], "route")
        self.assertGreater(attrs["remaining_nm"], 120)

    def test_off_the_route_falls_back_to_straight_line(self):
        self.with_vatspy(0.0, 5.0)
        self.app._route_progress = descent.RouteProgress([(3.0, 0.0), (3.0, 5.0), (0.0, 5.0)])   # 180 nm away
        state, attrs = self.run_polls(0.0, 0.0)
        self.assertEqual(attrs["distance_basis"], "direct")

    def test_an_arrival_with_no_position_is_said_once_in_the_log(self):
        state, _ = self.run_polls(0.0, 0.0, count=5)
        self.assertEqual(state, "no_distance")
        self.assertEqual(sum("No position known for arrival" in m for _, m in self.app.logs), 1)

    def test_a_route_is_used_only_when_it_ends_at_the_airport(self):
        nav = engine_mod.NavDataSnapshot(
            version=1, fix_coords={"ZZFIX": ((0.0, 1.0),)}, airport_coords={"ZZDP": ((0.0, 0.0),)},
            airway_graph={}, loaded_at=0.0, load_issue_count=0, cycle=None, valid_until=None, source_mtime=None)
        self.app._navdata = nav
        self.app._maybe_publish_route({"flight_plan": {"route": "ZZFIX", "departure": "ZZDP", "arrival": ARR}})
        self.assertIsNone(self.app._route_progress)                        # arrival not in navdata
        self.app._navdata = engine_mod.replace(nav, airport_coords={"ZZDP": ((0.0, 0.0),), ARR: ((0.0, 2.0),)})
        self.app._last_route_key = None                                    # as a navdata reload does
        self.app._maybe_publish_route({"flight_plan": {"route": "ZZFIX", "departure": "ZZDP", "arrival": ARR}})
        self.assertEqual(len(self.app._route_progress.points), 3)

    def test_disconnect_publishes_inactive_and_forgets_the_flight(self):
        self.with_vatspy(0.0, 5.0)
        self.run_polls(0.0, 0.0)
        self.app._clear_coverage_state()
        self.assertEqual(self.app.states[engine_mod.TOP_OF_DESCENT_ENTITY_ID][0], "inactive")
        self.assertIsNone(self.app._descent._cruise_ft)


if __name__ == "__main__":
    unittest.main()
