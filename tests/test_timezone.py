"""Tests for timezone handling in tool_handlers and planner_generator.

Verifies that Gemini's times (sent as UTC or naive) are correctly
interpreted as the user's local timezone (Israel), and that the planner
converts cached datetimes to local time before extracting HH:MM.
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest


ISRAEL_TZ = ZoneInfo("Asia/Jerusalem")


class TestParseIsoAsLocal:
    """Test that _parse_iso_as_local correctly interprets Gemini's times."""

    def test_naive_datetime_gets_user_tz(self):
        from app.gemini.tool_handlers import _parse_iso_as_local

        dt = _parse_iso_as_local("2026-02-27T21:30:00", ISRAEL_TZ)
        assert dt.tzinfo == ISRAEL_TZ
        assert dt.hour == 21
        assert dt.minute == 30

    def test_utc_datetime_reinterpreted_as_local(self):
        """Gemini often sends local times with Z/+00:00 — should be treated as local."""
        from app.gemini.tool_handlers import _parse_iso_as_local

        dt = _parse_iso_as_local("2026-02-27T21:30:00Z", ISRAEL_TZ)
        assert dt.tzinfo == ISRAEL_TZ
        assert dt.hour == 21  # NOT converted to 23:30 — reinterpreted as 21:30 Israel
        assert dt.minute == 30

    def test_utc_plus_zero_reinterpreted_as_local(self):
        from app.gemini.tool_handlers import _parse_iso_as_local

        dt = _parse_iso_as_local("2026-02-27T21:30:00+00:00", ISRAEL_TZ)
        assert dt.tzinfo == ISRAEL_TZ
        assert dt.hour == 21

    def test_explicit_israel_offset_preserved(self):
        """If Gemini sends with correct Israel offset, keep it as-is."""
        from app.gemini.tool_handlers import _parse_iso_as_local

        dt = _parse_iso_as_local("2026-02-27T21:30:00+02:00", ISRAEL_TZ)
        assert dt.hour == 21
        assert dt.minute == 30
        # Should keep the original +02:00 offset
        assert dt.utcoffset().total_seconds() == 7200

    def test_different_non_utc_offset_preserved(self):
        """If Gemini sends with a non-UTC offset, keep it as-is."""
        from app.gemini.tool_handlers import _parse_iso_as_local

        dt = _parse_iso_as_local("2026-02-27T21:30:00+05:30", ISRAEL_TZ)
        assert dt.hour == 21
        assert dt.utcoffset().total_seconds() == 5.5 * 3600


class TestPlacerTimezoneConversion:
    """Test that _place_calendar_events converts UTC datetimes to local time."""

    def test_utc_event_converted_to_israel_hhmm(self):
        """An event stored as 19:30 UTC should become 21:30 Israel (winter, +2h)."""
        from app.services.planner_generator import _place_calendar_events
        from unittest.mock import MagicMock, patch

        mock_event = MagicMock()
        mock_event.is_all_day = False
        mock_event.title = "Going out"
        mock_event.id = "evt-1"
        # Stored as UTC — 19:30 UTC = 21:30 Israel (winter)
        mock_event.start_time = datetime(2026, 2, 27, 19, 30, tzinfo=timezone.utc)
        mock_event.end_time = datetime(2026, 2, 27, 21, 59, tzinfo=timezone.utc)

        mock_db = MagicMock()
        # Mock UserPreference query to return None (default to Israel)
        mock_db.scalars.return_value.first.return_value = None

        with patch("app.services.planner_generator.CalendarService") as mock_cal_cls:
            mock_cal = MagicMock()
            mock_cal_cls.return_value = mock_cal
            mock_cal.get_cached_events.return_value = [mock_event]

            from datetime import date
            blocks = _place_calendar_events(mock_db, "user1", date(2026, 2, 27))

        assert len(blocks) == 1
        assert blocks[0]["start_time"] == "21:30"  # Israel time, not 19:30 UTC
        assert blocks[0]["end_time"] == "23:59"  # Israel time, not 21:59 UTC

    def test_israel_offset_event_stays_correct(self):
        """An event stored with +02:00 offset should extract correctly."""
        from app.services.planner_generator import _place_calendar_events
        from unittest.mock import MagicMock, patch

        mock_event = MagicMock()
        mock_event.is_all_day = False
        mock_event.title = "Pool"
        mock_event.id = "evt-2"
        # Already in Israel timezone
        mock_event.start_time = datetime(2026, 2, 27, 21, 30, tzinfo=ISRAEL_TZ)
        mock_event.end_time = datetime(2026, 2, 27, 23, 59, tzinfo=ISRAEL_TZ)

        mock_db = MagicMock()
        mock_db.scalars.return_value.first.return_value = None

        with patch("app.services.planner_generator.CalendarService") as mock_cal_cls:
            mock_cal = MagicMock()
            mock_cal_cls.return_value = mock_cal
            mock_cal.get_cached_events.return_value = [mock_event]

            from datetime import date
            blocks = _place_calendar_events(mock_db, "user1", date(2026, 2, 27))

        assert len(blocks) == 1
        assert blocks[0]["start_time"] == "21:30"
        assert blocks[0]["end_time"] == "23:59"

    def test_day_boundaries_use_local_timezone(self):
        """The query range should use local midnight, not UTC midnight."""
        from app.services.planner_generator import _place_calendar_events
        from unittest.mock import MagicMock, patch, call

        mock_db = MagicMock()
        mock_db.scalars.return_value.first.return_value = None

        with patch("app.services.planner_generator.CalendarService") as mock_cal_cls:
            mock_cal = MagicMock()
            mock_cal_cls.return_value = mock_cal
            mock_cal.get_cached_events.return_value = []

            from datetime import date
            _place_calendar_events(mock_db, "user1", date(2026, 2, 27))

            # Verify get_cached_events was called with Israel-timezone boundaries
            call_args = mock_cal.get_cached_events.call_args[0]
            day_start, day_end = call_args
            assert day_start.tzinfo == ISRAEL_TZ
            assert day_start.hour == 0
            assert day_end.hour == 23
