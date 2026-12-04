"""Decides which problems are worth telling the user about, from what the engine publishes.

No Home Assistant imports. The integration turns each active problem into a Repairs issue
(issues.py); a problem that stops being active is cleared again. Every rule here used to be
a YAML automation in the alerts package.

A problem is reported only after its condition has held for a while, so a slow start or one
missed download does not raise anything.

Every time here is on the caller's monotonic clock (time.monotonic()), never the wall clock:
a clock correction must not raise or hide anything, and a resume from suspend must not raise
anything. On Linux that clock stands still while the machine is suspended, so time spent
suspended does not count toward a hold either.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

# Seconds a condition must hold before it is reported.
HOLD_FEED_UNREACHABLE = 600
HOLD_PROCESSING_ERROR = 300
HOLD_BOUNDARIES = 300
HOLD_NAVDATA = 300
HOLD_APPROACH_BOUNDARIES = 300
# A first load that is still running and has reported no error is not a failure yet. Large
# files on a slow disk can take minutes, so that case waits much longer.
HOLD_STILL_LOADING = 1800
# How long since the last good download. Shorter while a flight is on, when it matters;
# longer otherwise, so a short internet outage overnight raises nothing.
STALE_CONNECTED_SECONDS = 180
STALE_IDLE_SECONDS = 900
# The engine finishes a health check on every poll, at most about a minute apart. None for
# this long means it has stopped, or can no longer report its own health.
STALLED_SECONDS = 300
# Days past the last day of the loaded AIRAC cycle before it is reported. The cycle ends at a
# UTC date line, which is the evening before in the Americas, and nobody replaces their files
# that minute: reporting at once is noise. 2 means the second UTC day after the last valid
# one, so at least 24 hours after the cycle ended. The engine's own status still reads
# "expired" from the first day, for anyone who wants to show it.
NAVDATA_EXPIRED_GRACE_DAYS = 2
# A METAR was wanted and both sources have failed for this long. One failed refresh is not it.
HOLD_METAR = 900
# The entity that holds speech is missing or unavailable. Speech is silently held meanwhile.
HOLD_MUTE_GATE = 900
# VATSpy's airport list could not be read. It is read again only with the weekly boundary
# refresh, so the hold only rides out a load in progress.
HOLD_ADVISORY_DATA = 300
# VATSIM AIP lookups for the airport's CTAF have failed for this long. One failed lookup, or a
# short outage of my.vatsim.net, is not it; the retry is every 5 minutes.
HOLD_AIP = 900

FEED_UNREACHABLE = "feed_unreachable"
FEED_STALE = "feed_stale"
TRACKER_STALLED = "tracker_stalled"
PROCESSING_ERROR = "processing_error"
BOUNDARIES_NOT_LOADED = "boundaries_not_loaded"
APPROACH_BOUNDARIES_NOT_LOADED = "approach_boundaries_not_loaded"
NAVDATA_NOT_LOADED = "navdata_not_loaded"
NAVDATA_EXPIRED = "navdata_expired"
METAR_FAILING = "metar_failing"
POSITION_NOT_RESTORED = "position_not_restored"
MUTE_GATE_UNAVAILABLE = "mute_gate_unavailable"
ALERT_DELIVERY_FAILED = "alert_delivery_failed"
ADVISORY_DATA_NOT_LOADED = "advisory_data_not_loaded"
AIP_LOOKUP_FAILING = "aip_lookup_failing"

ALL = (FEED_UNREACHABLE, FEED_STALE, TRACKER_STALLED, PROCESSING_ERROR, BOUNDARIES_NOT_LOADED,
       APPROACH_BOUNDARIES_NOT_LOADED, NAVDATA_NOT_LOADED, NAVDATA_EXPIRED, METAR_FAILING, POSITION_NOT_RESTORED, MUTE_GATE_UNAVAILABLE,
       ALERT_DELIVERY_FAILED, ADVISORY_DATA_NOT_LOADED, AIP_LOOKUP_FAILING)
# What a push for each problem says. The full text is in the repair itself.
PUSH_TITLES = {
    FEED_UNREACHABLE: "VATSIM feed has not been reachable since the tracker started",
    FEED_STALE: "VATSIM feed is not updating",
    TRACKER_STALLED: "VATSIM tracker has stopped",
    PROCESSING_ERROR: "VATSIM tracker cannot process the feed",
    BOUNDARIES_NOT_LOADED: "VATSIM sector boundaries are not loaded",
    APPROACH_BOUNDARIES_NOT_LOADED: "VATSIM approach boundaries are not loaded",
    NAVDATA_NOT_LOADED: "VATSIM navigation data did not load",
    NAVDATA_EXPIRED: "VATSIM navigation data has expired",
    METAR_FAILING: "VATSIM METAR lookups are failing",
    POSITION_NOT_RESTORED: "VATSIM saved aircraft position could not be read",
    MUTE_GATE_UNAVAILABLE: "VATSIM speech is held: the hold entity is unavailable",
    ALERT_DELIVERY_FAILED: "A VATSIM alert could not be delivered",
    ADVISORY_DATA_NOT_LOADED: "VATSIM airport list did not load",
    AIP_LOOKUP_FAILING: "VATSIM CTAF lookups are failing",
}
# The tracker is not doing its job at all. Everything else is a degraded feature.
ERRORS = frozenset({FEED_UNREACHABLE, TRACKER_STALLED, PROCESSING_ERROR})

Health = Tuple[Any, Mapping[str, Any]]


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _text(value: Any, fallback: str) -> str:
    text = str(value).strip() if value is not None else ""
    return text[:300] if text else fallback


class ProblemWatch:
    """Call evaluate() regularly. It remembers when each condition first became true."""

    def __init__(self, started: float) -> None:
        self._started = started
        self._since: Dict[str, float] = {}
        self._success_seen: Tuple[float, float] = (0.0, started)   # (last_success_ts, when it changed)
        self._active: Dict[str, Dict[str, str]] = {}
        self._quiet_before = False
        # Problems seen to be fixed in the last evaluate(): not merely "not raised yet" (a hold
        # still running looks the same), but positive evidence, such as a download that worked
        # or data that loaded. A record of an earlier push is let go only on this evidence.
        self.healthy: Set[str] = set()

    def _held(self, key: str, condition: bool, now: float, hold: float) -> bool:
        if not condition:
            self._since.pop(key, None)
            return False
        return now - self._since.setdefault(key, now) >= hold

    def evaluate(self, now: float, health: Optional[Health], pilot_connected: bool,
                 last_health_check: Optional[float],
                 alerts: Optional[Mapping[str, Any]] = None) -> Dict[str, Dict[str, str]]:
        """Active problems, each with the text to fill into its message. Placeholders are kept
        to values that do not change every poll, so an issue is not rewritten constantly.

        now and last_health_check are monotonic seconds. last_health_check is when the engine
        last finished working out its health, whether or not anything changed; other entities
        being published does not count, or a fault in the health report itself would be hidden.

        alerts is what the alert sender knows and the engine does not: "gate" is
        (entity id, its state) when an entity holds speech, and "delivery_error" is the text
        of the last push or speech call that failed, until one works again.
        """
        self.healthy = set()
        outside = self._outside(now, alerts or {})
        quiet_for = now - (last_health_check if last_health_check is not None else self._started)
        quiet, quiet_before = quiet_for > STALLED_SECONDS, self._quiet_before
        self._quiet_before = quiet
        if quiet and not quiet_before:
            # The caller reads the health and the time of its last check one after the other,
            # from another thread, and can catch the moment between the two being written.
            # One quiet reading changes nothing; the next check, 30 s on, settles it.
            return {**self._active, **outside}
        if quiet:
            # What was last published is stale, so nothing can be judged from it. Problems
            # already reported stay as they are: clearing them here and raising them again
            # afterwards would notify twice for one fault.
            return {**self._active, **outside, TRACKER_STALLED: {}}
        if health is None:
            return outside                # nothing published yet, and still inside the grace time
        _state, attrs = health
        active: Dict[str, Dict[str, str]] = {}
        self.healthy.add(TRACKER_STALLED)  # the engine is reporting its health again

        last_success = _number(attrs.get("last_success_ts"))
        failures = _number(attrs.get("consecutive_failures"))
        if self._held(FEED_UNREACHABLE, last_success == 0 and failures > 0, now, HOLD_FEED_UNREACHABLE):
            active[FEED_UNREACHABLE] = {}
        # The age of the last good download is measured from when this watch saw the value
        # change, not by subtracting a wall-clock timestamp.
        if last_success != self._success_seen[0]:
            self._success_seen = (last_success, now)
        if last_success > 0:
            self.healthy.add(FEED_UNREACHABLE)
            if self._success_seen[1] > self._started:
                self.healthy.add(FEED_STALE)   # a download that worked since this start
        limit = STALE_CONNECTED_SECONDS if pilot_connected else STALE_IDLE_SECONDS
        if last_success > 0 and now - self._success_seen[1] > limit:
            active[FEED_STALE] = {}

        if self._held(PROCESSING_ERROR, attrs.get("timestamp_status") == "processing_error", now,
                      HOLD_PROCESSING_ERROR):
            active[PROCESSING_ERROR] = {}
        if attrs.get("timestamp_status") == "ok":
            self.healthy.add(PROCESSING_ERROR)

        geometry = attrs.get("geometry_status")
        geometry_error = _text(attrs.get("last_geometry_refresh_error"), "")
        missing = geometry is not None and geometry != "ready"
        # Both are evaluated every time, so each keeps its own start time.
        failed = self._held(BOUNDARIES_NOT_LOADED, missing and bool(geometry_error), now, HOLD_BOUNDARIES)
        slow = self._held(BOUNDARIES_NOT_LOADED + "_slow", missing, now, HOLD_STILL_LOADING)
        if failed or slow:
            active[BOUNDARIES_NOT_LOADED] = {"error": geometry_error or "no error was recorded"}
        if geometry == "ready":
            self.healthy.add(BOUNDARIES_NOT_LOADED)

        # The approach file is set but gave nothing while the centre boundaries loaded: the
        # engine runs on without approach and departure coverage, and says so only here
        # (review pass 12, R52). Not loaded at all is boundaries_not_loaded's case.
        app_dep = attrs.get("app_dep_status")
        if self._held(APPROACH_BOUNDARIES_NOT_LOADED, app_dep == "configured_but_empty", now,
                      HOLD_APPROACH_BOUNDARIES):
            active[APPROACH_BOUNDARIES_NOT_LOADED] = {
                "error": _text(attrs.get("last_simaware_error"), "no error was recorded")}
        if app_dep in ("active", "disabled"):
            self.healthy.add(APPROACH_BOUNDARIES_NOT_LOADED)

        navdata = attrs.get("navdata_status")
        navdata_error = _text(attrs.get("last_navdata_refresh_error"), "")
        # A finished load that came out empty or with files missing, or any load that raised.
        # The last covers a failed reload too, where the older data stays in use and the
        # status still reads active.
        broken = navdata == "configured_but_empty" or bool(navdata_error) \
            or _number(attrs.get("navdata_load_issue_count")) > 0
        failed = self._held(NAVDATA_NOT_LOADED, broken, now, HOLD_NAVDATA)
        slow = self._held(NAVDATA_NOT_LOADED + "_slow", navdata == "configured_but_unloaded", now,
                          HOLD_STILL_LOADING)
        if navdata in ("active", "expired", "disabled") and not broken:
            self.healthy.add(NAVDATA_NOT_LOADED)
        if navdata in ("active", "disabled"):
            self.healthy.add(NAVDATA_EXPIRED)
        if failed or slow:
            active[NAVDATA_NOT_LOADED] = {
                "status": _text(navdata, "unknown"),
                "error": navdata_error or "no error was recorded"}
        if navdata == "expired" and _number(attrs.get("navdata_days_expired")) >= NAVDATA_EXPIRED_GRACE_DAYS:
            active[NAVDATA_EXPIRED] = {
                "cycle": _text(attrs.get("navdata_cycle"), "unknown"),
                "valid_until": _text(attrs.get("navdata_valid_until"), "an unknown date")}
        if self._held(METAR_FAILING, attrs.get("metar_status") == "error", now, HOLD_METAR):
            active[METAR_FAILING] = {"error": _text(attrs.get("last_metar_error"), "no error was recorded")}
        # idle and pending prove nothing: no lookup was wanted, or none has finished.
        if attrs.get("metar_status") in ("ok", "not_found", "disabled"):
            self.healthy.add(METAR_FAILING)
        advisory = attrs.get("advisory_data_status")
        if self._held(ADVISORY_DATA_NOT_LOADED, advisory == "error", now, HOLD_ADVISORY_DATA):
            active[ADVISORY_DATA_NOT_LOADED] = {
                "error": _text(attrs.get("last_advisory_error"), "no error was recorded")}
        if advisory == "ready":
            self.healthy.add(ADVISORY_DATA_NOT_LOADED)
        if self._held(AIP_LOOKUP_FAILING, attrs.get("aip_status") == "error", now, HOLD_AIP):
            active[AIP_LOOKUP_FAILING] = {"error": _text(attrs.get("last_aip_error"), "no error was recorded")}
        if attrs.get("aip_status") == "ok":
            self.healthy.add(AIP_LOOKUP_FAILING)
        restore_error = _text(attrs.get("last_aircraft_restore_error"), "")
        if restore_error:
            active[POSITION_NOT_RESTORED] = {"error": restore_error}
        else:
            self.healthy.add(POSITION_NOT_RESTORED)   # the restore runs before the first publish
        self._active = active
        return {**active, **outside}

    def _outside(self, now: float, alerts: Mapping[str, Any]) -> Dict[str, Dict[str, str]]:
        """Problems that do not come from the engine's health, so a stopped engine neither
        hides nor freezes them."""
        found: Dict[str, Dict[str, str]] = {}
        gate = alerts.get("gate")
        broken = gate is not None and gate[1] not in ("on", "off")
        if self._held(MUTE_GATE_UNAVAILABLE, broken, now, HOLD_MUTE_GATE):
            found[MUTE_GATE_UNAVAILABLE] = {"entity": _text(gate[0], "unknown"), "state": _text(gate[1], "missing")}
        elif not broken and alerts:
            self.healthy.add(MUTE_GATE_UNAVAILABLE)
        delivery_error = _text(alerts.get("delivery_error"), "")
        if delivery_error:
            found[ALERT_DELIVERY_FAILED] = {"error": delivery_error}
        elif alerts.get("delivery_ok"):
            # No error since start proves nothing when nothing was sent; a delivery that worked does.
            self.healthy.add(ALERT_DELIVERY_FAILED)
        return found


# A repair already pushed is not pushed again when a reload or restart raises it again: the
# issues are not persistent, so without a record every reload re-announces a lasting fault.
# A key carried over from before the start is kept until it is raised again (the same fault,
# not pushed) or until the fault is seen to be fixed (ProblemWatch.healthy; the next one is
# new and is pushed). A hold that starts late cannot outlast it. This limit is only for a
# problem never seen either way, such as speech never tried: after it, a fault is pushed again.
PUSH_RECORD_CARRY_SECONDS = 6 * 3600


class PushRecord:
    """Which problems have been pushed during the fault that is still going on."""

    def __init__(self, carried: Iterable[str], started: float) -> None:
        self._carried = {k for k in carried if isinstance(k, str)}
        self._live: set = set()
        self._started = started

    def should_push(self, key: str) -> bool:
        return key not in self._carried and key not in self._live

    def raised(self, key: str) -> bool:
        """The problem was raised in this run. True when the stored keys changed."""
        changed = self.should_push(key)
        self._carried.discard(key)
        self._live.add(key)
        return changed

    def cleared(self, key: str) -> bool:
        """The problem was seen to clear: the next time it is a new fault, and is pushed."""
        changed = key in self._carried or key in self._live
        self._carried.discard(key)
        self._live.discard(key)
        return changed

    def seen_fixed(self, key: str) -> bool:
        """A carried problem was seen to be fixed before it was raised in this run: the next
        time it is a new fault. True when the stored keys changed."""
        if key in self._carried:
            self._carried.discard(key)
            return True
        return False

    def expire(self, now: float) -> bool:
        if self._carried and now - self._started >= PUSH_RECORD_CARRY_SECONDS:
            self._carried.clear()
            return True
        return False

    def keys(self) -> List[str]:
        return sorted(self._carried | self._live)
