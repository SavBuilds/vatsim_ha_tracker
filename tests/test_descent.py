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
        self.watch.update(sample(35000, sid="b"))
        self.assertEqual(self.watch.update(sample(35000, sid="c"))[0], descent.NOT_LEVEL)
        self.assertEqual(self.watch.update(sample(35000, sid="d"))[0], descent.CRUISE)

    def test_an_update_seen_earlier_in_the_window_is_not_new(self):  # pass 16, R84
        for sid in ("a", "b", "a", "b", "c"):
            state, _ = self.watch.update(sample(35000, sid=sid))
        self.assertEqual(state, descent.NOT_LEVEL)                         # three updates, not five
        self.assertEqual(self.watch.update(sample(35000, sid="d"))[0], descent.CRUISE)

    def test_a_steady_500_ft_per_minute_climb_is_not_level(self):  # pass 16, R80
        # One feed update every 15 s: 125 ft apart.
        for alt in (20000, 20125, 20250, 20375, 20500):
            state, _ = self.watch.update(sample(alt, remaining=60))
            self.assertEqual(state, descent.NOT_LEVEL, alt)
        for alt in (30000, 30075, 30150, 30225):                           # 300 ft/min
            state, _ = self.watch.update(sample(alt, remaining=60))
        self.assertEqual(state, descent.NOT_LEVEL)

    def test_taxiing_in_with_the_flight_plan_cleared_ends_the_flight(self):  # pass 17, R86
        self.assertEqual(level_at(self.watch, 35000, remaining=100)[0], descent.DESCEND_NOW)
        for _ in range(descent.ON_GROUND_SAMPLES):                         # one update seen three times
            state, attrs = self.watch.update(sample(0, gs=10.0, arrival="", airborne=False, sid="g"))
        self.assertFalse(attrs["flight_ended"])
        for _ in range(descent.ON_GROUND_SAMPLES - 1):
            state, attrs = self.watch.update(sample(0, gs=10.0, arrival="", airborne=False))
        self.assertEqual(state, descent.INACTIVE)
        self.assertTrue(attrs["flight_ended"])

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
        for _ in range(descent.ON_GROUND_SAMPLES):
            state, attrs = self.watch.update(sample(500, gs=10, airborne=False))
        self.assertEqual((state, attrs["flight_ended"]), (descent.INACTIVE, True))
        self.assertEqual(self.watch.update(sample(35000))[0], descent.NOT_LEVEL)

    def test_landing_at_the_arrival_ends_the_flight(self):  # pass 16, R79
        level_at(self.watch, 35000, remaining=150)                        # approaching
        states = [self.watch.update(sample(100, remaining=1, gs=5)) for _ in range(descent.ON_GROUND_SAMPLES)]
        self.assertEqual(states[-2][0], descent.DESCENDING)               # two slow updates are not a landing
        self.assertEqual((states[-1][0], states[-1][1]["flight_ended"]), (descent.INACTIVE, True))
        self.assertIsNone(self.watch._cruise_ft)

    def test_not_yet_known_airborne_is_not_the_end_of_the_flight(self):  # pass 16, R75
        level_at(self.watch, 35000, remaining=150)
        state, attrs = self.watch.update(sample(35000, remaining=148, airborne=False))
        self.assertEqual((state, attrs["flight_ended"]), (descent.INACTIVE, False))
        self.assertEqual(self.watch.update(sample(35000, remaining=146))[0], descent.APPROACHING)

    def test_every_publish_names_every_attribute(self):  # pass 16, R81
        for state, attrs in (self.watch.update(sample(35000, airborne=False)), level_at(self.watch, 35000),
                             self.watch.update(sample(30000, gs=5)), level_at(self.watch, 35000, remaining=None)):
            self.assertEqual(set(attrs), set(descent.ATTRIBUTE_KEYS), state)

    def test_tailwind_brings_the_top_of_descent_earlier(self):
        # 540 kt over 450 filed: factor 1.2, 136 nm to descend; lead 45 nm at 540 kt.
        state, attrs = level_at(self.watch, 35000, remaining=180, gs=540)
        self.assertEqual((state, attrs["descent_distance_nm"], attrs["wind_factor"]), (descent.APPROACHING, 136, 1.2))


