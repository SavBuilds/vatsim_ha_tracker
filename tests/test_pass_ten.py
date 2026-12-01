"""Review pass 10 (on 2.0.0b13, af17f78), fixed in 2.0.0b14. Each test fails on af17f78 unless
marked as a guard. Stand-ins as in test_alerts_with_stubs.py (see ha_stubs.py for what that does
and does not prove)."""
import asyncio
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import ha_stubs  # noqa: E402
from test_alerts_with_stubs import DEN, DESK, Base, rules  # noqa: E402

HOLD = "binary_sensor.example_hold"


class RepairPushEvidence(Base):
    """R47: a repair push skips the sidebar, so it proves nothing about the sidebar."""

    def ok(self):
        return self.alerts.problem_inputs()["delivery_ok"]

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.alerts.speaker_players, self.alerts.speakers = [], {}  # pushes only, as in the report

    async def test_a_repair_push_does_not_prove_a_skipped_sidebar(self):
        recorded = []
        self.alerts.problem_raised("feed_stale", recorded.append)
        await asyncio.sleep(0.05)
        self.assertEqual(recorded, ["feed_stale"])                  # the record still works
        self.assertFalse(self.ok())                                 # af17f78: True, sidebar failure released

    async def test_an_alert_pushed_to_every_target_proves_pushes(self):  # guard
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_ONLY)
        self.assertTrue(self.ok())

    async def test_without_a_sidebar_target_a_repair_push_proves_pushes(self):  # guard
        self.alerts.notify_targets = [t for t in self.alerts.notify_targets if not t.endswith("persistent_notification")]
        recorded = []
        self.alerts.problem_raised("feed_stale", recorded.append)
        await asyncio.sleep(0.05)
        self.assertTrue(self.ok())


class SpeakerEvidence(Base):
    """R48: a hold that stops the speaker loop part way proves nothing about the speakers it did
    not reach, and does not clear their failures."""

    def ok(self):
        return self.alerts.problem_inputs()["delivery_ok"]

    def hold_after(self, player):
        """Turn the hold on as soon as speech on this player is sent, as a call would."""
        original = self.hass.services.async_call

        async def call(domain, service, data=None, **kwargs):
            await original(domain, service, data, **kwargs)
            if (domain, service) == ("tts", "speak") and (data or {}).get("media_player_entity_id") == player:
                self.hass.states.set(HOLD, "on")
        self.hass.services.async_call = call

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.alerts.notify_targets = []                             # speech only, as in the report
        self.hass.states.set(HOLD, "off")

    async def test_a_hold_after_the_first_speaker_proves_nothing_about_the_second(self):
        self.hass.states.set(DEN, "unavailable")
        self.hold_after(DESK)
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertEqual([c[2]["media_player_entity_id"] for c in self.calls("tts")], [DESK])
        self.assertFalse(self.ok())                                 # af17f78: True

    async def test_the_second_speakers_failure_survives_a_run_the_hold_stopped(self):
        self.hass.states.set(DEN, "unavailable")
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertIn(DEN, self.alerts.speech_error)
        self.hold_after(DESK)
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertIn(DEN, self.alerts.speech_error or "")         # af17f78: cleared

    async def test_a_speaker_reached_in_a_stopped_run_updates_only_its_own_failure(self):
        self.hass.states.set(DESK, "unavailable")
        self.hass.states.set(DEN, "unavailable")
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.hass.states.set(DESK, "idle")                          # the desk recovers, the den does not
        self.hold_after(DESK)
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertNotIn(DESK, self.alerts.speech_error or "")
        self.assertIn(DEN, self.alerts.speech_error or "")         # af17f78: both cleared

    async def test_a_full_run_with_no_failure_clears_everything_and_proves_speech(self):  # guard
        self.hass.states.set(DEN, "unavailable")
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.hass.states.set(DEN, "idle")
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertIsNone(self.alerts.speech_error)
        self.assertTrue(self.ok())

    async def test_a_speaker_switched_off_since_its_failure_does_not_keep_it(self):  # guard
        self.hass.states.set(DEN, "unavailable")
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.alerts.speakers[DEN] = False
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertIsNone(self.alerts.speech_error)
        self.assertTrue(self.ok())

    async def test_a_hold_before_the_first_speaker_changes_nothing(self):  # guard
        self.hass.states.set(DEN, "unavailable")
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.hass.states.set(HOLD, "on")
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        self.assertIn(DEN, self.alerts.speech_error)
        self.assertFalse(self.ok())


class NoticeWithoutHoldEntity(Base):
    """Named by the review as untested: with no hold entity set, only the notice failure clears."""

    async def test_no_hold_entity_clears_only_the_notice_failure(self):  # guard
        self.hass.states.set(HOLD, "unavailable")
        self.hass.states.set(DEN, "unavailable")
        self.hass.services.failing[("persistent_notification", "create")] = RuntimeError("down")
        await self.alerts.async_announce("T", "M.", rules.MODE_PUSH_AND_SPEAKER)
        self.assertIn("down", self.alerts.notice_error)
        self.alerts.gate_entity = None
        await self.alerts.async_announce("T", "M.", rules.MODE_SPEAKER_ONLY)
        errors = self.alerts.problem_inputs()["delivery_error"]
        self.assertIsNone(self.alerts.notice_error)
        self.assertIn(DEN, errors)                                  # the speaker's failure stays


class EntityIdAnchor(unittest.TestCase):
    """R49: core.py VALID_ENTITY_ID (2026.11.3) ends in \\Z, so a trailing newline is refused."""

    def test_a_trailing_newline_is_refused_where_home_assistant_refuses_it(self):
        for value in ("notify.example_watch\n", ["notify.example_watch\n"]):
            with self.assertRaises(ha_stubs.ServiceDataInvalid, msg=repr(value)):
                (ha_stubs._entity_id if isinstance(value, str) else ha_stubs._entity_ids)(value)  # af17f78: taken

    def test_text_is_stripped_after_the_split_so_its_newline_goes(self):  # guard
        self.assertEqual(ha_stubs._entity_ids("notify.example_watch\n"), ["notify.example_watch"])
