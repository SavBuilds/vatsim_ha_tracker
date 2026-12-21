"""Top of descent: where the descent should start, and when to say so.

No Home Assistant imports, no clock: the engine hands in one sample per feed update and
publishes what comes back. Neither the VATSIM feed nor the simulator gives a top of descent,
so it is estimated with the 3 to 1 rule from what the feed does give:

    descent distance = 3 nm per 1,000 ft to lose x wind factor + a slowdown allowance

- The level to lose from is the cruise level, found by the altitude holding steady, not the
  filed altitude: a pilot cleared lower or higher than filed descends from where they are.
- Distance to go comes from the engine: along the filed route while the aircraft is on it
  and heading along it, else straight line. Straight line is never longer than the true
  remaining path; the route can be, when the aircraft has been cleared direct but is still
  near the route, so the route is used only while the track follows it (R85).
- Wind factor is groundspeed over the filed true airspeed, held to WIND_FACTOR_LIMITS. The
  feed carries no wind; a tailwind at cruise makes the ground covered in the descent longer.
  Winds usually weaken lower down, so this overstates the effect, early in a tailwind and
  late in a headwind, by a few miles.
- The field elevation is not known yet: 0 ft is assumed, which starts the descent early by
  3 nm per 1,000 ft of elevation (the safe direction).

States:
  inactive      no flight: on the ground, no filed arrival, or not connected. The attribute
                flight_ended is true only once the flight is known to be over (on the ground
                for ON_GROUND_SAMPLES updates, or disconnected), not while it is merely not yet
                known to be airborne, as just after a reload (review pass 16, R75).
  not_level     airborne, but no steady level at or above MIN_CRUISE_FT yet
  no_distance   level, but the distance to the arrival is not known (no position for it)
  cruise        level, top of descent more than the lead time away
  approaching   top of descent within the lead time
  descend_now   at or past the top of descent, still at the cruise level
  descending    more than DESCENT_STARTED_FT below the cruise level
"""
from __future__ import annotations

import math
from collections import deque
from typing import Any, Deque, Dict, Hashable, List, NamedTuple, Optional, Sequence, Tuple

from .. import geo

INACTIVE = "inactive"
NOT_LEVEL = "not_level"
NO_DISTANCE = "no_distance"
CRUISE = "cruise"
APPROACHING = "approaching"
DESCEND_NOW = "descend_now"
DESCENDING = "descending"
STATES = (INACTIVE, NOT_LEVEL, NO_DISTANCE, CRUISE, APPROACHING, DESCEND_NOW, DESCENDING)
# The states the alert is for. Reaching either latches the cruise level (see DescentWatch).
DUE_STATES = (APPROACHING, DESCEND_NOW)