class Route(unittest.TestCase):
    POINTS = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0)]                         # 60 nm legs along the equator

    def test_distance_left_along_the_route(self):
        progress = descent.RouteProgress(self.POINTS)
        left, off, aligned = progress.remaining(0.0, 0.5, 90.0)
        self.assertAlmostEqual(left, 90.0, delta=0.5)
        self.assertAlmostEqual(off, 0.0, delta=0.01)
        self.assertTrue(aligned)
        left, off, _ = progress.remaining(0.25, 1.5)
        self.assertAlmostEqual(left, 30.0, delta=0.5)
        self.assertAlmostEqual(off, 15.0, delta=0.5)

    def test_an_out_and_back_route_counts_down_on_the_way_back(self):  # pass 16, R82
        progress = descent.RouteProgress([(0.0, 0.0), (0.0, 3.0), (0.0, 0.0)])
        for lon in (0.5, 1.5, 2.5, 3.0):
            progress.remaining(0.0, lon, 90.0)                             # out
        lefts = [progress.remaining(0.0, lon, 270.0)[0] for lon in (2.0, 1.0, 0.1)]
        for got, want in zip(lefts, (120.0, 60.0, 6.0)):
            self.assertAlmostEqual(got, want, delta=1.0)
        outbound = descent.RouteProgress([(0.0, 0.0), (0.0, 3.0), (0.0, 0.0)])
        self.assertAlmostEqual(outbound.remaining(0.0, 1.0, 90.0)[0], 300.0, delta=1.0)

    def test_heading_away_from_the_leg_is_not_following_it(self):  # pass 16, R85
        # The field lies about 20 degrees off north; the first leg runs east.
        progress = descent.RouteProgress([(0.0, 0.0), (0.0, 4.0), (3.0, 3.0)])
        toward_field = descent._bearing(0.2, 2.0, 3.0, 3.0)
        self.assertTrue(progress.remaining(0.2, 2.0, toward_field)[2])     # one call: may be a turn
        self.assertFalse(progress.remaining(0.2, 2.0, toward_field)[2])    # two in a row: left it
        self.assertTrue(progress.remaining(0.2, 2.0, 90.0)[2])

    def test_the_course_is_taken_where_the_aircraft_is_on_a_long_leg(self):  # pass 17, R89
        # A great circle from 60 W to 60 E at 70 N leaves at about 32 degrees, arrives at about 148.
        a, b = (70.0, -60.0), (70.0, 60.0)
        progress = descent.RouteProgress([a, b])
        for _ in range(3):
            self.assertTrue(progress.remaining(70.0, 60.0, 149.0)[2])      # at the end, on course
        middle = descent._point_on_leg(a, b, 0.5)
        progress = descent.RouteProgress([a, b])
        for _ in range(3):
            self.assertTrue(progress.remaining(middle[0], middle[1], 90.0)[2])
        for _ in range(2):
            aligned = progress.remaining(middle[0], middle[1], 32.0)[2]    # the start's course
        self.assertFalse(aligned)

    def test_a_turn_where_the_route_crosses_itself_does_not_skip_ahead(self):  # pass 17, R90
        # East along the equator, north, west, then south across the first leg at 5 E.
        progress = descent.RouteProgress([(0.0, 0.0), (0.0, 10.0), (5.0, 10.0), (5.0, 5.0), (-5.0, 5.0)])
        whole = 10 * 60.0 + 5 * 60.0 + 5 * 60.0 + 10 * 60.0
        self.assertAlmostEqual(progress.remaining(0.0, 4.9, 90.0)[0], whole - 4.9 * 60.0, delta=2.0)
        at_crossing = progress.remaining(0.0, 5.0, 145.0)[0]               # turning: nearer leg 4's course
        self.assertAlmostEqual(at_crossing, whole - 5.0 * 60.0, delta=2.0)  # not leg 4's 300 nm
        left, off, aligned = progress.remaining(0.0, 5.1, 90.0)
        self.assertAlmostEqual(left, whole - 5.1 * 60.0, delta=2.0)
        self.assertTrue(aligned)

    def test_beyond_a_long_leg_the_nearer_end_counts(self):  # pass 17, R91
        off, t = descent.nearest_on_leg(0.0, -170.0, (0.0, 0.0), (0.0, 120.0))
        self.assertAlmostEqual(off, 70 * 60.0, delta=10.0)                 # 70 degrees to the far end
        self.assertEqual(t, 1.0)

    def test_a_leg_across_the_date_line_is_measured_where_it_is(self):  # pass 16, R83
        off, t = descent.nearest_on_leg(0.0, 0.0, (0.0, 179.0), (0.0, -179.0))
        self.assertGreater(off, 170 * 60.0)                                # the far side of the earth
        off, t = descent.nearest_on_leg(0.0, 180.0, (0.0, 179.0), (0.0, -179.0))
        self.assertAlmostEqual(off, 0.0, delta=0.1)
        self.assertAlmostEqual(t, 0.5, delta=0.01)

    def test_a_leg_near_the_pole_is_measured_on_the_sphere(self):  # pass 16, R83
        off, _ = descent.nearest_on_leg(89.4, 0.0, (88.8, -60.0), (88.8, 60.0))
        self.assertLess(off, 3.0)
        off, t = descent.nearest_on_leg(10.0, 10.0, (10.0, 10.0), (10.0, 10.0))  # a zero-length leg
        self.assertEqual((off, t), (0.0, 0.0))

    def test_progress_does_not_go_back_to_an_earlier_leg(self):
        # A dogleg out and back: the third leg passes over the first one.
        progress = descent.RouteProgress([(0.0, 0.0), (0.0, 2.0), (1.0, 2.0), (1.0, 0.0), (0.0, 0.0)])
        progress.remaining(1.0, 1.0)                                       # on the third leg: a jump
        progress.remaining(1.0, 1.0)                                       # confirmed (R90)
        left, _, _ = progress.remaining(0.3, 1.0)                          # nearer the first leg than the third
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
        # No figures and no airport code: an estimate, and speech spells a code out.
        msg = rules.descent_message(self.state("approaching", minutes_to_tod=5, distance_to_tod_nm=38))
        self.assertEqual(msg, ("VATSIM Top of Descent", "Calculated top of descent coming up."))
        self.assertEqual(rules.descent_message(self.state("descend_now")),
                         ("VATSIM Top of Descent", "At calculated top of descent."))
        for value in ("approaching", "descend_now"):
            text = " ".join(rules.descent_message(self.state(value, minutes_to_tod=5, distance_to_tod_nm=38)))
            self.assertNotIn(ARR, text)
            self.assertNotIn("38", text)
        self.assertIsNone(rules.descent_message(self.state("cruise")))

    def test_still_due_needs_the_flight_and_the_state(self):
        published = {rules.PILOT_CONNECTED: ("on", {}), rules.DESCENT: self.state("approaching")}
        self.assertTrue(rules.still_due(rules.TOP_OF_DESCENT, published))
        self.assertFalse(rules.still_due(rules.TOP_OF_DESCENT, {**published, rules.DESCENT: self.state("descending")}))
        self.assertFalse(rules.still_due(rules.TOP_OF_DESCENT, {**published, rules.PILOT_CONNECTED: ("off", {})}))

    def test_finished_only_when_inactive(self):
        self.assertTrue(rules.descent_finished(("inactive", {"flight_ended": True})))
        self.assertFalse(rules.descent_finished(("inactive", {"flight_ended": False})))   # R75
        self.assertFalse(rules.descent_finished(("inactive", {})))
        self.assertFalse(rules.descent_finished(self.state("descending")))
        self.assertFalse(rules.descent_finished(None))


