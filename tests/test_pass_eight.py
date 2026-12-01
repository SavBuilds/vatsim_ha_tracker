"""Review pass 8 (on 2.0.0b11, 240283e), fixed in 2.0.0b12. One test or more per finding,
each failing on 240283e. Stand-ins as in test_alerts_with_stubs.py (see ha_stubs.py for what that
does and does not prove)."""
import asyncio
import importlib
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import ha_stubs  # noqa: E402
from test_alerts_with_stubs import Base, NOT_RECORDED, _Gate, alerts_mod, issues_mod, problems, rules  # noqa: E402
from test_glue_with_stubs import DISPATCHER, _Hass  # noqa: E402

const = importlib.import_module("custom_components.vatsim_atc.const")
integration = importlib.import_module("custom_components.vatsim_atc")

EXPIRED = {"last_success_ts": 1.0, "geometry_status": "ready", "navdata_status": "expired",
           "navdata_days_expired": 30, "navdata_cycle": "2001", "navdata_valid_until": "2020-01-29"}
KEY = "vatsim_atc.entry1.pushed_repairs"


async def _press(alerts):
    button = importlib.import_module("custom_components.vatsim_atc.button")
    found = []
    await button.async_setup_entry(alerts._hass, alerts._entry, found.extend)
    # A press returns at once now; on 240283e it waited for the lock, so a held alert hung it.
    await asyncio.wait_for(found[0].async_press(), 1)


class TestButtonLifetime(Base):
    """V1 (R32): the test button ends with the entry like any alert."""

    async def test_a_test_queued_behind_a_held_alert_sends_nothing_after_stop(self):
        gate = _Gate(self.hass, "tts")
        self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign="ZZB_CTR")
        self.alerts.mode = rules.MODE_PUSH_AND_SPEAKER
        await asyncio.wait_for(gate.started.wait(), 2)
        before = len(self.calls())
        await _press(self.alerts)                       # waits for the lock
        self.alerts.stop()
        gate.release.set()
        await self.hass.settle()
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.calls()), before)     # neither the held alert nor the test went on

    async def test_a_test_waiting_when_the_entry_unloads_is_cancelled(self):
        gate = _Gate(self.hass, "notify")
        self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign="ZZB_CTR")
        await asyncio.wait_for(gate.started.wait(), 2)
        await _press(self.alerts)
        await self.entry.run_unload()
        gate.release.set()
        await self.hass.settle()
        await asyncio.sleep(0.05)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.entry.background_tasks, set())

    async def test_a_press_after_stop_sends_nothing(self):
        self.alerts.stop()
        await _press(self.alerts)
        await self.hass.settle()
        self.assertEqual(self.calls(), [])


class Queue(Base):
    """V3 (R34/R35): one waiting per kind, the newest wins, and a call that never answers is given up."""

    async def test_twelve_changes_behind_a_stuck_call_leave_two_tasks_and_say_only_the_latest(self):
        self.alerts.mode = rules.MODE_PUSH_AND_SPEAKER
        gate = _Gate(self.hass, "tts")
        self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign="ZZA_CTR")
        await asyncio.wait_for(gate.started.wait(), 2)
        for n in range(12):
            self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign=f"ZZ{n:02d}_CTR")
        await asyncio.sleep(0)
        self.assertLessEqual(len(self.alerts._tasks), 2)                # the one held and one waiting
        gate.release.set()
        await self.hass.settle()
        await asyncio.sleep(0.05)
        texts = [c[2]["message"] for c in self.calls("notify") if c[1] == "mobile_app_example_phone"]
        self.assertEqual(len(texts), 2)                                 # the first, then only the newest
        self.assertIn("ZZ11", texts[1])

    async def test_a_call_that_never_answers_is_given_up_reported_and_frees_the_queue(self):
        self.alerts.mode = rules.MODE_PUSH_AND_SPEAKER
        saved = alerts_mod.CALL_TIMEOUT_SECONDS
        alerts_mod.CALL_TIMEOUT_SECONDS = 0.05
        try:
            gate = _Gate(self.hass, "tts")                              # never released
            self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign="ZZA_CTR")
            await asyncio.wait_for(gate.started.wait(), 2)
            await asyncio.sleep(0.2)
            self.assertIn("no answer within", self.alerts.speech_error or "")
            gate.started.clear()
            self.publish(rules.COVERAGE, "off")                         # unrelated change: nothing
            self.publish(rules.NEXT_SECTOR, "different_controller", controller_callsign="ZZB_CTR")
            await asyncio.sleep(0.2)
            texts = [c[2]["message"] for c in self.calls("notify") if c[1] == "mobile_app_example_phone"]
            self.assertTrue(any("ZZB" in t for t in texts))             # the next alert was not held up
        finally:
            alerts_mod.CALL_TIMEOUT_SECONDS = saved