DEFAULT_LEAD_MINUTES = 5.0
LEAD_MINUTES_RANGE = (1.0, 15.0)
FEET_PER_NM_RULE = 1000.0 / 3.0         # the 3 to 1 rule: 3 nm for every 1,000 ft
# Slowing to 250 kt for the speed limit below 10,000 ft takes about 10 nm of level or
# shallow flight. Added only when the descent starts above that altitude.
DECEL_ALLOWANCE_NM = 10.0
DECEL_ABOVE_FT = 10000.0
WIND_FACTOR_LIMITS = (0.7, 1.4)
# Level: LEVEL_SAMPLES distinct feed updates within LEVEL_TOLERANCE_FT. Four updates at the
# feed's 15 s span 45 s (three spanned only 30 s, R80), in which a 500 ft/min climb moves
# 375 ft and a 300 ft/min one 225 ft: neither is level.
LEVEL_SAMPLES = 4
LEVEL_TOLERANCE_FT = 200.0
# Airborne for this estimate: the engine's takeoff latch, or this fast. The latch needs the
# takeoff to have been seen (or navdata for the departure), so an aircraft first seen in
# cruise would never count (R76). No aircraft taxis at 150 kt; a takeoff or landing roll that
# passes it lasts seconds and is never level at MIN_CRUISE_FT.
AIRBORNE_GROUNDSPEED_KT = 150.0
# On the ground: below this for ON_GROUND_SAMPLES distinct updates ends the flight, wherever
# it is (R79). A hold or slow flight is well above it.
ON_GROUND_KT = 40.0
ON_GROUND_SAMPLES = 3
# Below this a steady altitude is not a cruise: a level-off in the climb or a low hop.
MIN_CRUISE_FT = 10000.0
# A new steady level becomes the cruise level only this far from the old one, so the
# altitude wandering within a level does not keep moving it.
NEW_LEVEL_FT = 1000.0
DESCENT_STARTED_FT = 2000.0
# After the alert, only a climb this far above the level it was given at gives a new one.
STEP_CLIMB_FT = 2000.0
# Farther than this from the filed route, the aircraft is not following it (vectors, a
# direct, a diversion): the straight-line distance is used, which is never longer than the
# route, so the alert can only come early.
OFF_ROUTE_NM = 30.0
# And only while the track is within this of the leg's direction: a direct to the field
# leaves the leg's direction long before it leaves the corridor (R85).
ROUTE_ALIGN_DEG = 45.0
# Legs whose distance from the aircraft is within this of the nearest are a tie, settled by
# direction of travel: an out-and-back route has two legs over the same ground (R82).
LEG_TIE_NM = 1.0
# A move forward of more than one leg is taken only when the next call picks the same leg: a
# heading caught in a turn where the route crosses itself could otherwise skip most of the
# route at once, and the search never looks back that far again (R90).
JUMP_CONFIRM_CALLS = 2
# The heading must be off the leg on this many calls in a row before the route is left: a
# turn lasts a poll or two, a direct to the field lasts (R90).
UNALIGNED_CALLS = 2
# Every attribute the sensor can carry. Each publish names all of them, None for those that
# do not apply, because the engine merges a publish into the last one and a key left out
# would keep the previous flight's value (R81).
ATTRIBUTE_KEYS = ("arrival", "lead_minutes", "flight_ended", "cruise_level_ft", "distance_to_tod_nm",
                  "minutes_to_tod", "descent_distance_nm", "remaining_nm", "distance_basis", "wind_factor",
                  "field_elevation_ft", "field_elevation_assumed")


class Sample(NamedTuple):
    airborne: bool
    arrival: Optional[str]
    altitude_ft: float
    groundspeed_kt: float
    # Changes with each feed update for this pilot (the feed's last_updated). A poll that sees
    # an update already counted must not count as another steady sample.
    sample_id: Hashable
    remaining_nm: Optional[float]
    distance_basis: Optional[str]        # "route" or "direct"
    filed_tas_kt: Optional[float]
    field_elevation_ft: Optional[float] = None