class AlreadySaid(unittest.TestCase):  # pass 17, R87
    def test_the_step_climb_rule_matches_the_tracker(self):
        self.assertEqual(rules._DESCENT_STEP_CLIMB_FT, descent.STEP_CLIMB_FT)

    def test_same_arrival_below_a_step_climb_is_said(self):
        said = (ARR, 35000)
        self.assertTrue(rules.descent_already_said((ARR, 35000), said))
        self.assertTrue(rules.descent_already_said((ARR, 35100), said))
        self.assertTrue(rules.descent_already_said((ARR, 18000), said))
        self.assertFalse(rules.descent_already_said((ARR, 37000), said))
        self.assertFalse(rules.descent_already_said(("ZZBB", 35000), said))
        self.assertFalse(rules.descent_already_said((ARR, 35000), None))


class Engine(unittest.TestCase):
    def setUp(self):
        self.app = make_engine(tod_lead_minutes=5)
        self.app._airborne_latched = True
        self.n = 0

    def pilot(self, lat, lon, alt=35000, gs=450):
        self.n += 1
        return {"latitude": lat, "longitude": lon, "altitude": alt, "groundspeed": gs, "last_updated": str(self.n),
                "flight_plan": {"arrival": ARR, "cruise_tas": "450"}}

    def run_polls(self, lat, lon, count=4, heading=90.0, arrival=ARR, pilot=None):
        for _ in range(count):
            record = pilot or self.pilot(lat, lon)
            record["flight_plan"]["arrival"] = arrival
            self.app._publish_top_of_descent(engine_mod.Point(lon, lat), 35000.0, 450.0, heading, record)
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
        self.app._route_progress = descent.RouteProgress([(0.0, 0.0), (0.4, 1.0), (0.0, 2.0)], arrival=ARR)
        state, attrs = self.run_polls(0.0, 0.0)
        self.assertEqual(attrs["distance_basis"], "route")
        self.assertGreater(attrs["remaining_nm"], 120)

    def test_off_the_route_falls_back_to_straight_line(self):
        self.with_vatspy(0.0, 5.0)
        self.app._route_progress = descent.RouteProgress([(3.0, 0.0), (3.0, 5.0), (0.0, 5.0)], arrival=ARR)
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
        # What Home Assistant shows is the engine's merged record: nothing of the flight is left (R81).
        state, merged = self.app._published_states[engine_mod.TOP_OF_DESCENT_ENTITY_ID]
        self.assertTrue(merged["flight_ended"])
        for key in ("arrival", "cruise_level_ft", "remaining_nm", "minutes_to_tod", "distance_basis"):
            self.assertIsNone(merged[key], key)

    def test_first_seen_in_cruise_without_navdata_or_takeoff(self):  # pass 16, R75 and R76
        self.app._airborne_latched = False                                 # a reload, or joined in cruise
        self.with_vatspy(0.0, 5.0)
        states = []
        for _ in range(4):
            states.append(self.run_polls(0.0, 0.0, count=1)[0])
        self.assertNotIn("inactive", states)
        self.assertEqual(states[-1], "cruise")

    def test_a_refile_does_not_use_the_old_route(self):  # pass 16, R77
        self.with_vatspy(0.0, 2.0)
        airports = self.app._geometry.ctr_raw.airports
        airports["ZZBB"] = load("core.advisory").Airport(0.0, 8.0, frozenset({"ZZBB"}))
        self.app._route_progress = descent.RouteProgress([(0.0, 0.0), (0.0, 1.0), (0.0, 2.0)], arrival=ARR)
        state, attrs = self.run_polls(0.0, 0.0, arrival="ZZBB")
        self.assertEqual((attrs["distance_basis"], attrs["remaining_nm"]), ("direct", 480))

    def test_new_navdata_drops_the_route(self):  # pass 16, R77
        self.app._route_progress = descent.RouteProgress([(0.0, 0.0), (0.0, 1.0)], arrival=ARR)
        self.app.nat_tracks_url = None
        nav = engine_mod.NavDataSnapshot(
            version=2, fix_coords={}, airport_coords={}, airway_graph={}, loaded_at=0.0, load_issue_count=0,
            cycle=None, valid_until=None, source_mtime=None)
        self.app._apply_navdata_snapshot({"snapshot": nav})
        self.assertIsNone(self.app._route_progress)

    def test_an_unchanged_record_without_last_updated_is_one_update(self):  # pass 16, R84
        self.with_vatspy(0.0, 5.0)
        record = self.pilot(0.0, 0.0)
        del record["last_updated"]
        self.assertEqual(self.run_polls(0.0, 0.0, count=6, pilot=record)[0], "not_level")

    def test_a_direct_to_the_field_leaves_the_route(self):  # pass 16, R85
        self.with_vatspy(3.0, 3.0)
        self.app._route_progress = descent.RouteProgress([(0.0, 0.0), (0.0, 4.0), (3.0, 3.0)], arrival=ARR)
        state, attrs = self.run_polls(0.2, 2.0, heading=descent._bearing(0.2, 2.0, 3.0, 3.0))
        self.assertEqual(attrs["distance_basis"], "direct")


if __name__ == "__main__":
    unittest.main()
