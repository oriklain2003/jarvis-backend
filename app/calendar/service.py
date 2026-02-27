import json
from datetime import datetime, timedelta, timezone

import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.calendar.client import GoogleCalendarClient
from app.calendar.schemas import CalendarEventCreate, CalendarEventUpdate, TimeSlot
from app.config import settings
from app.models.calendar import CalendarEventCache
from app.models.user import OAuthToken, User, UserPreference


logger = logging.getLogger(__name__)


class CalendarService:
    """High-level calendar operations with local cache and Google API."""

    def __init__(self, db: Session, user_id: str):
        self._db = db
        self._user_id = user_id

    def _get_user_timezone(self) -> str:
        """Return the user's IANA timezone string, defaulting to UTC."""
        prefs = self._db.scalars(
            select(UserPreference).where(UserPreference.user_id == self._user_id)
        ).first()
        return prefs.timezone if prefs else "UTC"

    def _get_client(self) -> GoogleCalendarClient:
        token = self._db.scalars(
            select(OAuthToken).where(OAuthToken.user_id == self._user_id)
        ).first()
        if not token:
            raise ValueError("No OAuth token found for user")

        # Check if token needs refresh (normalize to UTC-aware for comparison)
        now = datetime.now(timezone.utc)
        expires_at = token.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            self._refresh_token(token)

        return GoogleCalendarClient(
            access_token=token.access_token,
            refresh_token=token.refresh_token,
        )

    def _refresh_token(self, token: OAuthToken) -> None:
        """Refresh the OAuth access token using the refresh token."""
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request

        creds = Credentials(
            token=token.access_token,
            refresh_token=token.refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=settings.GOOGLE_CLIENT_ID,
            client_secret=settings.GOOGLE_CLIENT_SECRET,
        )
        creds.refresh(Request())
        token.access_token = creds.token
        token.expires_at = creds.expiry.replace(tzinfo=timezone.utc) if creds.expiry else datetime.now(timezone.utc) + timedelta(hours=1)
        self._db.commit()

    def sync_events(
        self,
        time_min: datetime,
        time_max: datetime,
        calendar_id: str = "primary",
    ) -> list[CalendarEventCache]:
        """Pull events from Google Calendar and upsert into local cache."""
        client = self._get_client()
        google_events = client.list_events(
            calendar_id=calendar_id, time_min=time_min, time_max=time_max
        )

        cached = []
        for ge in google_events:
            cached.append(self._upsert_cache(ge, calendar_id))
        self._db.commit()

        return cached

    def _upsert_cache(self, google_event: dict, calendar_id: str) -> CalendarEventCache:
        """Upsert a Google Calendar event into the local cache."""
        google_event_id = google_event["id"]

        existing = self._db.scalars(
            select(CalendarEventCache).where(
                CalendarEventCache.user_id == self._user_id,
                CalendarEventCache.google_event_id == google_event_id,
            )
        ).first()

        start = google_event.get("start", {})
        end = google_event.get("end", {})
        is_all_day = "date" in start

        if is_all_day:
            start_time = datetime.fromisoformat(start["date"]).replace(tzinfo=timezone.utc)
            end_time = datetime.fromisoformat(end["date"]).replace(tzinfo=timezone.utc)
        else:
            start_time = datetime.fromisoformat(start.get("dateTime", start.get("date")))
            end_time = datetime.fromisoformat(end.get("dateTime", end.get("date")))

        values = {
            "title": google_event.get("summary"),
            "description": google_event.get("description"),
            "location": google_event.get("location"),
            "start_time": start_time,
            "end_time": end_time,
            "is_all_day": is_all_day,
            "recurrence_rule": json.dumps(google_event.get("recurrence")) if google_event.get("recurrence") else None,
            "attendees": json.dumps(google_event.get("attendees")) if google_event.get("attendees") else None,
            "status": google_event.get("status", "confirmed"),
            "source_data": json.dumps(google_event),
            "synced_at": datetime.now(timezone.utc),
            "etag": google_event.get("etag"),
        }

        if existing:
            for k, v in values.items():
                setattr(existing, k, v)
            return existing
        else:
            event = CalendarEventCache(
                user_id=self._user_id,
                google_event_id=google_event_id,
                calendar_id=calendar_id,
                **values,
            )
            self._db.add(event)
            return event

    def get_cached_events(
        self,
        time_min: datetime,
        time_max: datetime,
    ) -> list[CalendarEventCache]:
        """Read events from local cache only (fast path)."""
        events = list(
            self._db.scalars(
                select(CalendarEventCache)
                .where(
                    CalendarEventCache.user_id == self._user_id,
                    CalendarEventCache.start_time >= time_min,
                    CalendarEventCache.start_time <= time_max,
                )
                .order_by(CalendarEventCache.start_time)
            ).all()
        )
        logger.debug(
            "[CalendarService.get_cached_events] user=%s range=%s..%s → %d events",
            self._user_id, time_min, time_max, len(events),
        )
        return events

    def get_last_sync_time(self) -> datetime | None:
        """Return the most recent synced_at across all cached events for this user."""
        return self._db.scalar(
            select(func.max(CalendarEventCache.synced_at)).where(
                CalendarEventCache.user_id == self._user_id
            )
        )

    def is_range_stale(self, time_min: datetime, time_max: datetime) -> bool:
        """Check if cached events for a date range are stale."""
        latest_sync = self._db.scalar(
            select(func.max(CalendarEventCache.synced_at)).where(
                CalendarEventCache.user_id == self._user_id,
                CalendarEventCache.start_time >= time_min,
                CalendarEventCache.start_time <= time_max,
            )
        )
        if latest_sync is None:
            return True
        threshold = datetime.now(timezone.utc) - timedelta(
            minutes=settings.CALENDAR_SYNC_STALE_MINUTES
        )
        sync_time = latest_sync
        if sync_time.tzinfo is None:
            sync_time = sync_time.replace(tzinfo=timezone.utc)
        return sync_time < threshold

    def get_events_with_freshness_check(
        self,
        time_min: datetime,
        time_max: datetime,
        calendar_id: str = "primary",
    ) -> list[CalendarEventCache]:
        """Get cached events, syncing from Google first if the cache is stale."""
        if self.is_range_stale(time_min, time_max):
            self.sync_events(time_min, time_max, calendar_id)
        return self.get_cached_events(time_min, time_max)

    def create_event(
        self,
        data: CalendarEventCreate,
        calendar_id: str = "primary",
    ) -> CalendarEventCache:
        """Create event in Google Calendar and cache locally."""
        logger.info(
            "[CalendarService.create_event] title=%r start=%s end=%s all_day=%s",
            data.title, data.start_time, data.end_time, data.is_all_day,
        )
        client = self._get_client()
        tz = self._get_user_timezone()

        if data.is_all_day:
            body = {
                "summary": data.title,
                "description": data.description,
                "location": data.location,
                "start": {"date": data.start_time.strftime("%Y-%m-%d")},
                "end": {"date": data.end_time.strftime("%Y-%m-%d")},
            }
        else:
            body = {
                "summary": data.title,
                "description": data.description,
                "location": data.location,
                "start": {"dateTime": data.start_time.isoformat(), "timeZone": tz},
                "end": {"dateTime": data.end_time.isoformat(), "timeZone": tz},
            }

        created = client.create_event(calendar_id, body)
        logger.info("[CalendarService.create_event] Google API returned: %s", created.get("id"))
        cached = self._upsert_cache(created, calendar_id)
        self._db.commit()
        logger.info(
            "[CalendarService.create_event] Cached event id=%s google_id=%s start=%s",
            cached.id, cached.google_event_id, cached.start_time,
        )
        return cached

    def update_event(
        self,
        google_event_id: str,
        data: CalendarEventUpdate,
        calendar_id: str = "primary",
    ) -> CalendarEventCache:
        """Update event in Google Calendar and cache."""
        client = self._get_client()

        # Get the current event
        current = client.get_event(calendar_id, google_event_id)

        # Apply updates
        tz = self._get_user_timezone()
        if data.title is not None:
            current["summary"] = data.title
        if data.description is not None:
            current["description"] = data.description
        if data.location is not None:
            current["location"] = data.location
        if data.start_time is not None:
            if data.is_all_day:
                current["start"] = {"date": data.start_time.strftime("%Y-%m-%d")}
            else:
                current["start"] = {"dateTime": data.start_time.isoformat(), "timeZone": tz}
        if data.end_time is not None:
            if data.is_all_day:
                current["end"] = {"date": data.end_time.strftime("%Y-%m-%d")}
            else:
                current["end"] = {"dateTime": data.end_time.isoformat(), "timeZone": tz}

        updated = client.update_event(calendar_id, google_event_id, current)
        cached = self._upsert_cache(updated, calendar_id)
        self._db.commit()
        return cached

    def delete_event(
        self,
        google_event_id: str,
        calendar_id: str = "primary",
    ) -> dict | None:
        """Delete event from Google Calendar and remove from cache.

        Returns {"cache_id": str, "event_date": date} if cache entry found, else None.
        """
        client = self._get_client()
        client.delete_event(calendar_id, google_event_id)

        # Remove from local cache
        cached = self._db.scalars(
            select(CalendarEventCache).where(
                CalendarEventCache.user_id == self._user_id,
                CalendarEventCache.google_event_id == google_event_id,
            )
        ).first()
        result = None
        if cached:
            result = {
                "cache_id": str(cached.id),
                "event_date": cached.start_time.date(),
            }
            self._db.delete(cached)
            self._db.commit()
        return result

    def find_free_slots(
        self,
        target_date: datetime,
        duration_minutes: int,
        work_start_hour: int = 9,
        work_end_hour: int = 17,
        work_start_minute: int = 0,
        work_end_minute: int = 0,
    ) -> list[TimeSlot]:
        """Find available time slots in a given day."""
        day_start = target_date.replace(
            hour=work_start_hour, minute=work_start_minute, second=0, microsecond=0
        )
        day_end = target_date.replace(
            hour=work_end_hour, minute=work_end_minute, second=0, microsecond=0
        )

        events = self.get_cached_events(day_start, day_end)
        busy_periods = [
            (e.start_time, e.end_time)
            for e in events
            if not e.is_all_day
        ]
        busy_periods.sort(key=lambda x: x[0])

        duration = timedelta(minutes=duration_minutes)
        slots = []
        current = day_start

        for busy_start, busy_end in busy_periods:
            if current + duration <= busy_start:
                slots.append(TimeSlot(start=current, end=busy_start))
            current = max(current, busy_end)

        if current + duration <= day_end:
            slots.append(TimeSlot(start=current, end=day_end))

        return slots


def sync_active_users(db: Session) -> dict[str, int]:
    """Sync calendar events for all users who have valid OAuth tokens.

    Returns {user_id: event_count} for logging (-1 on failure).
    """
    tokens = db.scalars(
        select(OAuthToken).join(User).where(User.is_active.is_(True))
    ).all()

    results: dict[str, int] = {}
    now = datetime.now(timezone.utc)
    time_min = (now - timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    time_max = (now + timedelta(days=6)).replace(
        hour=23, minute=59, second=59, microsecond=0
    )

    for token in tokens:
        try:
            cal = CalendarService(db, token.user_id)
            events = cal.sync_events(time_min, time_max)
            results[token.user_id] = len(events)
        except Exception as e:
            logger.warning(
                "Background sync failed for user %s: %s", token.user_id, e
            )
            results[token.user_id] = -1

    return results
