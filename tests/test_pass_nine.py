"""Review pass 9 (on 2.0.0b12, f8978d9), fixed in 2.0.0b13. One test or more per finding,
each failing on f8978d9 unless marked as a guard. Stand-ins as in test_alerts_with_stubs.py (see
ha_stubs.py for what that does and does not prove)."""
import asyncio
import importlib
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import ha_stubs  # noqa: E402
from test_alerts_with_stubs import Base, _Tracker, alerts_mod, rules  # noqa: E402
from test_glue_with_stubs import DISPATCHER  # noqa: E402

const = importlib.import_module("custom_components.vatsim_atc.const")


class _HoldOne:
    """Holds every call to one action until released, as a phone service that hangs would."""

    def __init__(self, hass, domain, service):
        self.started, self.release, self._original = asyncio.Event(), asyncio.Event(), hass.services.async_call
        self._target = (domain, service)
        hass.services.async_call = self._call

    async def _call(self, domain, service, data=None, **kwargs):
        if (domain, service) == self._target:
            self.started.set()
            await self.release.wait()
        await self._original(domain, service, data, **kwargs)


class RepairPushRecord(Base):
    """R42: a push one target took is recorded at once, not after the remaining targets."""

    async def test_a_cancellation_during_the_second_target_keeps_the_record_of_the_first(self):
        hold = _HoldOne(self.hass, "notify", "send_message")       # the watch, after the phone
        recorded = []
        self.alerts.problem_raised("feed_stale", recorded.append)
        await asyncio.wait_for(hold.started.wait(), 2)
        self.assertEqual([c[1] for c in self.calls("notify")], ["mobile_app_example_phone"])
        self.alerts.stop()                                          # a reload while the watch hangs
        await asyncio.sleep(0.05)
        self.assertEqual(recorded, ["feed_stale"])                  # f8978d9: [] and pushed again later

    async def test_two_targets_that_take_it_record_it_once(self):  # guard
        recorded = []
        self.alerts.problem_raised("feed_stale", recorded.append)
        await self.hass.settle()
        await asyncio.sleep(0.05)
        self.assertEqual(recorded, ["feed_stale"])

    async def test_the_second_target_is_recorded_when_the_first_failed(self):  # guard
        self.hass.services.failing[("notify", "mobile_app_example_phone")] = RuntimeError("down")
        recorded = []
        self.alerts.problem_raised("feed_stale", recorded.append)
        await asyncio.sleep(0.05)
        self.assertEqual(recorded, ["feed_stale"])


class DeliveryEvidence(Base):
    """R43: a carried delivery failure is released only when every configured way has worked."""

    def ok(self):
        return self.alerts.problem_inputs()["delivery_ok"]

    async def test_a_push_alone_does_not_count_while_speakers_are_set(self):
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_ONLY)
        self.assertFalse(self.ok())                                 # f8978d9: True, a speech failure released

    async def test_speech_alone_does_not_count_while_push_targets_are_set(self):
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertFalse(self.ok())                                 # f8978d9: True

    async def test_push_then_speech_counts(self):                  # guard
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_ONLY)
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertTrue(self.ok())

    async def test_with_no_speakers_set_a_push_is_enough(self):    # guard
        self.alerts.speaker_players, self.alerts.speakers = [], {}
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_ONLY)
        self.assertTrue(self.ok())

    async def test_with_no_push_targets_speech_is_enough(self):    # guard
        self.alerts.notify_targets = []
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertTrue(self.ok())

    async def test_a_repair_push_counts_for_pushes_only(self):
        recorded = []
        self.alerts.problem_raised("feed_stale", recorded.append)
        await asyncio.sleep(0.05)
        self.assertEqual(recorded, ["feed_stale"])
        self.assertFalse(self.ok())                                 # f8978d9: True


