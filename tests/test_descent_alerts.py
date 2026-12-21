"""The top of descent alert through the alert sender, its switch and the Alerts form, driven
through stand-ins (see ha_stubs.py for what that does and does not prove). Codes invented."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_alerts_with_stubs import Base, alerts_mod, const, flow_mod, rules  # noqa: E402

ARR = "ZZAA"


class DescentAlert(Base):
    options = {"notify_targets": [const.SIDEBAR_TARGET]}

    def descent(self, value, level=35000, arrival=ARR, **attrs):
        self.publish(rules.DESCENT, value, arrival=arrival, cruise_level_ft=level, **attrs)

    def messages(self):
        return [c[2]["message"] for c in self.calls("notify")]

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.publish(rules.PILOT_CONNECTED, "on")

    async def test_said_once_per_level_and_arrival(self):
        self.descent("cruise", minutes_to_tod=20, distance_to_tod_nm=150)
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        await self.hass.settle()
        self.assertEqual(self.messages(), [f"Top of descent for {ARR} in about 5 minutes, 38 nm."])
        self.descent("approaching", minutes_to_tod=4, distance_to_tod_nm=30)
        self.descent("descend_now")
        await self.hass.settle()
        self.assertEqual(len(self.messages()), 1)                          # same level: one alert
        self.descent("cruise", level=37000, minutes_to_tod=9, distance_to_tod_nm=70)
        self.descent("approaching", level=37000, minutes_to_tod=5, distance_to_tod_nm=38)
        await self.hass.settle()
        self.assertEqual(len(self.messages()), 2)                          # a step climb: a new one

    async def test_past_it_when_first_level_says_descend_now(self):
        self.descent("not_level")
        self.descent("descend_now")
        await self.hass.settle()
        self.assertEqual(self.messages(), [f"At top of descent for {ARR}. Request descent."])

    async def test_switched_off_when_due_is_not_said_later(self):
        self.alerts.enabled[rules.TOP_OF_DESCENT] = False
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        await self.hass.settle()
        self.alerts.enabled[rules.TOP_OF_DESCENT] = True
        self.descent("descend_now")
        await self.hass.settle()
        self.assertEqual(self.messages(), [])

    async def test_the_same_trip_after_landing_is_a_new_alert(self):
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        await self.hass.settle()
        self.publish(rules.DESCENT, "inactive", lead_minutes=5.0, flight_ended=True)
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        await self.hass.settle()
        self.assertEqual(len(self.messages()), 2)

    async def test_a_reload_does_not_say_it_again(self):
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        await self.hass.settle()
        self.alerts.stop()
        self.assertEqual(self.hass.data[alerts_mod.BASELINES]["entry1"][3], (ARR, 35000))
        # The new tracker starts from nothing and sees the same level again.
        self.tracker.published = {rules.PILOT_CONNECTED: ("on", {})}
        self.alerts = alerts_mod.AlertManager(self.hass, self.entry, self.tracker)
        self.alerts.start()
        self.descent("not_level")
        self.descent("approaching", minutes_to_tod=4, distance_to_tod_nm=30)
        await self.hass.settle()
        self.assertEqual(len(self.messages()), 1)

    async def test_a_reload_warm_up_does_not_forget_what_was_said(self):  # pass 16, R75
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        await self.hass.settle()
        self.alerts.stop()
        self.tracker.published = {rules.PILOT_CONNECTED: ("on", {})}
        self.alerts = alerts_mod.AlertManager(self.hass, self.entry, self.tracker)
        self.alerts.start()
        # The new engine's first polls, before it knows the aircraft is airborne.
        self.publish(rules.DESCENT, "inactive", arrival=ARR, flight_ended=False)
        self.descent("not_level")
        self.descent("descend_now")
        await self.hass.settle()
        self.assertEqual(len(self.messages()), 1)

    async def test_an_alert_that_lapsed_while_waiting_is_said_when_due_again(self):  # pass 16, R78
        await self.alerts._lock.acquire()                                  # an announcement is playing
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        self.descent("cruise", minutes_to_tod=6, distance_to_tod_nm=46)
        self.alerts._lock.release()
        await self.hass.settle()
        self.assertEqual(self.messages(), [])
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=37)
        self.descent("descend_now")
        await self.hass.settle()
        self.assertEqual(self.messages(), [f"Top of descent for {ARR} in about 5 minutes, 37 nm."])

    def reload(self):
        self.alerts.stop()
        self.tracker.published = {rules.PILOT_CONNECTED: ("on", {})}
        self.alerts = alerts_mod.AlertManager(self.hass, self.entry, self.tracker)
        self.alerts.start()

    async def test_a_reload_then_a_new_level_reading_is_not_a_new_alert(self):  # pass 17, R87
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        await self.hass.settle()
        self.reload()
        self.descent("approaching", level=35100, minutes_to_tod=4, distance_to_tod_nm=30)  # 60 ft up, rounded
        self.reload()
        self.descent("descend_now", level=18000)                          # a level-off in the descent
        await self.hass.settle()
        self.assertEqual(len(self.messages()), 1)
        self.descent("approaching", level=37000, minutes_to_tod=5, distance_to_tod_nm=38)  # a step climb
        await self.hass.settle()
        self.assertEqual(len(self.messages()), 2)

    async def test_a_reload_with_the_alert_still_waiting_does_not_use_it_up(self):  # pass 17, R88
        await self.alerts._lock.acquire()                                  # an announcement is playing
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        self.descent("cruise", minutes_to_tod=6, distance_to_tod_nm=46)
        self.alerts.stop()
        self.assertIsNone(self.hass.data[alerts_mod.BASELINES]["entry1"][3])
        self.tracker.published = {rules.PILOT_CONNECTED: ("on", {})}
        self.alerts = alerts_mod.AlertManager(self.hass, self.entry, self.tracker)
        self.alerts.start()
        self.descent("not_level")
        self.descent("descend_now")
        await self.hass.settle()
        self.assertEqual(self.messages(), [f"At top of descent for {ARR}. Request descent."])

    async def test_a_descent_begun_while_waiting_its_turn_is_not_said(self):
        self.descent("approaching", minutes_to_tod=5, distance_to_tod_nm=38)
        self.tracker.published = {**self.tracker.published, rules.DESCENT: ("descending", {"arrival": ARR})}
        await self.hass.settle()
        self.assertEqual(self.messages(), [])


class LeadTimeOption(Base):
    def flow(self):
        flow = flow_mod.VatsimAtcOptionsFlow()
        flow.hass, flow.config_entry = self.hass, self.entry
        return flow

    async def test_the_alerts_form_saves_it_and_the_sources_form_keeps_it(self):
        saved = (await self.flow().async_step_alerts({"notify_targets": [], "tod_lead_minutes": 8}))["data"]
        self.assertEqual(saved["tod_lead_minutes"], 8.0)
        self.entry.options = saved
        saved = (await self.flow().async_step_sources({"lookahead_minutes": 9.0, "metar_fallback": True}))["data"]
        self.assertEqual(saved["tod_lead_minutes"], 8.0)

    async def test_the_form_offers_one_to_fifteen_minutes(self):
        form = (await self.flow().async_step_alerts())["data_schema"]
        key = next(k for k in form if k == "tod_lead_minutes")
        self.assertEqual(key.default, 5.0)
        self.assertEqual((form[key]["selector"], form[key]["min"], form[key]["max"]), ("number", 1.0, 15.0))

    def test_it_reaches_the_engine(self):
        args = const.engine_args({"vatsim_cid": "1234567"}, {"tod_lead_minutes": 8.0, "notify_targets": []})
        self.assertEqual(args["tod_lead_minutes"], 8.0)
        self.assertNotIn("notify_targets", args)


if __name__ == "__main__":
    unittest.main()
