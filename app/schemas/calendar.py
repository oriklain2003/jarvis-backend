from datetime import datetime
from pydantic import BaseModel


class CalendarEventResponse(BaseModel):
    id: str
    google_event_id: str
    title: str | None
    description: str | None
    location: str | None
    start_time: datetime
    end_time: datetime
    is_all_day: bool
    status: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class CalendarSyncRequest(BaseModel):
    start_date: str
    end_date: str


class CalendarSyncStatusResponse(BaseModel):
    last_synced_at: datetime | None