def parse_tas(value: Any) -> Optional[float]:
    """The flight plan's cruise_tas: "450", "0450", "N0450" or a number. None when unusable."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
    else:
        text = str(value or "").strip().upper()
        if text.startswith("N"):
            text = text[1:]
        try:
            number = float(text)
        except ValueError:
            return None
    return number if 50.0 <= number <= 1000.0 else None


def blank_attributes(lead_minutes: float, **values: Any) -> Dict[str, Any]:
    """Every attribute, None unless given."""
    attrs: Dict[str, Any] = dict.fromkeys(ATTRIBUTE_KEYS)
    attrs["lead_minutes"] = lead_minutes
    attrs["flight_ended"] = False
    attrs.update(values)
    return attrs


def wind_factor(groundspeed_kt: float, filed_tas_kt: Optional[float]) -> float:
    if not filed_tas_kt or groundspeed_kt <= 0:
        return 1.0
    low, high = WIND_FACTOR_LIMITS
    return min(high, max(low, groundspeed_kt / filed_tas_kt))


def descent_distance_nm(cruise_ft: float, field_elevation_ft: float, factor: float) -> float:
    to_lose = max(0.0, cruise_ft - field_elevation_ft)
    allowance = DECEL_ALLOWANCE_NM if cruise_ft > DECEL_ABOVE_FT else 0.0
    return to_lose / FEET_PER_NM_RULE * factor + allowance


class RouteProgress:
    """Distance left along the filed route, from the point on it nearest the aircraft.

    Remembers which leg the aircraft was on and searches from the leg before it onward, so a
    route that passes near itself does not send the estimate back to an earlier leg. Legs that
    tie for nearest are settled by the aircraft's heading (R82). Built for one arrival: the
    engine checks it against the flight plan before using it (R77)."""

    def __init__(self, points: Sequence[Tuple[float, float]], arrival: Optional[str] = None) -> None:
        self.points: List[Tuple[float, float]] = list(points)
        self.arrival = arrival
        legs = [geo.distance_nm(a[0], a[1], b[0], b[1]) for a, b in zip(self.points, self.points[1:])]
        self._legs = legs
        # _after[j] is the route length from the end of leg j to the last point.
        self._after = [0.0] * len(legs)
        for j in range(len(legs) - 2, -1, -1):
            self._after[j] = self._after[j + 1] + legs[j + 1]
        self._leg = 0
        self._jump: Optional[int] = None              # a forward jump waiting for confirmation
        self._jump_calls = 0
        self._unaligned = 0                           # calls in a row with the heading off the leg

    def remaining(self, lat: float, lon: float,
                  heading_deg: Optional[float] = None) -> Optional[Tuple[float, float, bool]]:
        """(distance left along the route, distance from the route, whether the heading follows
        the leg), or None for a route of fewer than two points. With no heading, the earliest
        of tied legs is taken and the heading counts as following."""
        if len(self.points) < 2:
            return None
        found = []                                     # (off-route nm, leg, fraction done)
        for j in range(max(0, self._leg - 1), len(self._legs)):
            off, t = nearest_on_leg(lat, lon, self.points[j], self.points[j + 1])
            found.append((off, j, t))
        off, leg, t = self._pick(found, heading_deg)
        if leg > self._leg + 1:
            # A jump: taken only once confirmed (R90). Until then, the best leg that is not one.
            if self._jump == leg:
                self._jump_calls += 1
            else:
                self._jump, self._jump_calls = leg, 1
            if self._jump_calls < JUMP_CONFIRM_CALLS:
                off, leg, t = self._pick([f for f in found if f[1] <= self._leg + 1], heading_deg)
        else:
            self._jump, self._jump_calls = None, 0
        if heading_deg is None:
            aligned = True
        else:
            if _angle_between(heading_deg, self._course(leg, t)) <= ROUTE_ALIGN_DEG:
                self._unaligned = 0
            else:
                self._unaligned += 1
            aligned = self._unaligned < UNALIGNED_CALLS
        self._leg = leg
        return (1.0 - t) * self._legs[leg] + self._after[leg], off, aligned

    def _pick(self, found: List[Tuple[float, int, float]],
              heading_deg: Optional[float]) -> Tuple[float, int, float]:
        nearest = min(f[0] for f in found)
        tied = [f for f in found if f[0] <= nearest + LEG_TIE_NM]
        if heading_deg is None:
            return tied[0]
        return min(tied, key=lambda f: (_angle_between(heading_deg, self._course(f[1], f[2])), f[1]))

    def _course(self, j: int, t: float) -> float:
        """The leg's course where the aircraft is abeam it, not at its start: a great circle
        changes course along the way, a lot on a long leg far from the equator (R89)."""
        a, b = self.points[j], self.points[j + 1]
        if (1.0 - t) * self._legs[j] < 0.1:
            # At the end: the course arriving at b, the reverse of the course from b back to a.
            return (_bearing(b[0], b[1], a[0], a[1]) + 180.0) % 360.0
        p = _point_on_leg(a, b, t)
        return _bearing(p[0], p[1], b[0], b[1])


def _point_on_leg(a: Tuple[float, float], b: Tuple[float, float], t: float) -> Tuple[float, float]:
    """The point a fraction t of the way along the great circle from a to b."""
    p1, l1, p2, l2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = geo.distance_nm(a[0], a[1], b[0], b[1]) / geo.EARTH_RADIUS_NM
    if d < 1e-9 or abs(math.sin(d)) < 1e-9:
        return a                                       # no leg, or ends opposite: no one circle
    fa, fb = math.sin((1.0 - t) * d) / math.sin(d), math.sin(t * d) / math.sin(d)
    x = fa * math.cos(p1) * math.cos(l1) + fb * math.cos(p2) * math.cos(l2)
    y = fa * math.cos(p1) * math.sin(l1) + fb * math.cos(p2) * math.sin(l2)
    z = fa * math.sin(p1) + fb * math.sin(p2)
    return math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x))


def _bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial great-circle bearing, degrees true."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(x, y)) % 360.0


def _angle_between(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def nearest_on_leg(lat: float, lon: float, a: Tuple[float, float], b: Tuple[float, float]) -> Tuple[float, float]:
    """(nm from the great-circle leg a to b, fraction of the leg before the nearest point).
    Spherical cross-track and along-track distance, so a leg across the date line or near a
    pole is measured as it lies, not through a flat projection (R83)."""
    r = geo.EARTH_RADIUS_NM
    d12 = geo.distance_nm(a[0], a[1], b[0], b[1]) / r
    d13 = geo.distance_nm(a[0], a[1], lat, lon) / r
    if d12 < 1e-9:
        return d13 * r, 0.0
    relative = math.radians(_bearing(a[0], a[1], lat, lon) - _bearing(a[0], a[1], b[0], b[1]))
    cross = math.asin(max(-1.0, min(1.0, math.sin(d13) * math.sin(relative))))
    along = math.acos(max(-1.0, min(1.0, math.cos(d13) / max(math.cos(cross), 1e-12))))
    if math.cos(relative) < 0:
        along = -along                                 # behind the start of the leg
    if along <= 0 or along >= d12:
        # Beyond the leg: the nearer end. On a sphere a point behind the start can still be
        # nearer the far end of a long leg (R91).
        to_a, to_b = d13 * r, geo.distance_nm(b[0], b[1], lat, lon)
        return (to_a, 0.0) if to_a <= to_b else (to_b, 1.0)
    return abs(cross) * r, along / d12


class DescentWatch:
    """One flight's top of descent. update() once per feed update; reset() at disconnect."""

    def __init__(self, lead_minutes: float = DEFAULT_LEAD_MINUTES) -> None:
        low, high = LEAD_MINUTES_RANGE
        self.lead_minutes = min(high, max(low, float(lead_minutes)))
        self.reset()

    def reset(self) -> None:
        self._arrival: Optional[str] = None
        self._altitudes: Deque[float] = deque(maxlen=LEVEL_SAMPLES)
        # The ids of the updates the altitudes came from: an id seen anywhere in the window is
        # not a new update, so ids 1, 2, 1 are two updates, not three (R84).
        self._ids: Deque[Any] = deque(maxlen=LEVEL_SAMPLES)
        self._ground = 0                              # distinct updates in a row below ON_GROUND_KT
        self._cruise_ft: Optional[float] = None
        # The cruise level when the alert became due. While set, the cruise level is held:
        # a level-off lower down (a step in the descent) must not start a second countdown.
        self._due_at_ft: Optional[float] = None

    def _level(self) -> Optional[float]:
        if len(self._altitudes) < LEVEL_SAMPLES:
            return None
        if max(self._altitudes) - min(self._altitudes) > LEVEL_TOLERANCE_FT:
            return None
        return sum(self._altitudes) / len(self._altitudes)

    def update(self, s: Sample) -> Tuple[str, Dict[str, Any]]:
        arrival = (s.arrival or "").strip().upper() or None
        fresh = s.sample_id not in self._ids
        if fresh:
            self._ids.append(s.sample_id)
            self._ground = self._ground + 1 if s.groundspeed_kt < ON_GROUND_KT else 0
        if self._ground >= ON_GROUND_SAMPLES:
            # Landed (anywhere) or still at the gate: the flight is over (R79).
            ground, ids = self._ground, self._ids
            self.reset()
            self._ground, self._ids = ground, ids
            return INACTIVE, blank_attributes(self.lead_minutes, arrival=arrival, flight_ended=True)
        if arrival is None:
            # The flight plan cleared, maybe after landing. The ground count and the update ids
            # go on, so taxiing in with no flight plan still ends the flight (R86).
            ground, ids = self._ground, self._ids
            self.reset()
            self._ground, self._ids = ground, ids
            return INACTIVE, blank_attributes(self.lead_minutes)
        if not s.airborne:
            # Not known to be airborne yet, which is not the end of a flight: after a reload the
            # takeoff latch starts unset (R75). Nothing is reset.
            return INACTIVE, blank_attributes(self.lead_minutes, arrival=arrival)
        if arrival != self._arrival:
            # A diversion is a new descent to a new field. Altitude samples stay: still level.
            self._arrival, self._cruise_ft, self._due_at_ft = arrival, None, None
        if fresh:
            self._altitudes.append(s.altitude_ft)
        level = self._level()

        if self._due_at_ft is not None and level is not None and level >= self._due_at_ft + STEP_CLIMB_FT:
            self._due_at_ft = None                     # a step climb: a new cruise, a new alert
        if self._due_at_ft is None and level is not None and level >= MIN_CRUISE_FT:
            if self._cruise_ft is None or abs(level - self._cruise_ft) >= NEW_LEVEL_FT:
                self._cruise_ft = level

        attrs = blank_attributes(self.lead_minutes, arrival=arrival)
        cruise = self._cruise_ft
        if cruise is None:
            return NOT_LEVEL, attrs
        attrs["cruise_level_ft"] = int(round(cruise / 100.0) * 100)
        if s.altitude_ft < cruise - DESCENT_STARTED_FT:
            return DESCENDING, attrs
        if s.altitude_ft > cruise + NEW_LEVEL_FT:
            return NOT_LEVEL, attrs                    # climbing to a new level, not there yet
        if s.remaining_nm is None:
            return NO_DISTANCE, attrs

        elevation = s.field_elevation_ft
        factor = wind_factor(s.groundspeed_kt, s.filed_tas_kt)
        needed = descent_distance_nm(cruise, elevation or 0.0, factor)
        to_tod = s.remaining_nm - needed
        lead_nm = max(0.0, s.groundspeed_kt) * self.lead_minutes / 60.0
        if to_tod <= 0:
            state = DESCEND_NOW
        elif to_tod <= lead_nm:
            state = APPROACHING
        else:
            state = CRUISE
        if state in DUE_STATES and self._due_at_ft is None:
            self._due_at_ft = cruise
        attrs.update({
            "distance_to_tod_nm": round(max(0.0, to_tod)),
            "minutes_to_tod": (round(max(0.0, to_tod) / s.groundspeed_kt * 60.0)
                               if s.groundspeed_kt > 0 else None),
            "descent_distance_nm": round(needed),
            "remaining_nm": round(s.remaining_nm),
            "distance_basis": s.distance_basis,
            "wind_factor": round(factor, 2),
            "field_elevation_ft": int(elevation) if elevation is not None else 0,
            "field_elevation_assumed": elevation is None,
        })
        return state, attrs