class SpeechHeldNotice(Base):
    """V5 (R36): a notice that works again clears its failure, and only its own."""

    async def test_the_notice_failure_clears_when_the_notice_works_and_leaves_speech_alone(self):
        self.hass.states.set("binary_sensor.example_hold", "unavailable")
        self.alerts.speech_errors["media_player.example_desk"] = "speech on media_player.example_desk: earlier"
        self.hass.services.failing[("persistent_notification", "create")] = RuntimeError("down")
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_AND_SPEAKER)
        self.assertIn("down", self.alerts.notice_error)
        del self.hass.services.failing[("persistent_notification", "create")]
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_AND_SPEAKER)
        self.assertIsNone(self.alerts.notice_error)
        self.assertEqual(self.alerts.speech_error, "speech on media_player.example_desk: earlier")
        self.assertIn("earlier", self.alerts.problem_inputs()["delivery_error"])


class Reporting(Base):
    """V6 (R37/R39) and V7 (R38): what is recorded as pushed, and when a record is let go."""

    async def reporter(self):
        reporter = issues_mod.IssueReporter(self.hass, self.entry, self.tracker, self.alerts.problem_inputs,
                                            self.alerts.problem_raised)
        await reporter.async_load()
        return reporter

    def health(self, **attrs):
        self.tracker.last_health_check = issues_mod.time.monotonic()
        self.tracker.published = {"sensor.vatsim_feed_health": ("healthy", attrs)}

    async def check(self, reporter):
        reporter.check()
        await self.hass.settle()
        await asyncio.sleep(0.05)                       # the delayed save

    async def test_with_pushes_off_nothing_is_recorded_and_turning_them_on_pushes(self):
        self.alerts.push_repairs = False
        self.health(**EXPIRED)
        first = await self.reporter()
        await self.check(first)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.hass.storage.get(KEY, {"keys": []})["keys"], [])
        first.stop()
        self.alerts.push_repairs = True                 # the options change reloads the entry
        second = await self.reporter()
        await self.check(second)
        self.assertEqual(len(self.calls()), 2)          # phone and watch
        second.stop()

    async def test_a_push_no_target_took_is_not_recorded(self):
        self.health(**EXPIRED)
        for service in ("mobile_app_example_phone", "send_message"):
            self.hass.services.failing[("notify", service)] = RuntimeError("down")
        first = await self.reporter()
        await self.check(first)
        self.assertNotIn("navdata_expired", self.hass.storage.get(KEY, {"keys": []})["keys"])
        first.stop()
        self.hass.services.failing.clear()
        navdata = lambda: [c for c in self.calls("notify") if c[2].get("title") == "VATSIM navigation data has expired"]  # noqa: E731
        before = len(navdata())
        second = await self.reporter()
        await self.check(second)
        self.assertEqual(len(navdata()) - before, 2)    # pushed now that it can be (phone and watch)
        second.stop()

    async def test_a_new_fault_after_a_recovery_seen_before_it_was_raised_is_pushed(self):
        self.health(**EXPIRED)
        first = await self.reporter()
        await self.check(first)
        self.assertEqual(len(self.calls()), 2)
        first.stop()                                    # restart; the record carries navdata_expired
        second = await self.reporter()
        self.health(**dict(EXPIRED, navdata_status="active", navdata_days_expired=0))
        await self.check(second)                        # seen fixed before this run raised it
        self.health(**EXPIRED)
        await self.check(second)                        # expired again: a new fault
        self.assertEqual(len(self.calls()), 4)
        second.stop()

    async def test_the_same_fault_after_a_restart_is_still_not_pushed_again(self):
        self.health(**EXPIRED)
        first = await self.reporter()
        await self.check(first)
        first.stop()
        second = await self.reporter()
        await self.check(second)
        self.assertEqual(len(self.calls()), 2)
        second.stop()

    async def test_a_delivery_that_worked_is_the_evidence_for_a_delivery_failure(self):
        self.assertFalse(self.alerts.problem_inputs()["delivery_ok"])  # nothing sent: proves nothing
        # Push and speech: with speakers set, a push alone is not enough (pass 9, R43).
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_AND_SPEAKER)
        self.assertTrue(self.alerts.problem_inputs()["delivery_ok"])


