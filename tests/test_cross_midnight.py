"""Tests for cross-midnight event handling across tool_handlers and planner_generator.

These tests verify the three bug fixes:
- Bug 2: Cross-midnight validation in handle_commit_calendar_events
- Bug 3: Routine shifting in _place_routines when calendar events conflict
"""

import json
from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Bug 2: Cross-midnight validation in tool_handlers
# ---------------------------------------------------------------------------


class TestCrossMidnightValidation:
    """Test that handle_commit_calendar_events clamps cross-midnight events."""

    def test_parse_iso_basic(self):
        from app.gemini.tool_handlers import _parse_iso

        dt = _parse_iso("2026-02-27T23:30:00+00:00")
        assert dt.hour == 23
        assert dt.minute == 30

    def test_parse_iso_with_z(self):
        from app.gemini.tool_handlers import _parse_iso

        dt = _parse_iso("2026-02-27T23:30:00Z")
        assert dt.hour == 23
        assert dt.minute == 30

    @patch("app.gemini.tool_handlers.CalendarService")
    @patch("app.gemini.tool_handlers.generate_plan_for_date")
    def test_create_clamps_cross_midnight_end_time(self, mock_gen_plan, mock_cal_cls):
        """When end_time is on the next day, it should be clamped to 23:59 same day."""
        from app.gemini.tool_handlers import handle_commit_calendar_events

        mock_db = MagicMock()
        mock_cal = MagicMock()
        mock_cal_cls.return_value = mock_cal

        mock_event = MagicMock()
        mock_event.google_event_id = "g123"
        mock_event.title = "Pool Night"
        mock_event.start_time = datetime(2026, 2, 27, 22, 0, tzinfo=timezone.utc)
        mock_event.end_time = datetime(2026, 2, 27, 23, 59, tzinfo=timezone.utc)
        mock_event.id = "db-id-1"
        mock_cal.create_event.return_value = mock_event

        args = {
            "action": "create",
            "title": "Pool Night",
            "start_time": "2026-02-27T22:00:00+00:00",
            "end_time": "2026-02-28T01:00:00+00:00",  # Cross-midnight!
        }

        result = handle_commit_calendar_events(mock_db, "user1", args)

        assert result["action"] == "created"
        # Verify CalendarEventCreate was called with clamped end_time
        create_call = mock_cal.create_event.call_args
        event_data = create_call[0][0]
        assert event_data.end_time.day == 27  # Same day as start
        assert event_data.end_time.hour == 23
        assert event_data.end_time.minute == 59

    @patch("app.gemini.tool_handlers.CalendarService")
    def test_create_rejects_end_before_start(self, mock_cal_cls):
        """When end_time <= start_time after clamping, return an error."""
        from app.gemini.tool_handlers import handle_commit_calendar_events

        mock_db = MagicMock()
        mock_cal_cls.return_value = MagicMock()

        args = {
            "action": "create",
            "title": "Bad Event",
            "start_time": "2026-02-27T23:59:00+00:00",
            "end_time": "2026-02-28T00:00:00+00:00",  # Clamps to 23:59, equals start
        }

        result = handle_commit_calendar_events(mock_db, "user1", args)
        assert "error" in result

    @patch("app.gemini.tool_handlers.CalendarService")
    @patch("app.gemini.tool_handlers.generate_plan_for_date")
    def test_create_normal_event_not_clamped(self, mock_gen_plan, mock_cal_cls):
        """Same-day events should not be altered."""
        from app.gemini.tool_handlers import handle_commit_calendar_events

        mock_db = MagicMock()
        mock_cal = MagicMock()
        mock_cal_cls.return_value = mock_cal

        mock_event = MagicMock()
        mock_event.google_event_id = "g456"
        mock_event.title = "Meeting"
        mock_event.start_time = datetime(2026, 2, 27, 14, 0, tzinfo=timezone.utc)
        mock_event.end_time = datetime(2026, 2, 27, 15, 0, tzinfo=timezone.utc)
        mock_event.id = "db-id-2"
        mock_cal.create_event.return_value = mock_event

        args = {
            "action": "create",
            "title": "Meeting",
            "start_time": "2026-02-27T14:00:00+00:00",
            "end_time": "2026-02-27T15:00:00+00:00",
        }

        result = handle_commit_calendar_events(mock_db, "user1", args)
        assert result["action"] == "created"

        # Verify end_time was NOT modified
        create_call = mock_cal.create_event.call_args
        event_data = create_call[0][0]
        assert event_data.end_time.hour == 15
        assert event_data.end_time.minute == 0

    @patch("app.gemini.tool_handlers.CalendarService")
    @patch("app.gemini.tool_handlers.generate_plan_for_date")
    def test_create_triggers_plan_regeneration(self, mock_gen_plan, mock_cal_cls):
        """After creating an event, generate_plan_for_date should be called."""
        from app.gemini.tool_handlers import handle_commit_calendar_events

        mock_db = MagicMock()
        mock_cal = MagicMock()
        mock_cal_cls.return_value = mock_cal

        mock_event = MagicMock()
        mock_event.google_event_id = "g789"
        mock_event.title = "Dinner"
        mock_event.start_time = datetime(2026, 2, 27, 19, 0, tzinfo=timezone.utc)
        mock_event.end_time = datetime(2026, 2, 27, 20, 0, tzinfo=timezone.utc)
        mock_event.id = "db-id-3"
        mock_cal.create_event.return_value = mock_event

        args = {
            "action": "create",
            "title": "Dinner",
            "start_time": "2026-02-27T19:00:00+00:00",
            "end_time": "2026-02-27T20:00:00+00:00",
        }

        handle_commit_calendar_events(mock_db, "user1", args)

        mock_gen_plan.assert_called_once_with(
            mock_db, "user1", date(2026, 2, 27), force=True
        )

    @patch("app.gemini.tool_handlers.CalendarService")
    @patch("app.gemini.tool_handlers.generate_plan_for_date")
    def test_update_clamps_cross_midnight(self, mock_gen_plan, mock_cal_cls):
        """Update action should also clamp cross-midnight end_time."""
        from app.gemini.tool_handlers import handle_commit_calendar_events

        mock_db = MagicMock()
        mock_cal = MagicMock()
        mock_cal_cls.return_value = mock_cal

        mock_event = MagicMock()
        mock_event.google_event_id = "g111"
        mock_event.title = "Late Event"
        mock_event.start_time = datetime(2026, 2, 27, 22, 0, tzinfo=timezone.utc)
        mock_event.id = "db-id-4"
        mock_cal.update_event.return_value = mock_event

        args = {
            "action": "update",
            "event_id": "g111",
            "title": "Late Event",
            "start_time": "2026-02-27T22:00:00+00:00",
            "end_time": "2026-02-28T02:00:00+00:00",  # Cross-midnight
        }

        result = handle_commit_calendar_events(mock_db, "user1", args)
        assert result["action"] == "updated"

        update_call = mock_cal.update_event.call_args
        event_data = update_call[0][1]
        assert event_data.end_time.day == 27
        assert event_data.end_time.hour == 23
        assert event_data.end_time.minute == 59