class NoticeRecovery(Base):
    """R44: the speech-held notice's failure ends when the hold entity reads on or off again."""

    async def broken_notice(self):
        self.hass.states.set("binary_sensor.example_hold", "unavailable")
        self.hass.services.failing[("persistent_notification", "create")] = RuntimeError("down")
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_AND_SPEAKER)
        self.assertIn("down", self.alerts.notice_error)

    async def test_the_hold_entity_back_on_clears_it(self):
        await self.broken_notice()
        self.hass.states.set("binary_sensor.example_hold", "on")
        self.assertIsNone(self.alerts.problem_inputs()["delivery_error"])   # f8978d9: stays for good
        self.assertIsNone(self.alerts.notice_error)

    async def test_the_hold_entity_back_off_clears_it_before_any_announcement(self):
        await self.broken_notice()
        self.hass.states.set("binary_sensor.example_hold", "off")
        self.assertIsNone(self.alerts.problem_inputs()["delivery_error"])   # f8978d9: stays

    async def test_an_announcement_held_by_a_working_entity_clears_it(self):
        await self.broken_notice()
        self.hass.states.set("binary_sensor.example_hold", "on")
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_AND_SPEAKER)
        self.assertIsNone(self.alerts.notice_error)                 # f8978d9: stays

    async def test_it_stays_while_the_entity_is_still_broken(self):  # guard
        await self.broken_notice()
        self.assertIn("down", self.alerts.problem_inputs()["delivery_error"])
        self.assertIn("down", self.alerts.notice_error)


