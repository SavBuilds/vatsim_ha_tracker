"""Review pass 12, R50: a reload repeated the flight alerts. Driven through a real unload and
setup with the real tracker underneath (the stand-ins of test_glue_with_stubs.py), not with a
tracker that already holds states, which is how the earlier test missed it. Fails on 39d743c."""
import asyncio
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ha_stubs  # noqa: E402
import scenario as a  # noqa: E402
from test_glue_with_stubs import DISPATCHER, _Hass, const, engine, integration, until  # noqa: E402


class Reload(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.tmp.name, ".storage"))
        self.hass = _Hass(asyncio.get_running_loop(), self.tmp.name)
        self._jitter, engine.POLL_JITTER_SECONDS = engine.POLL_JITTER_SECONDS, 0.0
        self._args = const.engine_args
        integration.engine_args = lambda data, options: {
            **self._args(data, options), "vatspy_boundaries_url": a.BOUNDARIES_URL,
            "vatspy_dat_url": a.DAT_URL, "poll_interval_seconds": 0.15}
        self.entry = ha_stubs.ConfigEntry("entry1", {"vatsim_cid": "1234567"}, {"metar_fallback": False})
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))

    async def asyncTearDown(self):
        await self.unload()
        engine.POLL_JITTER_SECONDS = self._jitter
        integration.engine_args = self._args
        self.tmp.cleanup()

    def announced(self, text):
        return [c for c in self.hass.services.calls
                if c[:2] == ("notify", "persistent_notification") and text in str((c[2] or {}).get("message", ""))]

    async def unload(self):
        """As Home Assistant does it: the integration's unload, then the entry's unload callbacks."""
        await integration.async_unload_entry(self.hass, self.entry)
        await self.entry.run_unload()
        DISPATCHER.targets.clear()

    async def reload(self):
        await self.unload()
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))

    async def test_a_reload_does_not_repeat_the_next_controller_or_restart_the_online_wait(self):
        self.assertTrue(await until(lambda: len(self.announced("Next likely controller: Bravo Center (ZZB_CTR).")) == 1))
        self.assertEqual(len(self.hass.later), 1)        # the controller-online wait, running
        await self.reload()
        tracker = self.entry.runtime_data
        self.assertTrue(await until(lambda: (tracker.published.get("sensor.vatsim_next_sector") or (None, {}))[1]
                                    .get("controller_callsign") == "ZZB_CTR"))
        await asyncio.sleep(1.0)                         # several polls on the new tracker
        self.assertEqual(len(self.announced("Next likely controller: Bravo Center (ZZB_CTR).")), 1)   # 39d743c: 2
        # The wait that was running carries on for the time it had left: not restarted at the
        # full 20 seconds (39d743c), and not dropped (a52b5c0, review pass 13, R61).
        self.assertEqual(len(self.hass.later), 1)
        self.assertLess(self.hass.later[0][0], 20)

    async def test_an_old_baseline_is_ignored_and_removal_forgets_it(self):  # guard
        alerts_mod = sys.modules["custom_components.vatsim_atc.alerts"]
        self.assertTrue(await until(lambda: len(self.announced("Next likely controller: Bravo Center (ZZB_CTR).")) == 1))
        await self.unload()
        stamp, previous, confirm, descent = self.hass.data[alerts_mod.BASELINES]["entry1"]
        self.hass.data[alerts_mod.BASELINES]["entry1"] = (
            stamp - alerts_mod.BASELINE_MAX_AGE_SECONDS - 1, previous, confirm, descent)
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
        # Too old to say what you heard: the next controller is announced again.
        self.assertTrue(await until(lambda: len(self.announced("Next likely controller: Bravo Center (ZZB_CTR).")) == 2))
        await self.unload()
        self.assertIn("entry1", self.hass.data[alerts_mod.BASELINES])
        await integration.async_remove_entry(self.hass, self.entry)
        self.assertNotIn("entry1", self.hass.data[alerts_mod.BASELINES])
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))   # for tearDown


if __name__ == "__main__":
    unittest.main()


from test_alerts_with_stubs import Base, alerts_mod, rules as alert_rules  # noqa: E402


