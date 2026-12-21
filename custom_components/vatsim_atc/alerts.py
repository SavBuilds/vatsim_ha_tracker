"""Sends the flight alerts and the pushes for problems: the part the alerts package used to do.

core/alerts.py decides when an alert is due and what it says. This file listens to what the
engine publishes, applies the user's choices (alert mode, the switch per alert, the switch per
speaker, the entity that holds speech) and makes the service calls.

A call that fails is logged and remembered, never raised: one dead speaker must not stop the
rest. What is remembered is reported as a repair by issues.py, so a failure is not silent.

Announcements go one at a time: each waits until the service calls of the one before have
returned. A TTS call returns once the player has been told to play, not when it has finished,
so a player may still cut off speech that is playing. At most one announcement of each kind
waits; a newer one replaces it. A service call that does not answer within CALL_TIMEOUT_SECONDS
is given up and reported, so one stuck speaker cannot hold up everything after it.

Everything sent, the test button included, runs as a task of the config entry, so unloading
the entry or stopping Home Assistant cancels a delivery still under way.
"""
from __future__ import annotations

import asyncio
import logging
import time
from functools import partial
from typing import Any, Callable, Coroutine, Dict, List, Mapping, Optional, Set, Tuple

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_call_later

from .const import (
    CONF_MUTE_GATE, CONF_NOTIFY_TARGETS, CONF_PUSH_REPAIRS, CONF_SPEAKERS, CONF_TTS_ENTITY,
    DEFAULT_NOTIFY_TARGETS, DOMAIN, ENTITY_TARGET_PREFIX, SERVICE_TARGET_PREFIX, SIDEBAR_TARGET, signal_for,
)
from .core import alerts as rules
from .core.problems import PUSH_TITLES
from .host import Tracker

_LOGGER = logging.getLogger(__name__)

TEST = "test"
SPEECH_HELD_NOTICE = "vatsim_speech_held"
# A notify or TTS call normally returns in well under a second. One that has not answered in a
# minute is treated as failed, so it releases the queue and is reported as a delivery repair.
CALL_TIMEOUT_SECONDS = 60
# What a stopped sender had last acted on, per entry, for the sender a reload makes next. The
# new tracker publishes from nothing, so without this a reload announces the controller you
# already heard about (review pass 12, R50). Older than this, it no longer says what you heard.
BASELINES = f"{DOMAIN}_alert_baselines"
BASELINE_MAX_AGE_SECONDS = 600.0
# How long after a reload what was carried over can still hold an alert back. The new tracker
# names a controller again within about a minute (three polls of heading history, after the
# boundaries load); past this, a quiet state is a real one (review pass 13, R62).
RELOAD_WARMUP_SECONDS = 180.0


@callback
def forget_baseline(hass: HomeAssistant, entry_id: str) -> None:
    """For a removed entry: nothing will read it."""
    hass.data.get(BASELINES, {}).pop(entry_id, None)