class StartBaseline(Base):
    """R45: what is published between setup and Home Assistant's start is not lost, and a reload
    does not say again what was already said."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.alerts.stop()                                          # each test makes its own
        alerts_mod.forget_baseline(self.hass, "entry1")             # and none is carried over

    def make(self, running, tracker=None):
        tracker = tracker or self.tracker
        self.hass.started = running
        manager = alerts_mod.AlertManager(self.hass, self.entry, tracker)
        self.alerts = manager                                       # stopped by asyncTearDown
        return manager

    def speech_and_push(self):
        return [c[2]["message"] for c in self.calls("notify") if c[1] == "mobile_app_example_phone"]

    async def started(self, manager):
        self.hass.started = True
        manager.async_started(self.hass)
        await asyncio.sleep(0.05)

    async def test_a_publication_after_setup_but_before_start_is_announced_exactly_once(self):
        manager = self.make(running=False)
        self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign="ZZB_CTR")
        self.assertEqual(self.speech_and_push(), [])                # not listening yet
        await self.started(manager)
        self.assertEqual(self.speech_and_push(), ["Heads up. Next likely controller: ZZB_CTR."])  # f8978d9: []
        DISPATCHER.send(self.hass, const.signal_for("entry1", rules.NEXT_SECTOR))   # the same publication again
        self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign="ZZB_CTR")  # same content
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.speech_and_push()), 1)

    async def test_at_a_full_startup_what_the_tracker_published_before_setup_is_replayed(self):
        # Whether the tracker publishes before the sender exists must not matter (R45).
        self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign="ZZB_CTR")
        manager = self.make(running=False)
        await self.started(manager)
        self.assertEqual(self.speech_and_push(), ["Heads up. Next likely controller: ZZB_CTR."])  # f8978d9: []

    async def test_a_controller_online_before_start_keeps_its_wait(self):
        manager = self.make(running=False)
        self.publish(rules.COVERAGE, "on", controller_callsign="ZZA_CTR", last_change_reason="became_controlled")
        await self.started(manager)
        self.assertEqual(len(self.hass.later), 1)                   # f8978d9: no wait, never announced
        self.hass.later[0][1]()
        await asyncio.sleep(0.05)
        self.assertEqual(self.speech_and_push(), ["Attention. ATC is now online: ZZA_CTR."])

    async def test_a_position_restored_before_start_is_not_announced(self):  # guard
        manager = self.make(running=False)
        self.publish(rules.COVERAGE, "on", controller_callsign="ZZA_CTR", last_change_reason="restored")
        await self.started(manager)
        self.assertEqual(self.hass.later, [])

    async def test_the_first_atis_letter_before_start_is_not_a_change(self):  # guard
        manager = self.make(running=False)
        self.publish(rules.PILOT_CONNECTED, "on")
        self.publish(rules.DESTINATION, "atis", airport="ZZZZ", atis_code="A", session="connected")
        await self.started(manager)
        self.assertEqual(self.speech_and_push(), [])

    async def test_a_reload_does_not_repeat_what_was_published_before_it(self):  # guard
        tracker = _Tracker()
        tracker.published = {rules.NEXT_SECTOR: ("different_controller", {"controller_callsign": "ZZB_CTR"})}
        self.entry.runtime_data = tracker
        manager = self.make(running=True, tracker=tracker)
        manager.async_started(self.hass)
        await asyncio.sleep(0.05)
        self.assertEqual(self.speech_and_push(), [])

    async def test_a_change_while_home_assistant_is_still_starting_is_announced(self):
        tracker = _Tracker()
        tracker.published = {rules.NEXT_SECTOR: ("different_controller", {"controller_callsign": "ZZA_CTR"})}
        self.tracker = tracker
        self.hass.starting = True                                   # running, not yet started
        manager = self.make(running=False, tracker=tracker)         # snapshot: ZZA was handled before
        self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign="ZZB_CTR")
        await self.started(manager)
        self.assertEqual(self.speech_and_push(), ["Heads up. Next likely controller: ZZB_CTR."])  # f8978d9: []


class TargetSchemas(unittest.TestCase):
    """R46: the stand-in validators accept and refuse what Home Assistant 2026.11.3 does
    (config_validation.py lines 316, 347, 370 and 1337)."""

    def accepts(self, validator, value, expected):
        self.assertEqual(validator(value), expected, repr(value))

    def refuses(self, validator, value):
        with self.assertRaises(ha_stubs.ServiceDataInvalid, msg=repr(value)):
            validator(value)

    def test_entity_ids(self):
        ids = ha_stubs._entity_ids
        self.accepts(ids, [], [])                                   # f8978d9: refused
        self.accepts(ids, "none", "none")                           # f8978d9: refused
        self.accepts(ids, "ALL", "all")
        self.accepts(ids, " notify.example_watch , tts.example_engine",
                     ["notify.example_watch", "tts.example_engine"])
        self.accepts(ids, ["Notify.Example_Watch"], ["notify.example_watch"])
        self.accepts(ids, None, "none")                             # probatio's Lower (pass 10, R49)
        for value in (["all"], "all,notify.example_watch", [" notify.example_watch"], " none ", 5, [None]):
            self.refuses(ids, value)                                # f8978d9 took the first three

    def test_device_area_floor_and_label_ids(self):
        ids = ha_stubs._T["device_id"]
        for key in ("area_id", "floor_id", "label_id"):
            self.assertIs(ha_stubs._T[key], ids)
        self.accepts(ids, "none", "none")
        self.accepts(ids, None, [])
        self.accepts(ids, "abc", ["abc"])
        self.accepts(ids, [], [])
        for value in (5, [5], ["abc", 1.5], ["x", None]):
            self.refuses(ids, value)                                # f8978d9 turned numbers into text

    def test_a_call_with_an_empty_entity_list_is_taken(self):
        services = ha_stubs.Services()
        asyncio.run(services.async_call("notify", "send_message", {"entity_id": [], "message": "M"}))
        self.assertEqual(len(services.calls), 1)                    # f8978d9: refused


class StoreCopies(unittest.IsolatedAsyncioTestCase):
    """R46: loaded data is a copy, as storage.py (2026.11.3, line 424) makes it."""

    async def asyncSetUp(self):
        storage = importlib.import_module("homeassistant.helpers.storage")
        self.hass = type("H", (), {"storage": {}, "storage_broken": set(), "storage_delay_scale": 0.01})()
        self.store = storage.Store(self.hass, 1, "example.key")

    async def test_changing_loaded_data_changes_nothing_saved(self):
        await self.store.async_save({"keys": ["a"]})
        loaded = await self.store.async_load()
        loaded["keys"].append("b")
        self.assertEqual(await self.store.async_load(), {"keys": ["a"]})   # f8978d9: ["a", "b"]

    async def test_changing_loaded_pending_data_changes_nothing_written(self):
        data = {"keys": ["a"]}
        calls = []
        self.store.async_delay_save(lambda: calls.append(1) or data, 1)
        loaded = await self.store.async_load()
        loaded["keys"].append("b")
        await asyncio.sleep(0.05)
        self.assertEqual(self.hass.storage["example.key"], {"keys": ["a"]})
        self.assertEqual(len(calls), 1)                             # called once, kept for the write


if __name__ == "__main__":
    unittest.main()
