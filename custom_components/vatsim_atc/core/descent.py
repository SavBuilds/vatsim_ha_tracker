"""Top of descent: where the descent should start, and when to say so.

No Home Assistant imports, no clock: the engine hands in one sample per feed update and
publishes what comes back. Neither the VATSIM feed nor the simulator gives a top of descent,
so it is estimated with the 3 to 1 rule from what the feed does give:

    descent distance = 3 nm per 1,000 ft to lose x wind factor + a slowdown allowance

- The level to lose from is the cruise level, found by the altitude holding steady, not the
  filed altitude: a pilot cleared lower or higher than filed descends from where they are.
- Wind factor is groundspeed over the filed true airspeed, held to WIND_FACTOR_LIMITS. The
  feed carries no wind; a tailwind at cruise makes the ground covered in the descent longer.
  Winds usually weaken lower down, so this overstates the effect, early in a tailwind and
  late in a headwind, by a few miles.
- The field elevation is not known yet: 0 ft is assumed, which starts the descent early by
  3 nm per 1,000 ft of elevation (the safe direction).

States:
  inactive      no flight: on the ground, no filed arrival, or not connected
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
# Level: LEVEL_SAMPLES distinct feed updates (about 45 s at the feed's 15 s) within
# LEVEL_TOLERANCE_FT. A climb of 500 ft/min moves 375 ft in that time, so it is not level.
LEVEL_SAMPLES = 3
LEVEL_TOLERANCE_FT = 300.0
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


class Sample(NamedTuple):
    airborne: bool
    arrival: Optional[str]
    altitude_ft: float
    groundspeed_kt: float
    # Changes with each feed update for this pilot (the feed's last_updated). A poll that sees
    # the same update again must not count as a second steady sample.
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

    Remembers which leg the aircraft was on, and searches from the leg before it onward, so a
    route that passes near itself (a dogleg) does not send the estimate back to an earlier leg."""

    def __init__(self, points: Sequence[Tuple[float, float]]) -> None:
        self.points: List[Tuple[float, float]] = list(points)
        legs = [geo.distance_nm(a[0], a[1], b[0], b[1]) for a, b in zip(self.points, self.points[1:])]
        self._legs = legs
        # _after[j] is the route length from the end of leg j to the last point.
        self._after = [0.0] * len(legs)
        for j in range(len(legs) - 2, -1, -1):
            self._after[j] = self._after[j + 1] + legs[j + 1]
        self._leg = 0

    def remaining(self, lat: float, lon: float) -> Optional[Tuple[float, float]]:
        """(distance left along the route, distance from the route), or None for a route of
        fewer than two points."""
        if len(self.points) < 2:
            return None
        best: Optional[Tuple[float, int, float]] = None      # (off-route nm, leg, fraction done)
        for j in range(max(0, self._leg - 1), len(self._legs)):
            off, t = _nearest_on_leg(lat, lon, self.points[j], self.points[j + 1])
            if best is None or off < best[0]:
                best = (off, j, t)
        off, leg, t = best
        self._leg = leg
        return (1.0 - t) * self._legs[leg] + self._after[leg], off


def _nearest_on_leg(lat: float, lon: float, a: Tuple[float, float], b: Tuple[float, float]) -> Tuple[float, float]:
    """(nm from the leg, fraction of the leg before that point). Flat-earth projection centred
    on the aircraft: within a few percent for legs of a few hundred nm, which is all this
    needs, since only which leg is nearest and roughly where on it matter."""
    k = math.cos(math.radians(lat))

    def xy(p: Tuple[float, float]) -> Tuple[float, float]:
        dlon = (p[1] - lon + 540.0) % 360.0 - 180.0            # across the date line too
        return dlon * 60.0 * k, (p[0] - lat) * 60.0

    ax, ay = xy(a)
    bx, by = xy(b)
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length2))
    px, py = ax + t * dx, ay + t * dy
    return math.hypot(px, py), t


class DescentWatch:
    """One flight's top of descent. update() once per feed update; reset() at disconnect."""

    def __init__(self, lead_minutes: float = DEFAULT_LEAD_MINUTES) -> None:
        low, high = LEAD_MINUTES_RANGE
        self.lead_minutes = min(high, max(low, float(lead_minutes)))
        self.reset()

    def reset(self) -> None:
        self._arrival: Optional[str] = None
        self._altitudes: Deque[float] = deque(maxlen=LEVEL_SAMPLES)
        self._last_id: Any = object()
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
        if not s.airborne or arrival is None:
            self.reset()
            return INACTIVE, {"arrival": arrival, "lead_minutes": self.lead_minutes}
        if arrival != self._arrival:
            # A diversion is a new descent to a new field. Altitude samples stay: still level.
            self._arrival, self._cruise_ft, self._due_at_ft = arrival, None, None
        if s.sample_id != self._last_id:
            self._last_id = s.sample_id
            self._altitudes.append(s.altitude_ft)
        level = self._level()

        if self._due_at_ft is not None and level is not None and level >= self._due_at_ft + STEP_CLIMB_FT:
            self._due_at_ft = None                     # a step climb: a new cruise, a new alert
        if self._due_at_ft is None and level is not None and level >= MIN_CRUISE_FT:
            if self._cruise_ft is None or abs(level - self._cruise_ft) >= NEW_LEVEL_FT:
                self._cruise_ft = level

        attrs: Dict[str, Any] = {"arrival": arrival, "lead_minutes": self.lead_minutes}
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
