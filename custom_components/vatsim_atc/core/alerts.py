"""Decides when the four flight alerts are due, and what they say.

No Home Assistant imports. alerts.py runs these rules on what the engine publishes and does
the sending. Every rule here used to be a YAML automation in the alerts package, and behaves
the same way, except top of descent, which is new in 2.0.0b23.

A state is the pair the engine publishes: (state, attributes). None means not published yet.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Tuple

State = Optional[Tuple[Any, Mapping[str, Any]]]

COVERAGE = "binary_sensor.vatsim_atc_coverage"
NEXT_SECTOR = "sensor.vatsim_next_sector"
DESTINATION = "sensor.vatsim_destination"
PILOT_CONNECTED = "binary_sensor.vatsim_pilot_connected"
DESCENT = "sensor.vatsim_top_of_descent"
SOURCES = (COVERAGE, NEXT_SECTOR, DESTINATION, DESCENT)

CONTROLLER_ONLINE = "controller_online"
NEXT_CONTROLLER = "next_controller"
ATIS_CHANGE = "atis_change"
TOP_OF_DESCENT = "top_of_descent"
KINDS = (CONTROLLER_ONLINE, NEXT_CONTROLLER, ATIS_CHANGE, TOP_OF_DESCENT)

# A controller who logs on and straight off again is not announced.
CONTROLLER_ONLINE_CONFIRM_SECONDS = 20

MODE_DISABLED = "disabled"
MODE_PUSH_AND_SPEAKER = "push_and_speaker"
MODE_PUSH_ONLY = "push_only"
MODE_SPEAKER_ONLY = "speaker_only"
MODES = (MODE_DISABLED, MODE_PUSH_AND_SPEAKER, MODE_PUSH_ONLY, MODE_SPEAKER_ONLY)
# A new install has one push target, the sidebar notice, and no speakers.
DEFAULT_MODE = MODE_PUSH_ONLY

# The alerts package's helpers. Read once, when the integration's own controls have no saved
# state (an upgrade from the package), so the user's choices carry over. Speakers are not
# here: the package named its speaker switches by room, the integration names them by media
# player, and the two cannot be matched.
LEGACY_MODE_ENTITY = "input_select.vatsim_alert_mode"
_LEGACY_MODES = {"Disabled": MODE_DISABLED, "Push + Speaker": MODE_PUSH_AND_SPEAKER,
                 "Push Only": MODE_PUSH_ONLY, "Speaker Only": MODE_SPEAKER_ONLY}
LEGACY_SWITCHES = {CONTROLLER_ONLINE: "input_boolean.vatsim_alerts_immediate",
                   NEXT_CONTROLLER: "input_boolean.vatsim_alerts_lookahead",
                   ATIS_CHANGE: "input_boolean.vatsim_alerts_atis"}

_NO_CALLSIGN = (None, "", "unknown")
# Lookahead states that name no controller ahead.
_NEXT_SECTOR_QUIET = frozenset({
    None, "unknown", "unavailable", "none", "matches", "skipped_low_speed", "skipped_unstable_heading",
    "skipped_insufficient_history"})
_ATIS_STATES = ("in_range", "departure", "selected")
_PHONETIC = {
    "A": "Alpha", "B": "Bravo", "C": "Charlie", "D": "Delta", "E": "Echo", "F": "Foxtrot", "G": "Golf",
    "H": "Hotel", "I": "India", "J": "Juliett", "K": "Kilo", "L": "Lima", "M": "Mike", "N": "November",
    "O": "Oscar", "P": "Papa", "Q": "Quebec", "R": "Romeo", "S": "Sierra", "T": "Tango", "U": "Uniform",
    "V": "Victor", "W": "Whiskey", "X": "X-ray", "Y": "Yankee", "Z": "Zulu"}

# (title, text) or (title, text, spoken): written text names the position and its callsign,
# "Miami Center (MIA_06_CTR)", and speech says only the name, since a speaker reads a callsign
# out letter by letter. Without a name both are the callsign, as before.
Message = Tuple[str, ...]


def _position(attrs: Mapping[str, Any], callsign: str, prefix: str) -> Tuple[str, ...]:
    name = attrs.get("controller_name")
    if not isinstance(name, str) or not name.strip():
        return (f"{prefix}{callsign}.",)
    return (f"{prefix}{name} ({callsign}).", f"{prefix}{name}.")


def push_enabled(mode: str) -> bool:
    return mode in (MODE_PUSH_AND_SPEAKER, MODE_PUSH_ONLY)


def speech_enabled(mode: str) -> bool:
    return mode in (MODE_PUSH_AND_SPEAKER, MODE_SPEAKER_ONLY)


def legacy_mode(state: Optional[str]) -> Optional[str]:
    """The mode the package's select stood at, or None when it is absent or unreadable."""
    return _LEGACY_MODES.get(state) if state is not None else None