class _Reloading(Base):
    """The same rules at the sender, quicker: a new sender made on a running Home Assistant with
    what the previous one acted on."""

    async def reloaded(self, coverage_cs="ZZA_CTR", next_cs="ZZB_CTR", destination=None, confirm=None):
        previous = {
            alert_rules.COVERAGE: ("on", {"controller_callsign": coverage_cs, "last_change_reason": "controller_changed"}),
            alert_rules.NEXT_SECTOR: ("differs", {"controller_callsign": next_cs}),
            alert_rules.DESTINATION: destination,
            alert_rules.PILOT_CONNECTED: ("on", {}),
        }
        self.alerts.stop()
        self.hass.later.clear()
        self.hass.data[alerts_mod.BASELINES] = {"entry1": (alerts_mod.time.monotonic(), previous, confirm)}
        self.tracker.published = {}
        self.alerts = alerts_mod.AlertManager(self.hass, self.entry, self.tracker)
        self.alerts.async_started(self.hass)

    def next_messages(self):
        return [c[2]["message"] for c in self.calls("notify") if c[1] == "mobile_app_example_phone"]


class CarriedBaseline(_Reloading):

    async def test_after_warming_up_a_different_next_controller_is_announced(self):
        await self.reloaded()
        self.publish(alert_rules.NEXT_SECTOR, "skipped_insufficient_history", controller_callsign=None)
        self.publish(alert_rules.NEXT_SECTOR, "differs", controller_callsign="ZZC_CTR")
        await asyncio.sleep(0.05)
        self.assertEqual(self.next_messages(), ["Heads up. Next likely controller: ZZC_CTR."])

    async def test_after_warming_up_the_same_next_controller_is_not_announced(self):
        await self.reloaded()
        self.publish(alert_rules.NEXT_SECTOR, "skipped_insufficient_history", controller_callsign=None)
        self.publish(alert_rules.NEXT_SECTOR, "differs", controller_callsign="ZZB_CTR")
        await asyncio.sleep(0.05)
        self.assertEqual(self.next_messages(), [])
        # Once something has been named again, the ordinary rule is back.
        self.publish(alert_rules.NEXT_SECTOR, "differs", controller_callsign="ZZC_CTR")
        await asyncio.sleep(0.05)
        self.assertEqual(self.next_messages(), ["Heads up. Next likely controller: ZZC_CTR."])

    async def test_a_different_covering_controller_after_a_reload_starts_the_wait(self):
        await self.reloaded()
        self.publish(alert_rules.COVERAGE, "off", controller_callsign=None, last_change_reason="initial_uncontrolled")
        self.assertEqual(self.hass.later, [])
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZD_CTR", last_change_reason="became_controlled")
        self.assertEqual(len(self.hass.later), 1)

    async def test_the_same_covering_controller_after_a_reload_starts_no_wait(self):
        await self.reloaded()
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZA_CTR", last_change_reason="became_controlled")
        self.assertEqual(self.hass.later, [])

    # Review pass 13. Each fails on a52b5c0.

    async def test_r62_a_real_gap_after_a_reload_then_the_same_controller_starts_the_wait(self):
        # The tracker publishes coverage only once boundaries are loaded and the state has
        # held (DebounceTracker), so its first "off" is real: the controller left.
        await self.reloaded()
        self.publish(alert_rules.COVERAGE, "off", controller_callsign=None, last_change_reason="initial_uncontrolled")
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZA_CTR", last_change_reason="became_controlled")
        self.assertEqual([d for d, _ in self.hass.later], [20])        # a52b5c0: none, ever

    async def test_r62_what_was_carried_does_not_outlive_the_warm_up(self):
        await self.reloaded()
        self.alerts._carry_until = 0.0                                  # the warm-up is over
        self.publish(alert_rules.NEXT_SECTOR, "skipped_insufficient_history", controller_callsign=None)
        self.publish(alert_rules.NEXT_SECTOR, "differs", controller_callsign="ZZB_CTR")
        await asyncio.sleep(0.05)
        self.assertEqual(self.next_messages(), ["Heads up. Next likely controller: ZZB_CTR."])   # a52b5c0: []

    async def test_r61_a_wait_running_at_the_reload_carries_on_for_the_time_it_had_left(self):
        await self.reloaded(confirm=("ZZA_CTR", alerts_mod.time.monotonic() + 12.0))
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZA_CTR", last_change_reason="became_controlled")
        self.assertEqual(len(self.hass.later), 1)                       # a52b5c0: dropped
        self.assertTrue(10.0 < self.hass.later[0][0] <= 12.0)
        self.hass.later.pop()[1](None)
        await asyncio.sleep(0.05)
        self.assertTrue(any("ZZA_CTR" in c[2]["message"] for c in self.calls("notify")
                            if c[1] == "mobile_app_example_phone"))

    async def test_r61_a_different_controller_after_the_reload_gets_the_full_wait(self):  # guard
        await self.reloaded(confirm=("ZZA_CTR", alerts_mod.time.monotonic() + 12.0))
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZD_CTR", last_change_reason="became_controlled")
        self.assertEqual([d for d, _ in self.hass.later], [20])

    async def test_r60_the_letter_before_the_reload_is_compared_with_the_first_one_after(self):
        shown = ("in_range", {"airport": "ZZDD", "atis_code": "A", "session": "connected"})
        await self.reloaded(destination=shown)
        self.publish(alert_rules.PILOT_CONNECTED, "on")
        self.publish(alert_rules.DESTINATION, "no_destination")         # warming up
        self.publish(alert_rules.DESTINATION, "in_range", airport="ZZDD", atis_code="B", session="connected")
        await asyncio.sleep(0.05)
        self.assertIn("ZZDD ATIS is now information Bravo.",            # a52b5c0: not announced
                      [c[2]["message"] for c in self.calls("notify") if c[1] == "mobile_app_example_phone"])

    async def test_r60_the_same_letter_after_a_reload_is_not_a_change(self):  # guard
        shown = ("in_range", {"airport": "ZZDD", "atis_code": "A", "session": "connected"})
        await self.reloaded(destination=shown)
        self.publish(alert_rules.PILOT_CONNECTED, "on")
        self.publish(alert_rules.DESTINATION, "in_range", airport="ZZDD", atis_code="A", session="connected")
        self.publish(alert_rules.DESTINATION, "in_range", airport="ZZDD", atis_code="A", session="connected")
        await asyncio.sleep(0.05)
        self.assertEqual([c for c in self.calls("notify") if "ATIS" in str(c[2])], [])


