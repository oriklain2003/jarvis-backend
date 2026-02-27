from datetime import datetime
from pydantic import BaseModel


class CalendarEventCreate(BaseModel):
    title: str
    start_time: datetime
    end_time: datetime
    description: str | None = None
    location: str | None = None
    is_all_day: bool = False


class CalendarEventUpdate(BaseModel):
    title: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    description: str | None = None
    location: str | None = None
    is_all_day: bool | None = None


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


class TimeSlot(BaseModel):
    start: datetime
    end: datetime