# ---------------------------------------------------------------------------
# Bug 3: Routine shifting in planner_generator
# ---------------------------------------------------------------------------


def _make_mock_profile(
    wake_time="07:00",
    sleep_time="23:00",
    work_start="09:00",
    work_end="18:00",
    routines=None,
):
    """Create a mock UserProfile for testing."""
    profile = MagicMock()
    profile.wake_time = wake_time
    profile.sleep_time = sleep_time
    profile.work_start_time = work_start
    profile.work_end_time = work_end
    profile.work_days = "0,1,2,3,4"
    profile.routines = routines
    return profile


class TestPlaceRoutinesShifting:
    """Test that _place_routines shifts evening routine + sleep when calendar events conflict."""

    def test_no_calendar_blocks_no_shift(self):
        """Without calendar blocks, routines should be at default positions."""
        from app.services.planner_generator import _place_routines

        profile = _make_mock_profile(
            routines={"evening": "Wind down, read", "morning": "Exercise"}
        )
        blocks = _place_routines(profile, date(2026, 2, 27))

        evening = next(b for b in blocks if b.get("routine_key") == "evening_routine")
        sleep_block = next(b for b in blocks if b.get("routine_key") == "sleep")

        # Default: evening routine at sleep_time - 45 to sleep_time - 15
        # With sleep_time=23:00: 22:15 to 22:45
        assert evening["start_time"] == "22:15"
        assert evening["end_time"] == "22:45"
        assert sleep_block["start_time"] == "23:00"

    def test_evening_routine_shifted_by_late_event(self):
        """A calendar event overlapping evening routine should shift it later."""
        from app.services.planner_generator import _place_routines

        profile = _make_mock_profile(
            routines={"evening": "Wind down, read"}
        )

        # Calendar event from 21:00 to 23:00, overlapping evening routine (22:15-22:45)
        calendar_blocks = [{
            "block_type": "calendar",
            "title": "Pool Night",
            "start_time": "21:00",
            "end_time": "23:00",
            "is_locked": True,
        }]

        blocks = _place_routines(profile, date(2026, 2, 27), calendar_blocks=calendar_blocks)

        evening = next(b for b in blocks if b.get("routine_key") == "evening_routine")
        # Should be shifted to start at 23:00 (after calendar event ends)
        assert evening["start_time"] == "23:00"
        assert evening["end_time"] == "23:30"

    def test_sleep_shifted_after_evening_routine(self):
        """Sleep marker should follow the shifted evening routine."""
        from app.services.planner_generator import _place_routines

        profile = _make_mock_profile(
            routines={"evening": "Wind down, read"}
        )

        calendar_blocks = [{
            "block_type": "calendar",
            "title": "Late Dinner",
            "start_time": "22:00",
            "end_time": "23:30",
            "is_locked": True,
        }]

        blocks = _place_routines(profile, date(2026, 2, 27), calendar_blocks=calendar_blocks)

        evening = next(b for b in blocks if b.get("routine_key") == "evening_routine")
        sleep_block = next(b for b in blocks if b.get("routine_key") == "sleep")

        # Evening should be after 23:30, sleep after that
        assert evening["start_time"] == "23:30"
        assert evening["end_time"] == "00:00"
        assert sleep_block["start_time"] == "00:00"

    def test_no_shift_when_no_overlap(self):
        """Calendar events that don't overlap evening routine should leave it unchanged."""
        from app.services.planner_generator import _place_routines

        profile = _make_mock_profile(
            routines={"evening": "Wind down, read"}
        )

        calendar_blocks = [{
            "block_type": "calendar",
            "title": "Afternoon Meeting",
            "start_time": "14:00",
            "end_time": "15:00",
            "is_locked": True,
        }]

        blocks = _place_routines(profile, date(2026, 2, 27), calendar_blocks=calendar_blocks)

        evening = next(b for b in blocks if b.get("routine_key") == "evening_routine")
        assert evening["start_time"] == "22:15"
        assert evening["end_time"] == "22:45"

    def test_morning_routine_not_shifted(self):
        """Morning routine should never be shifted by late-night events."""
        from app.services.planner_generator import _place_routines

        profile = _make_mock_profile(
            routines={"morning": "Exercise", "evening": "Read"}
        )

        calendar_blocks = [{
            "block_type": "calendar",
            "title": "Late Event",
            "start_time": "22:00",
            "end_time": "23:30",
            "is_locked": True,
        }]

        blocks = _place_routines(profile, date(2026, 2, 27), calendar_blocks=calendar_blocks)

        morning = next(b for b in blocks if b.get("routine_key") == "morning_routine")
        # Morning should stay at wake_time + 15 to wake_time + 45
        # wake_time=07:00: 07:15 to 07:45
        assert morning["start_time"] == "07:15"
        assert morning["end_time"] == "07:45"

    def test_cross_midnight_calendar_block_removes_routine(self):
        """A cross-midnight event that leaves no room should remove the evening routine."""
        from app.services.planner_generator import _place_routines

        profile = _make_mock_profile(
            routines={"evening": "Wind down"}
        )

        # Cross-midnight event: 22:00 to 01:00 (end < start in minutes)
        calendar_blocks = [{
            "block_type": "calendar",
            "title": "Party",
            "start_time": "22:00",
            "end_time": "01:00",  # Cross-midnight
            "is_locked": True,
        }]

        blocks = _place_routines(profile, date(2026, 2, 27), calendar_blocks=calendar_blocks)

        evening = next(
            (b for b in blocks if b.get("routine_key") == "evening_routine"), None
        )
        # Event goes to midnight (1440 min). 1440 + 30 = 1470 > 1440 — doesn't fit.
        # Evening routine should be REMOVED, not left overlapping.
        assert evening is None

    def test_event_until_2359_removes_routine_shifts_sleep(self):
        """Event until 23:59 should remove evening routine and shift sleep to 23:59."""
        from app.services.planner_generator import _place_routines

        profile = _make_mock_profile(
            routines={"evening": "Wind down, read"}
        )

        calendar_blocks = [{
            "block_type": "calendar",
            "title": "Going out with friends",
            "start_time": "21:30",
            "end_time": "23:59",
            "is_locked": True,
        }]

        blocks = _place_routines(profile, date(2026, 2, 27), calendar_blocks=calendar_blocks)

        evening = next(
            (b for b in blocks if b.get("routine_key") == "evening_routine"), None
        )
        sleep_block = next(b for b in blocks if b.get("routine_key") == "sleep")

        # 23:59 + 30 min = 1439 + 30 = 1469 > 1440 — evening routine can't fit
        assert evening is None
        # Sleep should shift to 23:59 (after the event)
        assert sleep_block["start_time"] == "23:59"


# ---------------------------------------------------------------------------
# Bug 2: System prompt includes midnight rules
# ---------------------------------------------------------------------------


class TestSystemPromptMidnightRules:
    """Test that the system prompt template contains the new scheduling rules."""

    def test_midnight_rule_in_template(self):
        from app.gemini.system_prompt import _PROFILE_TEMPLATE

        assert "23:59" in _PROFILE_TEMPLATE
        assert "until midnight" in _PROFILE_TEMPLATE.lower()

    def test_sleep_check_rule_in_template(self):
        from app.gemini.system_prompt import _PROFILE_TEMPLATE

        assert "7 hours of sleep" in _PROFILE_TEMPLATE

    def test_regenerate_plan_rule_in_template(self):
        from app.gemini.system_prompt import _PROFILE_TEMPLATE

        assert "regenerate_plan" in _PROFILE_TEMPLATE