class PassFourteen(_Reloading):
    """Review pass 14 (2.0.0b18, 699202c). Each fails on 699202c unless marked as a guard."""

    def health(self, status):
        self.publish("sensor.vatsim_feed_health", "healthy", app_dep_status=status)

    async def reload_again(self):
        """A second reload: this sender stops, and a new one starts from what it handed on."""
        self.alerts.stop()
        self.hass.later.clear()
        self.tracker.published = {}
        self.alerts = alerts_mod.AlertManager(self.hass, self.entry, self.tracker)
        self.alerts.async_started(self.hass)

    def wait_delays(self):
        return [d for d, _ in self.hass.later]

    async def test_r66_coverage_without_approach_boundaries_does_not_use_up_the_carry(self):
        await self.reloaded(coverage_cs="ZZT_APP", confirm=("ZZT_APP", alerts_mod.time.monotonic() + 12.0))
        self.health("configured_but_empty")
        self.publish(alert_rules.COVERAGE, "off", controller_callsign=None, last_change_reason="initial_uncontrolled")
        self.assertEqual(self.hass.later, [])
        self.health("active")                           # the approach file loads
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZT_APP", last_change_reason="became_controlled")
        self.assertEqual(len(self.hass.later), 1)
        self.assertLess(self.wait_delays()[0], 13.0)    # 699202c: a fresh 20 s wait

    async def test_r66_nor_does_a_centre_seen_without_them(self):
        await self.reloaded(coverage_cs="ZZT_APP")
        self.health("configured_but_unloaded")
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZA_CTR", last_change_reason="became_controlled")
        self.assertEqual(self.hass.later, [])           # 699202c: ZZA_CTR "online"
        self.health("active")
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZT_APP", last_change_reason="controller_changed")
        self.assertEqual(self.hass.later, [])

    async def test_r66_with_approach_boundaries_in_use_a_gap_is_still_real(self):  # guard
        await self.reloaded(coverage_cs="ZZT_APP")
        self.health("active")
        self.publish(alert_rules.COVERAGE, "off", controller_callsign=None, last_change_reason="initial_uncontrolled")
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZT_APP", last_change_reason="became_controlled")
        self.assertEqual(self.wait_delays(), [20])

    async def test_r67_a_second_reload_keeps_a_wait_not_yet_resumed(self):
        await self.reloaded(confirm=("ZZA_CTR", alerts_mod.time.monotonic() + 12.0))
        await self.reload_again()                       # before coverage was published
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZA_CTR", last_change_reason="became_controlled")
        self.assertEqual(len(self.hass.later), 1)       # 699202c: none, the wait is lost
        self.assertLess(self.wait_delays()[0], 13.0)

    async def test_r67_a_second_reload_keeps_what_warm_up_hid(self):
        await self.reloaded()
        self.publish(alert_rules.NEXT_SECTOR, "skipped_insufficient_history", controller_callsign=None)
        self.publish(alert_rules.COVERAGE, "off", controller_callsign=None, last_change_reason="initial_uncontrolled")
        await self.reload_again()
        self.publish(alert_rules.NEXT_SECTOR, "differs", controller_callsign="ZZB_CTR")
        await asyncio.sleep(0.05)
        self.assertEqual(self.next_messages(), [])      # 699202c: announced again

    async def test_r67_a_second_reload_keeps_the_covering_controller_held_back(self):
        await self.reloaded()
        self.health("configured_but_empty")
        self.publish(alert_rules.COVERAGE, "off", controller_callsign=None, last_change_reason="initial_uncontrolled")
        await self.reload_again()
        self.health("active")
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZA_CTR", last_change_reason="became_controlled")
        self.assertEqual(self.hass.later, [])           # 699202c: "online" again

    async def test_r67_a_second_reload_keeps_the_destination_letter(self):
        await self.reloaded(destination=("in_range", {"airport": "ZZDD", "atis_code": "A", "session": "connected"}))
        self.publish(alert_rules.DESTINATION, "no_destination")
        await self.reload_again()
        self.publish(alert_rules.PILOT_CONNECTED, "on")
        self.publish(alert_rules.DESTINATION, "in_range", airport="ZZDD", atis_code="B", session="connected")
        await asyncio.sleep(0.05)
        self.assertIn("ZZDD ATIS is now information Bravo.",          # 699202c: not announced
                      [c[2]["message"] for c in self.calls("notify") if c[1] == "mobile_app_example_phone"])

    async def test_r68_a_carried_wait_is_not_resumed_with_the_alert_off(self):
        await self.reloaded(confirm=("ZZA_CTR", alerts_mod.time.monotonic() + 12.0))
        self.alerts.enabled[alert_rules.CONTROLLER_ONLINE] = False
        self.publish(alert_rules.COVERAGE, "on", controller_callsign="ZZA_CTR", last_change_reason="became_controlled")
        self.assertEqual(self.hass.later, [])           # 699202c: armed anyway

    async def test_r69_a_departure_board_in_warm_up_keeps_the_destination_letter(self):
        await self.reloaded(destination=("in_range", {"airport": "ZZDD", "atis_code": "A", "session": "connected"}))
        self.publish(alert_rules.PILOT_CONNECTED, "on")
        self.publish(alert_rules.DESTINATION, "departure", airport="ZZAA", atis_code="D", session="connected")
        self.publish(alert_rules.DESTINATION, "in_range", airport="ZZDD", atis_code="B", session="connected")
        await asyncio.sleep(0.05)
        self.assertIn("ZZDD ATIS is now information Bravo.",          # 699202c: not announced
                      [c[2]["message"] for c in self.calls("notify") if c[1] == "mobile_app_example_phone"])

    async def test_r69_a_new_destination_is_not_a_letter_change(self):  # guard
        await self.reloaded(destination=("in_range", {"airport": "ZZDD", "atis_code": "A", "session": "connected"}))
        self.publish(alert_rules.PILOT_CONNECTED, "on")
        self.publish(alert_rules.DESTINATION, "in_range", airport="ZZEE", atis_code="D", session="connected")
        self.publish(alert_rules.DESTINATION, "in_range", airport="ZZEE", atis_code="E", session="connected")
        await asyncio.sleep(0.05)
        self.assertEqual([c[2]["message"] for c in self.calls("notify")
                          if c[1] == "mobile_app_example_phone" and "ATIS" in c[2]["message"]],
                         ["ZZEE ATIS is now information Echo."])
