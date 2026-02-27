import json
from datetime import datetime

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from app.config import settings


class GoogleCalendarClient:
    """Wraps google-api-python-client for Google Calendar operations."""

    def __init__(self, access_token: str, refresh_token: str | None = None):
        creds = Credentials(
            token=access_token,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=settings.GOOGLE_CLIENT_ID,
            client_secret=settings.GOOGLE_CLIENT_SECRET,
        )
        self._service = build("calendar", "v3", credentials=creds)

    def list_events(
        self,
        calendar_id: str = "primary",
        time_min: datetime | None = None,
        time_max: datetime | None = None,
        max_results: int = 250,
    ) -> list[dict]:
        kwargs = {
            "calendarId": calendar_id,
            "maxResults": max_results,
            "singleEvents": True,
            "orderBy": "startTime",
        }
        if time_min:
            kwargs["timeMin"] = time_min.isoformat()
        if time_max:
            kwargs["timeMax"] = time_max.isoformat()

        events = []
        request = self._service.events().list(**kwargs)
        while request is not None:
            response = request.execute()
            events.extend(response.get("items", []))
            request = self._service.events().list_next(request, response)
        return events

    def get_event(self, calendar_id: str, event_id: str) -> dict:
        return self._service.events().get(
            calendarId=calendar_id, eventId=event_id
        ).execute()

    def create_event(self, calendar_id: str, event_body: dict) -> dict:
        return self._service.events().insert(
            calendarId=calendar_id, body=event_body
        ).execute()

    def update_event(self, calendar_id: str, event_id: str, event_body: dict) -> dict:
        return self._service.events().update(
            calendarId=calendar_id, eventId=event_id, body=event_body
        ).execute()

    def delete_event(self, calendar_id: str, event_id: str) -> None:
        self._service.events().delete(
            calendarId=calendar_id, eventId=event_id
        ).execute()
