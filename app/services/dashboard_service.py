from datetime import date, datetime, timezone, timedelta

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.models.task import Task, TaskStatus
from app.models.habit import Habit, HabitCompletion
from app.models.calendar import CalendarEventCache
from app.models.user import UserPreference, UserProfile
from app.services import task_chunk_service


def get_dashboard_state(db: Session, user_id: str) -> dict:
    """Aggregates tasks, habits with today's completions, and upcoming calendar events."""
    # Tasks grouped by status
    tasks = db.scalars(
        select(Task).where(Task.user_id == user_id, Task.deleted_at.is_(None))
        .order_by(Task.position, Task.created_at)
    ).all()

    # Bulk-fetch split progress for all tasks (single GROUP BY query)
    all_task_ids = [t.id for t in tasks]
    split_progress_map = task_chunk_service.get_split_progress_bulk(db, all_task_ids)

    tasks_by_status = {"todo": [], "doing": [], "done": []}
    for task in tasks:
        task_data = {
            "id": task.id,
            "title": task.title,
            "description": task.description,
            "status": task.status.value,
            "priority": task.priority,
            "due_date": task.due_date.isoformat() if task.due_date else None,
            "position": task.position,
            "estimated_minutes": task.estimated_minutes,
            "actual_minutes": task.actual_minutes,
        }
        progress = split_progress_map.get(task.id)
        if progress:
            task_data["split_progress"] = progress
        tasks_by_status[task.status.value].append(task_data)

    # Active habits with today's completions
    habits = db.scalars(
        select(Habit).where(
            Habit.user_id == user_id,
            Habit.deleted_at.is_(None),
            Habit.is_active.is_(True),
        ).order_by(Habit.created_at)
    ).all()

    today = date.today()
    today_completions = {
        c.habit_id: c
        for c in db.scalars(
            select(HabitCompletion).where(
                HabitCompletion.user_id == user_id,
                HabitCompletion.completed_date == today,
            )
        ).all()
    }

    habits_data = []
    for habit in habits:
        completion = today_completions.get(habit.id)
        habits_data.append({
            "id": habit.id,
            "name": habit.name,
            "description": habit.description,
            "frequency": habit.frequency.value,
            "target_count": habit.target_count,
            "current_streak": habit.current_streak,
            "longest_streak": habit.longest_streak,
            "completed_today": completion is not None,
            "today_count": completion.count if completion else 0,
        })

    # Upcoming calendar events (next 24 hours)
    now = datetime.now(timezone.utc)
    tomorrow = datetime(now.year, now.month, now.day, 23, 59, 59, tzinfo=timezone.utc)
    events = db.scalars(
        select(CalendarEventCache).where(
            CalendarEventCache.user_id == user_id,
            CalendarEventCache.start_time >= now,
            CalendarEventCache.start_time <= tomorrow,
        ).order_by(CalendarEventCache.start_time)
    ).all()

    events_data = [
        {
            "id": e.id,
            "google_event_id": e.google_event_id,
            "title": e.title,
            "start_time": e.start_time.isoformat(),
            "end_time": e.end_time.isoformat(),
            "location": e.location,
            "is_all_day": e.is_all_day,
        }
        for e in events
    ]

    # User profile (scheduling data)
    import json as _json
    profile = db.scalars(
        select(UserProfile).where(UserProfile.user_id == user_id)
    ).first()
    profile_data = None
    if profile:
        routines = profile.routines
        if isinstance(routines, str):
            routines = _json.loads(routines)
        profile_data = {
            "work_start_time": profile.work_start_time,
            "work_end_time": profile.work_end_time,
            "work_days": profile.work_days,
            "wake_time": profile.wake_time,
            "sleep_time": profile.sleep_time,
            "routines": routines,
        }

    # User timezone
    pref = db.scalars(
        select(UserPreference).where(UserPreference.user_id == user_id)
    ).first()
    user_timezone = pref.timezone if pref and pref.timezone and pref.timezone != "UTC" else "Asia/Jerusalem"

    # Patterns — recent activity stats
    seven_days_ago = now - timedelta(days=7)
    tasks_completed_7d = db.scalar(
        select(func.count()).select_from(Task).where(
            Task.user_id == user_id,
            Task.deleted_at.is_(None),
            Task.status == TaskStatus.DONE,
            Task.updated_at >= seven_days_ago,
        )
    ) or 0

    fourteen_days_ago = now - timedelta(days=14)
    habit_completions_14d = db.scalar(
        select(func.count()).select_from(HabitCompletion).where(
            HabitCompletion.user_id == user_id,
            HabitCompletion.completed_date >= (today - timedelta(days=14)),
        )
    ) or 0
    num_active_habits = len(habits)  # already queried above
    if num_active_habits > 0:
        habit_completion_rate = round((habit_completions_14d / (num_active_habits * 14)) * 100)
    else:
        habit_completion_rate = 0

    patterns = {
        "tasks_completed_7d": tasks_completed_7d,
        "habit_completion_rate": habit_completion_rate,
        "avg_free_hours": None,
    }

    # Calendar sync freshness
    latest_cache_updated = db.scalar(
        select(func.max(CalendarEventCache.updated_at)).where(
            CalendarEventCache.user_id == user_id
        )
    )
    if latest_cache_updated is not None:
        if latest_cache_updated.tzinfo is None:
            latest_cache_updated = latest_cache_updated.replace(tzinfo=timezone.utc)
        calendar_sync_minutes_ago = round((now - latest_cache_updated).total_seconds() / 60, 1)
    else:
        calendar_sync_minutes_ago = None

    return {
        "tasks": tasks_by_status,
        "habits": habits_data,
        "calendar_events": events_data,
        "user_profile": profile_data,
        "user_timezone": user_timezone,
        "patterns": patterns,
        "calendar_sync_minutes_ago": calendar_sync_minutes_ago,
    }