class AlertManager:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, tracker: Tracker) -> None:
        self._hass, self._entry, self._tracker = hass, entry, tracker
        options = entry.options
        self.notify_targets: List[str] = list(options.get(CONF_NOTIFY_TARGETS, DEFAULT_NOTIFY_TARGETS))
        self.speaker_players: List[str] = list(options.get(CONF_SPEAKERS, ()))
        self.tts_entity: Optional[str] = options.get(CONF_TTS_ENTITY) or None
        self.gate_entity: Optional[str] = options.get(CONF_MUTE_GATE) or None
        self.push_repairs: bool = bool(options.get(CONF_PUSH_REPAIRS, True))
        # Set by the select and switch entities, which restore their last value at start.
        self.mode: str = rules.DEFAULT_MODE
        self.enabled: Dict[str, bool] = {kind: True for kind in rules.KINDS}
        self.speakers: Dict[str, bool] = {player: True for player in self.speaker_players}
        # Text of the last push or speech call that failed, until a later one works.
        self.push_error: Optional[str] = None
        # One entry per speaker, so a run that stops part way (a hold) changes only the speakers
        # it reached and the others keep their failure (pass 10, R48).
        self.speech_errors: Dict[str, str] = {}
        # The speech-held notice, kept apart so its recovery cannot clear a speaker's failure.
        self.notice_error: Optional[str] = None
        # A push, and a speech, that worked since start: the evidence for the problem watch that
        # an earlier delivery failure is over (core/problems.py, ProblemWatch.healthy). Kept
        # apart because a carried failure does not say which of the two it was (pass 9, R43).
        self.push_ok = False
        self.speech_ok = False
        # What was already published when this sender was made, and so already handled by the
        # one before it (a reload). Empty at a full startup, where nothing has been announced
        # yet and everything published before start() is replayed (pass 9, R45). Home
        # Assistant is "running" from CoreState.starting on (core.py, is_running).
        carried = hass.data.get(BASELINES, {}).pop(entry.entry_id, None)
        # What the sender before a reload had said, held until the new tracker, which starts
        # from nothing and warms up through states that name no one, says something real:
        # - the next controller already announced: not announced again by name;
        # - the controller covering you: not "online" again;
        # - a controller-online wait still running: carried on for the time it had left, not
        #   dropped and not treated as said (R61);
        # - the destination's ATIS letter: compared with the first letter shown again on the
        #   same board (R60, R69).
        # Each is used once, and none outlives RELOAD_WARMUP_SECONDS after start (R62). Until
        # used, each is handed on again by stop(), so a second reload keeps it (R67).
        self._carried_next: Optional[str] = None
        self._carried_coverage: Optional[str] = None
        self._carried_confirm: Optional[Tuple[str, float]] = None      # (callsign, monotonic deadline)
        self._carried_destination: Optional[Any] = None
        self._carry_until = 0.0
        self._carried_states: Dict[str, Any] = {}                       # as published before the reload
        # (arrival, cruise level) of the last top of descent alert that became due. Carried over
        # a reload whatever the age limit on the rest: the new tracker starts from "not level"
        # and would otherwise give the same alert again once it sees the level.
        self._descent_said: Optional[Tuple[Any, Any]] = None
        if carried is not None and len(carried) > 3:
            self._descent_said = carried[3]
        if not hass.is_running:
            self._baseline: Dict[str, Any] = {}
        elif carried is not None and time.monotonic() - carried[0] <= BASELINE_MAX_AGE_SECONDS:
            self._baseline = dict(carried[1])
            self._carried_states = dict(carried[1])
            self._carried_next = rules.next_controller_named(self._baseline.get(rules.NEXT_SECTOR))
            self._carried_coverage = rules.covering_controller(self._baseline.get(rules.COVERAGE))
            self._carried_confirm = carried[2] if len(carried) > 2 else None
            destination = self._baseline.get(rules.DESTINATION)
            self._carried_destination = destination if rules.atis_shown(destination) else None
        else:
            self._baseline = dict(tracker.published)
        self._previous: Dict[str, Any] = {}
        self._unsubscribe: List[Callable[[], None]] = []
        self._cancel_confirm: Optional[Callable[[], None]] = None
        self._confirm_for: Optional[Tuple[str, float]] = None           # the wait running now
        # One announcement at a time. Two alerts from one feed update would otherwise talk
        # over each other, and on many players the second cuts the first off.
        self._lock = asyncio.Lock()
        self._tasks: Set["asyncio.Task[Any]"] = set()
        self._stopped = False
        # The newest message of each kind still waiting for its turn, and the kinds that have a
        # task waiting for the lock. Bounds the queue at one per kind.
        self._pending: Dict[str, Tuple[Tuple[str, ...], Optional[str]]] = {}
        self._waiting: Set[str] = set()

    # ---- lifecycle -------------------------------------------------------------------------

    @callback
    def async_started(self, _hass: HomeAssistant) -> None:
        """Start once Home Assistant has started. The alert mode select and the switches carry
        an upgrading user's package settings over at that moment (select.py, switch.py), and
        they are registered first, so no alert goes out on the defaults before them."""
        if not self._stopped:
            self.start()

    @callback
    def start(self) -> None:
        for source in rules.SOURCES:
            self._previous[source] = self._baseline.get(source)
            # A partial of a @callback method is still run on the event loop. A lambda is not
            # recognised as one, and Home Assistant would run it in a worker thread.
            self._unsubscribe.append(async_dispatcher_connect(
                self._hass, signal_for(self._entry.entry_id, source), partial(self._on_publish, source)))
        self._baseline = {}
        self._carry_until = time.monotonic() + RELOAD_WARMUP_SECONDS
        # Publications made between setup and now were not heard: listening starts only once
        # Home Assistant has started. Each source that changed is handled once, as one change
        # from the baseline to what is published now (_on_publish sees nothing new twice).
        for source in rules.SOURCES:
            self._on_publish(source)

    @callback
    def stop(self) -> None:
        """Stop listening and cancel anything still being sent. Runs on unload, on removal and
        when Home Assistant stops. Safe to call twice."""
        if not self._stopped and self._unsubscribe:
            # Started and listening: hand what it acted on to the sender a reload makes next.
            self._hass.data.setdefault(BASELINES, {})[self._entry.entry_id] = self._carry_forward()
        self._stopped = True
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        if self._cancel_confirm is not None:
            self._cancel_confirm()
            self._cancel_confirm = None
        for task in list(self._tasks):
            task.cancel()

    @callback
    def _spawn(self, job: Coroutine[Any, Any, None], name: str) -> None:
        if self._stopped:
            job.close()                 # never started: nothing to send for an entry that is gone
            return
        # A task of the entry, not of Home Assistant: the entry's unload cancels its background
        # tasks (config_entries.py, _async_process_on_unload), and stop() cancels them as well.
        task = self._entry.async_create_background_task(self._hass, job, f"vatsim_atc alert {name}")
        if not task.done():
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    # ---- what the engine published -----------------------------------------------------------

    def _carry_forward(self) -> Tuple[float, Dict[str, Any], Optional[Tuple[str, float]], Any]:
        """What the next sender needs: what was acted on and the wait still running. Whatever
        was carried into this sender and not yet used is handed on as it came, not replaced by
        the warm-up states that hid it (R67)."""
        previous = dict(self._previous)
        confirm = self._confirm_for if self._cancel_confirm is not None else None
        if time.monotonic() <= self._carry_until:
            if self._carried_coverage is not None:
                previous[rules.COVERAGE] = self._carried_states.get(rules.COVERAGE)
            if self._carried_next is not None:
                previous[rules.NEXT_SECTOR] = self._carried_states.get(rules.NEXT_SECTOR)
            if self._carried_destination is not None:
                previous[rules.DESTINATION] = self._carried_destination
            if confirm is None:
                confirm = self._carried_confirm
        # A top of descent alert still waiting for its turn was marked said but never played:
        # handed on as not said, so the next sender gives it if it is due again (R88).
        said = None if rules.TOP_OF_DESCENT in self._pending else self._descent_said
        return time.monotonic(), previous, confirm, said

    @callback
    def _on_publish(self, source: str) -> None:
        published = self._tracker.published
        old, new = self._previous.get(source), published.get(source)
        if new is None:
            return                      # nothing published yet: keep what is known (R60)
        if new is old:
            return                      # two publishes close together: the first call saw both
        self._previous[source] = new
        if time.monotonic() > self._carry_until:
            self._carried_next = self._carried_coverage = self._carried_destination = None
            self._carried_confirm = None
        if source == rules.COVERAGE:
            if self._carried_coverage is not None or self._carried_confirm is not None:
                covering = rules.covering_controller(new)
                carried, confirm = self._carried_coverage, self._carried_confirm
                if covering is None or covering not in (carried, confirm and confirm[0]):
                    if rules.approach_boundaries_pending(published.get(rules.FEED_HEALTH)):
                        # Worked out without the approach boundaries: an approach controller
                        # who is still there reads as someone else or no one. Held until
                        # they load, or the carry runs out (R66).
                        return
                # Otherwise the tracker publishes coverage only once it is settled, so its
                # first coverage after a reload is real, uncovered included (R62).
                self._carried_coverage = self._carried_confirm = None
                if covering is not None and confirm is not None and covering == confirm[0]:
                    # The switch is read here as on any change (R68).
                    if self.enabled.get(rules.CONTROLLER_ONLINE, True):
                        self._start_confirm(covering, max(0.0, confirm[1] - time.monotonic()))
                    return
                if covering is not None and covering == carried:
                    return                      # the controller who was there before the reload
            # The switch is read at the change as well as when the wait is over, as the
            # automation's condition did: a change while the alert is off is not announced.
            if rules.controller_online_started(old, new) and self.enabled.get(rules.CONTROLLER_ONLINE, True):
                self._start_confirm(rules.covering_controller(new) or "",
                                    rules.CONTROLLER_ONLINE_CONFIRM_SECONDS)
        elif source == rules.NEXT_SECTOR:
            if self._carried_next is not None:
                named = rules.next_controller_named(new)
                if named is None:
                    return                      # still warming up: nothing named either way
                carried, self._carried_next = self._carried_next, None
                if named == carried:
                    return                      # the one announced before the reload
            self._send(rules.NEXT_CONTROLLER, rules.next_controller_message(old, new))
        elif source == rules.DESTINATION:
            if self._carried_destination is not None:
                board, carried_board = rules.atis_board(new), rules.atis_board(self._carried_destination)
                if board == carried_board:
                    # The same board again: its first letter is compared with the one before.
                    old, self._carried_destination = self._carried_destination, None
                elif board is not None and board[0] == carried_board[0]:
                    self._carried_destination = None    # a new destination: nothing to compare
                # Any other board (departure during warm-up) keeps the carried letter and is
                # judged on its own, against the state before it (R69).
            pilot = published.get(rules.PILOT_CONNECTED, (None, {}))[0]
            self._send(rules.ATIS_CHANGE, rules.atis_change_message(old, new, pilot == "on"))
        elif source == rules.DESCENT:
            if rules.descent_finished(new):
                self._descent_said = None       # flight over: the same trip tomorrow is a new alert
                return
            key = rules.descent_key(new)
            if key is None or rules.descent_already_said(key, self._descent_said):
                return
            # Marked said even with the switch off, as the other alerts are: turning it on
            # later does not bring back a countdown already past.
            self._descent_said = key
            self._send(rules.TOP_OF_DESCENT, rules.descent_message(new))

    @callback
    def _start_confirm(self, callsign: str, delay: float) -> None:
        # Starting again replaces a wait already running, as the automation did.
        if self._cancel_confirm is not None:
            self._cancel_confirm()
        self._confirm_for = (callsign, time.monotonic() + delay)
        self._cancel_confirm = async_call_later(self._hass, delay, self._confirm_controller_online)

    @callback
    def _confirm_controller_online(self, _now: Any = None) -> None:
        self._cancel_confirm = None
        self._confirm_for = None
        self._send(rules.CONTROLLER_ONLINE,
                   rules.controller_online_message(self._tracker.published.get(rules.COVERAGE)))

    @callback
    def _send(self, kind: str, message: Optional[Tuple[str, str]]) -> None:
        if message is not None and self.enabled.get(kind, True):
            self._queue(kind, message)

    @callback
    def _queue(self, kind: str, message: Tuple[str, ...], mode: Optional[str] = None) -> None:
        if self._stopped:
            return
        # A newer message replaces one of the same kind still waiting: after a stall only the
        # latest next-controller or ATIS change is worth saying.
        self._pending[kind] = (message, mode)
        if kind not in self._waiting:
            self._waiting.add(kind)
            self._spawn(self._deliver(kind), kind)

    async def _deliver(self, kind: str) -> None:
        turn = False
        try:
            async with self._lock:
                turn = True
                self._waiting.discard(kind)
                item = self._pending.pop(kind, None)
                if item is None or self._stopped:
                    return
                message, mode = item
                if mode is not None:            # the test button: its own mode, no switch
                    await self.async_announce(message[0], message[1], mode, *message[2:3])
                    return
                # Read again now that it is this alert's turn: the switch, the mode or the
                # flight may have changed while an earlier announcement played.
                if not self.enabled.get(kind, True):
                    return
                if not rules.still_due(kind, self._tracker.published):
                    if kind == rules.TOP_OF_DESCENT:
                        # Not due any more by the time its turn came (the estimate moved back to
                        # cruise): not said, so the next time it is due it is said (R78). The
                        # switch being off, above, still uses it up, as for the other alerts.
                        self._descent_said = None
                    return
                await self.async_announce(message[0], message[1], self.mode, *message[2:3])
        finally:
            if not turn:                        # cancelled while waiting
                self._waiting.discard(kind)

    # ---- sending -----------------------------------------------------------------------------

    def gate(self) -> Optional[Tuple[str, str]]:
        """(entity id, state) of the entity that holds speech, or None when none is set."""
        if not self.gate_entity:
            return None
        state = self._hass.states.get(self.gate_entity)
        return self.gate_entity, ("missing" if state is None else str(state.state))

    def problem_inputs(self) -> Mapping[str, Any]:
        """What core/problems.py needs from here."""
        self._clear_notice_error()
        errors = [e for e in (self.push_error, self.speech_error, self.notice_error) if e]
        # Every configured way of delivering has worked: only then is a failure carried from
        # before the start known to be over (pass 9, R43). With push only and speakers set,
        # speech is never tried, so a carried failure waits for the record's time limit.
        push_ok = self.push_ok or not self.notify_targets
        speech_ok = self.speech_ok or not (self.tts_entity and self.speaker_players)
        return {"gate": self.gate(), "delivery_error": "; ".join(errors) or None,
                "delivery_ok": push_ok and speech_ok and not errors}

    @property
    def speech_error(self) -> Optional[str]:
        return "; ".join(self.speech_errors.values())[:300] or None

    @callback
    def _clear_notice_error(self) -> None:
        """The speech-held notice is sent only while the hold entity is broken, so once it reads
        on or off again nothing would ever send another, and its failure would stay forever
        (pass 9, R44). The broken entity itself has its own repair."""
        gate = self.gate()
        if self.notice_error and not rules.mute_gate_broken(gate[1] if gate else None):
            self.notice_error = None

    async def async_test(self) -> None:
        """The test button: a push and speech whatever the alert mode is, so the whole path
        can be checked without a flight. The speaker switches and the hold entity still apply.
        Queued as a task of the entry like any alert: it waits its turn, at most one waits,
        and unloading or stopping cancels it. The press itself returns at once."""
        self._queue(TEST, ("VATSIM test alert", "This is a test of the VATSIM alerts."),
                    rules.MODE_PUSH_AND_SPEAKER)

    def _unusable(self, entity_id: str) -> Optional[str]:
        """Why a call to this entity would deliver nothing, or None. Home Assistant leaves an
        unavailable entity out of a service call and only logs a missing one, and the call
        then returns normally (helpers/service.py, line 743 in 2026.11.3), so it is caught here."""
        state = self._hass.states.get(entity_id)
        if state is None:
            return f"{entity_id} does not exist"
        if state.state == "unavailable":
            return f"{entity_id} is unavailable"
        return None

    async def async_announce(self, title: str, message: str, mode: str, spoken: Optional[str] = None) -> None:
        """Push message and speak spoken (message when there is no separate spoken text)."""
        speech = rules.speech_enabled(mode)
        players = [p for p in self.speaker_players if self.speakers.get(p, True)] if self.tts_entity else []
        gate = self.gate()
        gate_state = gate[1] if gate else None
        held = speech and bool(players) and rules.mute_gate_holds(gate_state)
        self._clear_notice_error()
        if rules.push_enabled(mode):
            note = f" (speakers held: {gate[0]} is {gate_state})" if held and gate else ""
            await self.async_push(title, message + note, tag=None, clears=True)
        if held and gate and rules.mute_gate_broken(gate_state):
            # A broken hold entity is not what the hold exists for. Say so where it will be seen;
            # the repair follows if it stays broken.
            error = await self._call("persistent_notification", "create", {
                "notification_id": SPEECH_HELD_NOTICE, "title": "VATSIM speech held",
                "message": f"{gate[0]} is {gate_state}, so VATSIM speech was skipped: {message}"})
            # This notice is the only word that speech was skipped, so its failure is a
            # delivery failure. Its own field: a notice that works again clears it, and only it.
            self.notice_error = f"speech-held notice: {error}"[:300] if error else None
        if not speech or not players:
            return
        for player in players:
            # Checked again before every speaker: a hold that starts part way stops the rest,
            # and the speakers not reached keep whatever they had (R48).
            now = self.gate()
            if rules.mute_gate_holds(now[1] if now else None):
                return
            error = self._unusable(self.tts_entity) or self._unusable(player)
            if error is None:
                error = await self._call("tts", "speak", {
                    "entity_id": self.tts_entity, "media_player_entity_id": player, "message": spoken or message})
            if error:
                self.speech_errors[player] = f"speech on {player}: {error}"[:300]
            else:
                self.speech_errors.pop(player, None)
        # Every speaker in use was reached. One switched off or removed since its failure is
        # not in use, so its failure is dropped, as a full run always did.
        for player in [p for p in self.speech_errors if p not in players]:
            del self.speech_errors[player]
        # A run that reached every speaker in use. Whether each worked is in speech_errors,
        # which problem_inputs also requires to be empty.
        self.speech_ok = True

    async def async_push(self, title: str, message: str, tag: Optional[str], clears: bool,
                         skip_sidebar: bool = False,
                         on_delivered: Optional[Callable[[], None]] = None) -> bool:
        """True when at least one target took the push. A legacy notify action that swallows its
        own error (mobile_app does, for a phone it cannot reach) still counts: Home Assistant
        gives no way to tell. on_delivered is called at the first target that takes it, before
        the rest are tried, so a cancellation part way does not lose that fact (pass 9, R42)."""
        failed: List[str] = []
        sent = 0
        skipped = False
        for target in self.notify_targets:
            if skip_sidebar and target == SIDEBAR_TARGET:
                skipped = True
                continue
            if target.startswith(SERVICE_TARGET_PREFIX):
                service = target[len(SERVICE_TARGET_PREFIX):]
                data: Dict[str, Any] = {"title": title, "message": message}
                # Notices with one tag replace each other. Only these two kinds of target are
                # known to take one; any other notify action gets the plain message.
                if tag and service == "persistent_notification":
                    data["data"] = {"notification_id": tag}
                elif tag and service.startswith("mobile_app_"):
                    data["data"] = {"tag": tag}
                error = await self._call("notify", service, data)
            elif target.startswith(ENTITY_TARGET_PREFIX):
                entity_id = target[len(ENTITY_TARGET_PREFIX):]
                error = self._unusable(entity_id)
                if error is None:
                    error = await self._call("notify", "send_message", {
                        "entity_id": entity_id, "title": title, "message": message})
            else:
                error = "not a notify action or entity"
            sent += 1
            if error:
                failed.append(f"push to {target.partition(':')[2] or target}: {error}")
            elif on_delivered is not None:
                on_delivered()
                on_delivered = None
        if failed:
            self.push_error = "; ".join(failed)[:300]
        elif sent and clears:
            self.push_error = None
        # Evidence for every push target only when every one was tried: a repair push skips the
        # sidebar, so it says nothing about a sidebar failure (pass 10, R47).
        if sent and not failed and not skipped:
            self.push_ok = True
        return sent > len(failed)

    @callback
    def problem_raised(self, key: str, pushed: Callable[[str], None]) -> None:
        """Called by the issue reporter when a repair is first raised. Sent whatever the alert
        mode is: switching alerts off must never hide a fault. The sidebar notice is skipped,
        because the repair is already on screen there. pushed(key) is called only once a
        target took it, so with pushes off, or a push that failed or was cancelled, the reporter
        does not record it as pushed and the next raise pushes it."""
        if not self.push_repairs:
            return
        self._spawn(self._push_repair(key, pushed), f"repair {key}")

    async def _push_repair(self, key: str, pushed: Callable[[str], None]) -> None:
        title = PUSH_TITLES.get(key, "VATSIM tracker problem")
        await self.async_push(title, "Open Settings > System > Repairs for what to check.",
                              tag=f"vatsim_{key}", clears=False, skip_sidebar=True,
                              on_delivered=partial(pushed, key))

    async def _call(self, domain: str, service: str, data: Dict[str, Any]) -> Optional[str]:
        """Make one service call. Returns the error text, or None when it worked."""
        try:
            async with asyncio.timeout(CALL_TIMEOUT_SECONDS):
                await self._hass.services.async_call(domain, service, data, blocking=True)
        except TimeoutError:
            _LOGGER.warning("VATSIM alert: %s.%s gave no answer in %s s", domain, service, CALL_TIMEOUT_SECONDS)
            return f"no answer within {CALL_TIMEOUT_SECONDS} s"
        except Exception as err:  # whatever the other integration raised
            _LOGGER.warning("VATSIM alert: %s.%s failed: %s", domain, service, err)
            return f"{type(err).__name__}: {err}"[:200]
        return None