def legacy_switch(state: Optional[str]) -> Optional[bool]:
    return {"on": True, "off": False}.get(state) if state is not None else None


def _parts(state: State) -> Tuple[Any, Mapping[str, Any]]:
    return (None, {}) if state is None else (state[0], state[1] or {})


def controller_online_started(old: State, new: State) -> bool:
    """Coverage has just become controlled. The engine marks a position restored after a
    restart as "restored", so this is not true for a controller who was already there. Nor
    after a reload, whose new tracker reports "became_controlled" for the controller that was
    already covering you (review pass 12, R50)."""
    before_state, before = _parts(old)
    state, after = _parts(new)
    if before_state == "on" and state == "on" \
            and before.get("controller_callsign") == after.get("controller_callsign"):
        return False
    return after.get("last_change_reason") == "became_controlled" \
        and before.get("last_change_reason") != "became_controlled"


def controller_online_message(coverage: State) -> Optional[Message]:
    """The announcement, if the controller is still there when the wait is over."""
    state, attrs = _parts(coverage)
    callsign = attrs.get("controller_callsign")
    if state != "on" or callsign in _NO_CALLSIGN:
        return None
    return ("VATSIM ATC Online",) + _position(attrs, callsign, "Attention. ATC is now online: ")


def covering_controller(state: State) -> Optional[str]:
    """The controller a coverage state says is covering you, or None."""
    if state is None:
        return None
    value, attrs = _parts(state)
    callsign = attrs.get("controller_callsign")
    return callsign if value == "on" and callsign not in _NO_CALLSIGN else None


def next_controller_named(state: State) -> Optional[str]:
    """The controller a next-sector state names, or None for one that names no one."""
    if state is None:
        return None
    value, attrs = _parts(state)
    callsign = attrs.get("controller_callsign")
    if value in _NEXT_SECTOR_QUIET or callsign in _NO_CALLSIGN:
        return None
    return callsign


def next_controller_message(old: State, new: State) -> Optional[Message]:
    if new is None:
        return None
    before_state, before = _parts(old)
    state, attrs = _parts(new)
    callsign = attrs.get("controller_callsign")
    if before_state == state and before.get("controller_callsign") == callsign:
        return None
    if state in _NEXT_SECTOR_QUIET or callsign in _NO_CALLSIGN:
        return None
    return ("VATSIM Next ATC",) + _position(attrs, callsign, "Heads up. Next likely controller: ")


def atis_change_message(old: State, new: State, pilot_connected: bool) -> Optional[Message]:
    """A new information letter for the same airport, during a flight. The first letter seen
    for an airport is not a change."""
    if old is None or new is None or not pilot_connected:
        return None
    before_state, before = _parts(old)
    state, attrs = _parts(new)
    old_code, code = before.get("atis_code"), attrs.get("atis_code")
    if before_state != state or state not in _ATIS_STATES:
        return None
    if before.get("airport") != attrs.get("airport") or attrs.get("session") != "connected":
        return None
    if old_code in (None, "") or code in (None, "") or old_code == code:
        return None
    letter = str(code).upper()
    return "VATSIM ATIS", f"{attrs.get('airport')} ATIS is now information {_PHONETIC.get(letter, letter)}."


def atis_shown(state: State) -> bool:
    """A destination state that shows an information letter for an airport."""
    if state is None:
        return False
    value, attrs = _parts(state)
    return value in _ATIS_STATES and bool(attrs.get("airport")) and attrs.get("atis_code") not in (None, "")


def atis_board(state: State) -> Optional[Tuple[Any, Any]]:
    """(state, airport) of a destination state that shows a letter, else None: which board a
    letter is on, so a departure board seen during a reload's warm-up is not compared with
    the destination's (review pass 14, R69)."""
    if not atis_shown(state):
        return None
    value, attrs = _parts(state)
    return value, attrs.get("airport")


