"""Review pass 11 (on 2.0.0b14, 4438df8) found nothing, and named three behaviours no test
covered. They pass on 4438df8; these tests keep them. Stand-ins as in test_alerts_with_stubs.py."""
import asyncio
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
from test_alerts_with_stubs import DEN, DESK, PHONE, WATCH, Base, const, rules  # noqa: E402

HOLD = "binary_sensor.example_hold"


class Gaps(Base):
    def ok(self):
        return self.alerts.problem_inputs()["delivery_ok"]

    async def test_a_sidebar_listed_after_the_other_targets_still_stops_a_repair_push_counting(self):
        self.alerts.speaker_players, self.alerts.speakers = [], {}
        self.alerts.notify_targets = [PHONE, WATCH, const.SIDEBAR_TARGET]
        recorded = []
        self.alerts.problem_raised("feed_stale", recorded.append)
        await asyncio.sleep(0.05)
        self.assertEqual(recorded, ["feed_stale"])
        self.assertFalse(self.alerts.push_ok)
        self.assertFalse(self.ok())

    async def test_an_engine_failure_on_every_speaker_is_cleared_only_where_speech_reached(self):
        self.alerts.notify_targets = []
        self.hass.states.set(HOLD, "off")
        self.hass.states.set("tts.example_engine", "unavailable")
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertEqual(set(self.alerts.speech_errors), {DESK, DEN})
        self.hass.states.set("tts.example_engine", "idle")
        original = self.hass.services.async_call

        async def call(domain, service, data=None, **kwargs):
            await original(domain, service, data, **kwargs)
            if (domain, service) == ("tts", "speak"):
                self.hass.states.set(HOLD, "on")              # the hold starts after the desk
        self.hass.services.async_call = call
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertEqual(set(self.alerts.speech_errors), {DEN})
        self.assertFalse(self.ok())

    async def test_an_error_past_the_text_cap_still_counts_after_the_first_clears(self):
        self.alerts.notify_targets = []
        self.hass.states.set(HOLD, "off")
        self.alerts.speech_errors = {DESK: "speech on desk: " + "a" * 290, DEN: "speech on den: " + "b" * 290}
        self.assertNotIn("b" * 50, self.alerts.speech_error)   # cut off in the shown text
        self.assertFalse(self.ok())
        self.hass.states.set(DEN, "unavailable")                # still failing
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertNotIn(DESK, self.alerts.speech_errors)
        self.assertIn(DEN, self.alerts.speech_error)
        self.assertFalse(self.ok())