class CarryUnit(unittest.TestCase):
    """V7 (R38): rule level, on explicit monotonic times."""

    T0 = 1000.0
    BASE = {"last_success_ts": 1.0, "timestamp_status": "ok", "navdata_status": "active", "metar_status": "ok"}

    def run_watch(self, record, watch, now, **attrs):
        """What IssueReporter.check() does with the record, minus Home Assistant."""
        active = watch.evaluate(now, ("healthy", dict(self.BASE, **attrs)), True, now, {})
        record.expire(now)
        for key in watch.healthy:
            if key not in active:
                record.seen_fixed(key)
        return active

    def test_a_hold_that_starts_late_cannot_outlast_the_record_of_a_continuing_fault(self):
        record = problems.PushRecord([problems.BOUNDARIES_NOT_LOADED], self.T0)
        watch = problems.ProblemWatch(self.T0)
        self.run_watch(record, watch, self.T0 + 30, geometry_status="ready_soon")   # unknown status: proves nothing
        for t in range(600, 2401, 30):                  # loading from 600 s; the 1800 s hold ends at 2400 s
            active = self.run_watch(record, watch, self.T0 + t, geometry_status="loading")
        self.assertIn(problems.BOUNDARIES_NOT_LOADED, active)
        self.assertFalse(record.should_push(problems.BOUNDARIES_NOT_LOADED))     # the same fault: no second push

    def test_seen_ready_lets_the_record_go(self):
        record = problems.PushRecord([problems.BOUNDARIES_NOT_LOADED], self.T0)
        watch = problems.ProblemWatch(self.T0)
        self.run_watch(record, watch, self.T0 + 30, geometry_status="ready")
        self.assertTrue(record.should_push(problems.BOUNDARIES_NOT_LOADED))

    def test_idle_or_pending_metar_proves_nothing_and_ok_does(self):
        for status, freed in (("idle", False), ("pending", False), ("ok", True), ("not_found", True)):
            record = problems.PushRecord([problems.METAR_FAILING], self.T0)
            watch = problems.ProblemWatch(self.T0)
            self.run_watch(record, watch, self.T0 + 30, metar_status=status)
            self.assertEqual(record.should_push(problems.METAR_FAILING), freed, status)

    def test_a_record_never_seen_either_way_lasts_hours_not_minutes(self):
        record = problems.PushRecord([problems.ALERT_DELIVERY_FAILED], self.T0)
        self.assertFalse(record.expire(self.T0 + 3600))
        self.assertTrue(record.expire(self.T0 + problems.PUSH_RECORD_CARRY_SECONDS))


class Lifecycle(unittest.IsolatedAsyncioTestCase):
    """V8 (R37/R39 Store) and V10 (R41 startup), through the integration's own setup."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.tmp.name, ".storage"))
        self.hass = _Hass(asyncio.get_running_loop(), self.tmp.name)
        self.hass.storage_delay_scale = 0.05            # a 1 s delayed save takes 50 ms here
        self.entry = ha_stubs.ConfigEntry("entry1", {"vatsim_cid": "1234567"}, {"metar_fallback": False})

    async def asyncTearDown(self):
        DISPATCHER.targets.clear()
        self.tmp.cleanup()

    def store(self):
        return issues_mod.push_record_store(self.hass, "entry1")

    async def test_removal_cancels_the_reporters_pending_write(self):
        store = self.store()
        store.async_delay_save(lambda: {"keys": ["feed_stale"]}, 1)    # what a reporter's check leaves pending
        await issues_mod.async_remove_push_record(self.hass, "entry1")
        await asyncio.sleep(0.15)
        self.assertNotIn(KEY, self.hass.storage)                        # 240283e: the old write brings it back
        self.assertIsNot(self.store(), store)                           # a later entry starts afresh

    async def test_one_store_per_entry(self):
        self.assertIs(self.store(), self.store())
        self.assertIsNot(self.store(), issues_mod.push_record_store(self.hass, "entry2"))

    async def test_a_reload_reads_what_the_unloaded_run_knew(self):
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
        reporter = self.hass.data["vatsim_atc"]["entry1"]
        reporter._record.raised("navdata_expired")
        reporter._save_record()                                         # pending, not written yet
        await integration.async_unload_entry(self.hass, self.entry)
        self.assertEqual(self.hass.storage.get(KEY), {"keys": ["navdata_expired"]})   # written at unload

    async def test_alerts_do_not_listen_before_home_assistant_has_started(self):
        self.hass.started = False
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
        signal = const.signal_for("entry1", "sensor.vatsim_next_sector")
        self.assertEqual(len(DISPATCHER.targets.get(signal, [])), 1)    # the sensor only
        imports = len(self.hass.at_started)
        self.assertGreater(imports, 1)                                  # the select and switches first, then alerts
        for action in list(self.hass.at_started):
            action(self.hass)
        self.assertEqual(len(DISPATCHER.targets.get(signal, [])), 2)    # now the alerts too
        await integration.async_unload_entry(self.hass, self.entry)
        await self.entry.run_unload()


if __name__ == "__main__":
    unittest.main()