# core/descent.py's states that the alert is for, as plain strings: no import of the engine side.
_DESCENT_DUE = ("approaching", "descend_now")


def descent_key(state: State) -> Optional[Tuple[Any, Any]]:
    """(arrival, cruise level) of a top of descent state that is due, else None. The alert is
    said once per key: approaching then descend_now at the same level is one alert, a step
    climb or a diversion is a new one."""
    value, attrs = _parts(state)
    if value not in _DESCENT_DUE or not attrs.get("arrival"):
        return None
    return attrs.get("arrival"), attrs.get("cruise_level_ft")


# core/descent.py STEP_CLIMB_FT, copied for the same reason (a test keeps them equal).
_DESCENT_STEP_CLIMB_FT = 2000


def descent_already_said(key: Optional[Tuple[Any, Any]], said: Optional[Tuple[Any, Any]]) -> bool:
    """Whether the alert for key was already given as said. The same arrival counts as said
    unless the level is a step climb above the one it was given at, the rule the tracker
    applies (core/descent.py). Compared here too because a reload starts a new tracker that
    no longer knows that level: a level-off lower in the descent, or the cruise read 60 ft
    higher and rounded up, would otherwise be a new alert (review pass 17, R87)."""
    if key is None or said is None:
        return False
    if key == said:
        return True
    if key[0] != said[0]:
        return False                                    # a diversion: a new descent
    try:
        return float(key[1]) < float(said[1]) + _DESCENT_STEP_CLIMB_FT
    except (TypeError, ValueError):
        return False


def descent_finished(state: State) -> bool:
    """The flight is over (on the ground, or disconnected). Not an inactive state that only
    means airborne is not known yet, as on the first polls after a reload (review pass 16, R75)."""
    if state is None:
        return False
    value, attrs = _parts(state)
    return value == "inactive" and attrs.get("flight_ended") is True


def descent_message(state: State) -> Optional[Message]:
    if descent_key(state) is None:
        return None
    value, attrs = _parts(state)
    arrival = attrs.get("arrival")
    if value == "descend_now":
        return "VATSIM Top of Descent", f"At top of descent for {arrival}. Request descent."
    minutes, miles = attrs.get("minutes_to_tod"), attrs.get("distance_to_tod_nm")
    if minutes is None or miles is None:
        return "VATSIM Top of Descent", f"Top of descent for {arrival} is close."
    unit = "minute" if minutes == 1 else "minutes"
    return ("VATSIM Top of Descent",
            f"Top of descent for {arrival} in about {minutes} {unit}, {miles} nm.",
            f"Top of descent for {arrival} in about {minutes} {unit}, {miles} miles.")


FEED_HEALTH = "sensor.vatsim_feed_health"
_APPROACH_PENDING = ("configured_but_unloaded", "configured_but_empty")


def approach_boundaries_pending(health: State) -> bool:
    """Approach boundaries are set up but not in use, so coverage is worked out from centres
    alone and an approach controller covering you reads as no one (review pass 14, R66). The
    tracker publishes health on every poll and coverage only after two polls agree, so health
    is there first; with no health at all this says no."""
    if health is None:
        return False
    return _parts(health)[1].get("app_dep_status") in _APPROACH_PENDING


def still_due(kind: str, published: Mapping[str, State]) -> bool:
    """Checked again when an alert's turn to be sent comes, which can be after an earlier
    announcement has played. As in the package's queued ATIS automation, an ATIS change is not
    announced once the flight or the destination's session has ended."""
    if kind == TOP_OF_DESCENT:
        # Still connected and still due: a descent begun while another alert played is past it.
        pilot, _ = _parts(published.get(PILOT_CONNECTED))
        return pilot == "on" and descent_key(published.get(DESCENT)) is not None
    if kind != ATIS_CHANGE:
        return True
    pilot, _ = _parts(published.get(PILOT_CONNECTED))
    _, attrs = _parts(published.get(DESTINATION))
    return pilot == "on" and attrs.get("session") == "connected"


def mute_gate_holds(gate_state: Optional[str]) -> bool:
    """Speech is held unless the gate entity reads exactly off. None means no gate is set.
    A gate that is missing or unavailable holds speech too: the safe direction."""
    return gate_state is not None and gate_state != "off"


def mute_gate_broken(gate_state: Optional[str]) -> bool:
    return gate_state is not None and gate_state not in ("on", "off")
