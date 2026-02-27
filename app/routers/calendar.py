from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.calendar.schemas import CalendarEventCreate, CalendarEventUpdate
from app.calendar.service import CalendarService
from app.database import get_db
from app.models.user import User
from app.schemas.calendar import CalendarEventResponse, CalendarSyncRequest, CalendarSyncStatusResponse
from app.websocket import manager


async def _broadcast(user_id: str, event_type: str, data: dict):
    await manager.broadcast_to_user(user_id, event_type, data)


router = APIRouter(prefix="/calendar", tags=["calendar"])


@router.get("/events", response_model=list[CalendarEventResponse])
def list_events(
    start_date: str,
    end_date: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    start = datetime.fromisoformat(start_date).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(end_date).replace(
        hour=23, minute=59, second=59, tzinfo=timezone.utc
    )
    cal = CalendarService(db, user.id)
    return cal.get_cached_events(start, end)


@router.post("/sync", response_model=list[CalendarEventResponse])
def sync_events(
    body: CalendarSyncRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    start = datetime.fromisoformat(body.start_date).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(body.end_date).replace(
        hour=23, minute=59, second=59, tzinfo=timezone.utc
    )
    cal = CalendarService(db, user.id)
    events = cal.sync_events(start, end)
    background_tasks.add_task(
        _broadcast,
        user.id,
        "calendar_synced",
        {
            "count": len(events),
            "start_date": body.start_date,
            "end_date": body.end_date,
            "synced_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    return events


@router.get("/sync/status", response_model=CalendarSyncStatusResponse)
def get_sync_status(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cal = CalendarService(db, user.id)
    last_sync = cal.get_last_sync_time()
    return CalendarSyncStatusResponse(last_synced_at=last_sync)


@router.post("/events", response_model=CalendarEventResponse, status_code=201)
def create_event(
    body: CalendarEventCreate,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cal = CalendarService(db, user.id)
    event = cal.create_event(body)
    background_tasks.add_task(
        _broadcast,
        user.id,
        "calendar_event_created",
        {"id": event.id, "google_event_id": event.google_event_id, "title": event.title},
    )
    return event


@router.patch("/events/{google_event_id}", response_model=CalendarEventResponse)
def update_event(
    google_event_id: str,
    body: CalendarEventUpdate,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cal = CalendarService(db, user.id)
    event = cal.update_event(google_event_id, body)
    background_tasks.add_task(
        _broadcast,
        user.id,
        "calendar_event_updated",
        {"id": event.id, "google_event_id": google_event_id, "title": event.title},
    )
    return event


@router.delete("/events/{google_event_id}", status_code=204)
def delete_event(
    google_event_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cal = CalendarService(db, user.id)
    cal.delete_event(google_event_id)
    background_tasks.add_task(
        _broadcast,
        user.id,
        "calendar_event_deleted",
        {"google_event_id": google_event_id},
    )
