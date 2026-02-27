import json
import logging
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.calendar.schemas import CalendarEventCreate, CalendarEventUpdate
from app.calendar.service import CalendarService
from app.models.task import Task, TaskStatus
from app.models.task_chunk import ChunkStatus
from app.services import dashboard_service, habit_service, planner_service, task_chunk_service, task_service, user_service
from app.services.planner_generator import generate_plan_for_date

logger = logging.getLogger(__name__)

# Default timezone for interpreting Gemini's times (Israel)
_DEFAULT_TZ = ZoneInfo("Asia/Jerusalem")


def _get_user_tz(db: Session, user_id: str) -> ZoneInfo:
    """Return the user's timezone as a ZoneInfo, defaulting to Asia/Jerusalem."""
    prefs = user_service.get_preferences(db, user_id)
    tz_name = prefs.timezone if prefs and prefs.timezone and prefs.timezone != "UTC" else "Asia/Jerusalem"
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return _DEFAULT_TZ


def _parse_iso(s: str) -> datetime:
    """Parse ISO 8601 string; accepts trailing Z (Python 3.10 fromisoformat does not)."""
    normalized = s.replace("Z", "+00:00")
    return datetime.fromisoformat(normalized)


def _parse_iso_as_local(s: str, tz: ZoneInfo) -> datetime:
    """Parse ISO 8601 string and interpret as user's local time.

    Gemini sends times matching the user's timezone (from system prompt)
    but often omits the offset or uses Z/+00:00. This function:
    - If the datetime is naive, attaches the user's timezone
    - If the datetime has UTC offset (+00:00 / Z), re-interprets it as local time
    - If the datetime already has a non-UTC offset, keeps it as-is
    """
    normalized = s.replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized)

    if dt.tzinfo is None:
        # Naive datetime — attach user's timezone
        return dt.replace(tzinfo=tz)

    # Check if it's UTC (offset = 0) — Gemini often sends local times as UTC
    if dt.utcoffset().total_seconds() == 0:
        # Re-interpret as user's local time (strip UTC, attach local tz)
        return dt.replace(tzinfo=tz)

    # Already has a non-UTC offset — keep as-is
    return dt


def _parse_date(value) -> date | None:
    """Parse due_date from Gemini args: may be str, date, None, or other (e.g. from API)."""
    if value is None:
        return None
    if isinstance(value, date):
        return value if not isinstance(value, datetime) else value.date()
    if isinstance(value, datetime):
        return value.date()
    s = str(value).strip()
    if not s:
        return None
    return date.fromisoformat(s)


def handle_get_dashboard_state(db: Session, user_id: str, args: dict) -> dict:
    return dashboard_service.get_dashboard_state(db, user_id)


def handle_update_task_status(db: Session, user_id: str, args: dict) -> dict:
    task_id = args.get("task_id")

    if task_id:
        # Update existing task
        task = task_service.get_task(db, task_id)
        if not task:
            return {"error": f"Task {task_id} not found"}

        update_kwargs = {}
        if "title" in args:
            update_kwargs["title"] = args["title"]
        if "status" in args:
            update_kwargs["status"] = TaskStatus(args["status"])
        if "description" in args:
            update_kwargs["description"] = args["description"]
        if "priority" in args:
            update_kwargs["priority"] = args["priority"]
        if "due_date" in args:
            parsed = _parse_date(args["due_date"])
            if parsed is not None:
                update_kwargs["due_date"] = parsed
        if "estimated_minutes" in args:
            update_kwargs["estimated_minutes"] = int(args["estimated_minutes"])
        if "actual_minutes" in args:
            update_kwargs["actual_minutes"] = int(args["actual_minutes"])

        task = task_service.update_task(db, task, **update_kwargs)
        return {
            "action": "updated",
            "task_id": task.id,
            "title": task.title,
            "status": task.status.value,
        }
    else:
        # Create new task
        title = args.get("title", "Untitled task")
        status = TaskStatus(args["status"]) if "status" in args else TaskStatus.TODO
        due = _parse_date(args["due_date"]) if "due_date" in args else None

        est = int(args["estimated_minutes"]) if "estimated_minutes" in args else None
        task = task_service.create_task(
            db,
            user_id=user_id,
            title=title,
            description=args.get("description"),
            status=status,
            priority=args.get("priority", 0),
            due_date=due,
            estimated_minutes=est,
        )
        return {
            "action": "created",
            "task_id": task.id,
            "title": task.title,
            "status": task.status.value,
        }


def handle_log_habit_completion(db: Session, user_id: str, args: dict) -> dict:
    habit_id = args["habit_id"]
    habit = habit_service.get_habit(db, habit_id)
    if not habit:
        return {"error": f"Habit {habit_id} not found"}

    completion = habit_service.log_completion(
        db,
        habit,
        user_id=user_id,
        completed_date=date.today(),
        notes=args.get("notes"),
        source="chat",
    )
    return {
        "action": "logged",
        "habit_id": habit.id,
        "habit_name": habit.name,
        "current_streak": habit.current_streak,
        "completed_date": completion.completed_date.isoformat(),
    }


def handle_get_calendar_events(db: Session, user_id: str, args: dict) -> dict:
    start = datetime.fromisoformat(args["start_date"]).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(args["end_date"]).replace(
        hour=23, minute=59, second=59, tzinfo=timezone.utc
    )

    logger.info("[get_calendar_events] user=%s range=%s..%s", user_id, start, end)

    cal_service = CalendarService(db, user_id)
    events = cal_service.get_events_with_freshness_check(start, end)

    logger.info("[get_calendar_events] returning %d events", len(events))

    return {
        "events": [
            {
                "id": e.google_event_id,
                "title": e.title,
                "start": e.start_time.isoformat(),
                "end": e.end_time.isoformat(),
                "location": e.location,
            }
            for e in events
        ]
    }


def handle_commit_calendar_events(db: Session, user_id: str, args: dict) -> dict:
    action = args["action"]
    logger.info("[commit_calendar_events] user=%s action=%s args=%s", user_id, action, args)
    cal_service = CalendarService(db, user_id)
    user_tz = _get_user_tz(db, user_id)

    if action == "create":
        start_time = _parse_iso_as_local(args["start_time"], user_tz)
        end_time = _parse_iso_as_local(args["end_time"], user_tz)

        # Cross-midnight validation: clamp end_time to 23:59 same day
        if end_time.date() != start_time.date():
            logger.info(
                "[commit_calendar_events] Cross-midnight detected, clamping end_time from %s to 23:59 on %s",
                end_time, start_time.date(),
            )
            end_time = end_time.replace(
                year=start_time.year, month=start_time.month, day=start_time.day,
                hour=23, minute=59, second=0, microsecond=0,
            )

        if end_time <= start_time:
            return {"error": f"end_time ({end_time}) must be after start_time ({start_time})"}

        data = CalendarEventCreate(
            title=args["title"],
            start_time=start_time,
            end_time=end_time,
            description=args.get("description"),
            location=args.get("location"),
        )
        event = cal_service.create_event(data)
        logger.info(
            "[commit_calendar_events] CREATED event google_id=%s title=%s start=%s end=%s",
            event.google_event_id, event.title, event.start_time, event.end_time,
        )

        # Auto-regenerate plan for the event date
        event_date = start_time.date()
        try:
            generate_plan_for_date(db, user_id, event_date, force=True)
            logger.info("[commit_calendar_events] Auto-regenerated plan for %s", event_date)
        except Exception as e:
            logger.warning("[commit_calendar_events] Plan regen failed for %s: %s", event_date, e)

        return {
            "action": "created",
            "event_id": event.google_event_id,
            "title": event.title,
            "_ws_event": "calendar_event_created",
            "_ws_data": {
                "id": str(event.id) if hasattr(event, "id") else None,
                "google_event_id": event.google_event_id,
                "title": event.title,
            },
        }
    elif action == "update":
        start_time = _parse_iso_as_local(args["start_time"], user_tz) if "start_time" in args else None
        end_time = _parse_iso_as_local(args["end_time"], user_tz) if "end_time" in args else None

        # Cross-midnight validation for update
        if start_time and end_time and end_time.date() != start_time.date():
            logger.info(
                "[commit_calendar_events] Cross-midnight detected in update, clamping end_time from %s to 23:59 on %s",
                end_time, start_time.date(),
            )
            end_time = end_time.replace(
                year=start_time.year, month=start_time.month, day=start_time.day,
                hour=23, minute=59, second=0, microsecond=0,
            )

        if start_time and end_time and end_time <= start_time:
            return {"error": f"end_time ({end_time}) must be after start_time ({start_time})"}

        data = CalendarEventUpdate(
            title=args.get("title"),
            start_time=start_time,
            end_time=end_time,
            description=args.get("description"),
            location=args.get("location"),
        )
        event = cal_service.update_event(args["event_id"], data)
        logger.info(
            "[commit_calendar_events] UPDATED event google_id=%s title=%s",
            event.google_event_id, event.title,
        )

        # Auto-regenerate plan for the event date
        event_date = (start_time or event.start_time).date() if hasattr(event.start_time, 'date') else start_time.date() if start_time else None
        if event_date:
            try:
                generate_plan_for_date(db, user_id, event_date, force=True)
                logger.info("[commit_calendar_events] Auto-regenerated plan for %s after update", event_date)
            except Exception as e:
                logger.warning("[commit_calendar_events] Plan regen failed for %s: %s", event_date, e)

        return {
            "action": "updated",
            "event_id": event.google_event_id,
            "title": event.title,
            "_ws_event": "calendar_event_updated",
            "_ws_data": {
                "id": str(event.id) if hasattr(event, "id") else None,
                "google_event_id": event.google_event_id,
                "title": event.title,
            },
        }
    elif action == "delete":
        delete_info = cal_service.delete_event(args["event_id"])
        logger.info("[commit_calendar_events] DELETED event google_id=%s", args["event_id"])

        # Cascade: remove orphaned planner blocks
        affected_plans = []
        if delete_info:
            affected_plans = planner_service.delete_blocks_for_calendar_event(
                db, user_id, delete_info["cache_id"]
            )
            if affected_plans:
                logger.info(
                    "[commit_calendar_events] Cascade-deleted %d planner block(s) for event %s",
                    len(affected_plans), args["event_id"],
                )

        return {
            "action": "deleted",
            "event_id": args["event_id"],
            "planner_blocks_removed": len(affected_plans),
            "_ws_event": "calendar_event_deleted",
            "_ws_data": {"google_event_id": args["event_id"]},
        }

    return {"error": f"Unknown action: {action}"}


def _parse_hhmm(t: str) -> tuple[int, int]:
    """Parse 'HH:MM' string into (hour, minute)."""
    parts = t.split(":")
    return int(parts[0]), int(parts[1])


def handle_negotiate_schedule(db: Session, user_id: str, args: dict) -> dict:
    target_date = _parse_iso(args["date"]).replace(tzinfo=timezone.utc)
    duration = args["duration_minutes"]
    activity_type = args.get("activity_type")

    # Load user profile for boundaries
    profile = user_service.get_profile(db, user_id)

    if profile:
        wake_h, wake_m = _parse_hhmm(profile.wake_time)
        sleep_h, sleep_m = _parse_hhmm(profile.sleep_time)
        work_start_h, work_start_m = _parse_hhmm(profile.work_start_time)
        work_end_h, work_end_m = _parse_hhmm(profile.work_end_time)
    else:
        wake_h, wake_m = 7, 0
        sleep_h, sleep_m = 23, 0
        work_start_h, work_start_m = 9, 0
        work_end_h, work_end_m = 17, 0

    # Determine search boundaries based on activity type
    if activity_type == "work":
        start_h, start_m = work_start_h, work_start_m
        end_h, end_m = work_end_h, work_end_m
    elif activity_type in ("personal", "health", "social"):
        # Search full awake hours but prefer non-work time
        start_h, start_m = wake_h, wake_m
        end_h, end_m = sleep_h, sleep_m
    else:
        # Default: awake hours
        start_h, start_m = wake_h, wake_m
        end_h, end_m = sleep_h, sleep_m

    cal_service = CalendarService(db, user_id)
    slots = cal_service.find_free_slots(
        target_date, duration,
        work_start_hour=start_h, work_end_hour=end_h,
        work_start_minute=start_m, work_end_minute=end_m,
    )

    preferred = args.get("preferred_time")
    if preferred:
        filtered = []
        for slot in slots:
            hour = slot.start.hour
            if preferred == "morning" and 6 <= hour < 12:
                filtered.append(slot)
            elif preferred == "afternoon" and 12 <= hour < 17:
                filtered.append(slot)
            elif preferred == "evening" and 17 <= hour < 22:
                filtered.append(slot)
        if filtered:
            slots = filtered

    # Also return tasks due on this date for conflict awareness
    from sqlalchemy import select
    tasks_due = list(db.scalars(
        select(Task).where(
            Task.user_id == user_id,
            Task.due_date == target_date.date(),
            Task.deleted_at.is_(None),
            Task.status != TaskStatus.DONE,
        )
    ).all())

    return {
        "date": args["date"],
        "duration_minutes": duration,
        "activity_type": activity_type,
        "user_schedule": {
            "wake": f"{wake_h:02d}:{wake_m:02d}",
            "sleep": f"{sleep_h:02d}:{sleep_m:02d}",
            "work_start": f"{work_start_h:02d}:{work_start_m:02d}",
            "work_end": f"{work_end_h:02d}:{work_end_m:02d}",
        },
        "free_slots": [
            {"start": s.start.isoformat(), "end": s.end.isoformat()}
            for s in slots
        ],
        "tasks_due_on_date": [
            {
                "id": t.id,
                "title": t.title,
                "estimated_minutes": t.estimated_minutes,
                "status": t.status.value,
            }
            for t in tasks_due
        ],
    }


def handle_plan_day(db: Session, user_id: str, args: dict) -> dict:
    target_date = _parse_iso(args["date"]).replace(tzinfo=timezone.utc)

    # Load profile
    profile = user_service.get_profile(db, user_id)
    if profile:
        wake_h, wake_m = _parse_hhmm(profile.wake_time)
        sleep_h, sleep_m = _parse_hhmm(profile.sleep_time)
    else:
        wake_h, wake_m = 7, 0
        sleep_h, sleep_m = 23, 0

    # Calendar events for the day
    day_start = target_date.replace(hour=wake_h, minute=wake_m, second=0, microsecond=0)
    day_end = target_date.replace(hour=sleep_h, minute=sleep_m, second=0, microsecond=0)

    cal_service = CalendarService(db, user_id)
    events = cal_service.get_cached_events(day_start, day_end)

    events_data = [
        {
            "id": e.google_event_id,
            "title": e.title,
            "start": e.start_time.isoformat(),
            "end": e.end_time.isoformat(),
            "is_all_day": e.is_all_day,
            "description": e.description,
            "location": e.location,
        }
        for e in events
    ]

    # Pending tasks (due on/before this date or no due date, not done)
    from sqlalchemy import select, or_
    tasks = list(db.scalars(
        select(Task).where(
            Task.user_id == user_id,
            Task.deleted_at.is_(None),
            Task.status != TaskStatus.DONE,
            or_(
                Task.due_date <= target_date.date(),
                Task.due_date.is_(None),
            ),
        ).order_by(Task.priority.desc(), Task.position)
    ).all())

    tasks_data = [
        {
            "id": t.id,
            "title": t.title,
            "status": t.status.value,
            "priority": t.priority,
            "due_date": t.due_date.isoformat() if t.due_date else None,
            "estimated_minutes": t.estimated_minutes,
        }
        for t in tasks
    ]

    # Free slots (minimum 15 min granularity)
    slots = cal_service.find_free_slots(
        target_date, 15,
        work_start_hour=wake_h, work_end_hour=sleep_h,
        work_start_minute=wake_m, work_end_minute=sleep_m,
    )
    free_slots_data = [
        {"start": s.start.isoformat(), "end": s.end.isoformat()}
        for s in slots
    ]

    # Feasibility summary
    total_estimated = sum(t.estimated_minutes or 0 for t in tasks)
    total_free_minutes = sum(
        int((datetime.fromisoformat(s["end"]) - datetime.fromisoformat(s["start"])).total_seconds() / 60)
        for s in free_slots_data
    )
    tasks_without_estimate = sum(1 for t in tasks if t.estimated_minutes is None)

    return {
        "date": args["date"],
        "calendar_events": events_data,
        "pending_tasks": tasks_data,
        "free_slots": free_slots_data,
        "summary": {
            "total_estimated_minutes": total_estimated,
            "total_free_minutes": total_free_minutes,
            "tasks_without_estimate": tasks_without_estimate,
            "feasible": total_estimated <= total_free_minutes,
            "stress_level": (
                "high" if total_free_minutes < 120 or (total_estimated > total_free_minutes) else
                "medium" if total_free_minutes < 240 else
                "low"
            ),
            "conflicts": [
                {"type": "no_estimate", "task_id": t.id, "title": t.title}
                for t in tasks if t.estimated_minutes is None
            ][:5] + [
                {"type": "overdue", "task_id": t.id, "title": t.title, "due": t.due_date.isoformat()}
                for t in tasks if t.due_date and t.due_date < target_date.date()
            ][:5],
        },
    }


def handle_get_planner_state(db: Session, user_id: str, args: dict) -> dict:
    target_date = date.fromisoformat(args["date"]) if "date" in args else date.today()

    plan = planner_service.get_daily_plan(db, user_id, target_date)

    if not plan or plan.status.value != "ready":
        # Generate on demand
        try:
            plan = generate_plan_for_date(db, user_id, target_date, force=True)
        except Exception as e:
            logger.error("[get_planner_state] Generation failed: %s", e)
            return {"error": f"Could not generate plan for {target_date}: {str(e)}"}

    blocks_data = []
    for block in sorted(plan.blocks, key=lambda b: b.start_time):
        blocks_data.append({
            "type": block.block_type.value,
            "title": block.title,
            "start": block.start_time,
            "end": block.end_time,
            "description": block.description,
            "is_locked": block.is_locked,
        })

    return {
        "date": target_date.isoformat(),
        "status": plan.status.value,
        "summary": plan.summary,
        "task_count": plan.task_count,
        "habit_count": plan.habit_count,
        "event_count": plan.event_count,
        "blocks": blocks_data,
    }


def handle_regenerate_plan(db: Session, user_id: str, args: dict) -> dict:
    reason = args.get("reason", "user requested")
    target_date = date.fromisoformat(args["date"]) if "date" in args else date.today()

    logger.info("[regenerate_plan] user=%s date=%s reason=%s", user_id, target_date, reason)

    try:
        plan = generate_plan_for_date(db, user_id, target_date, force=True)
        return {
            "action": "regenerated",
            "date": target_date.isoformat(),
            "status": plan.status.value,
            "block_count": len(plan.blocks) if plan.blocks else 0,
            "reason": reason,
            "_ws_event": "plan_generated",
            "_ws_data": {"date": target_date.isoformat(), "reason": reason},
        }
    except Exception as e:
        logger.error("[regenerate_plan] Failed: %s", e)
        return {"error": f"Plan regeneration failed: {str(e)}"}


def handle_split_task(db: Session, user_id: str, args: dict) -> dict:
    task_id = args.get("task_id")
    chunks_input = args.get("chunks", [])

    # Validate task exists and belongs to user
    task = task_service.get_task(db, task_id)
    if not task:
        return {"error": f"Task {task_id} not found"}
    if task.user_id != user_id:
        return {"error": "Task does not belong to you"}

    # Validate chunk count
    if len(chunks_input) < 2:
        return {"error": "Need at least 2 chunks to split a task"}
    if len(chunks_input) > 10:
        return {"error": "Maximum 10 chunks allowed"}

    # Check if task already has chunks
    existing = task_chunk_service.get_chunks_for_task(db, task_id)
    if existing:
        return {"error": "Task is already split. Complete or delete existing sessions first."}

    user_tz = _get_user_tz(db, user_id)
    cal_service = CalendarService(db, user_id)
    total = len(chunks_input)

    chunks_data = []
    created_event_ids = []

    try:
        for i, chunk in enumerate(chunks_input):
            chunk_date = _parse_date(chunk["date"])
            start_time = _parse_iso_as_local(chunk["start_time"], user_tz)
            end_time = _parse_iso_as_local(chunk["end_time"], user_tz)
            duration = int((end_time - start_time).total_seconds() / 60)

            if duration <= 0:
                return {"error": f"Chunk {i+1}: end_time must be after start_time"}

            # Create Google Calendar event
            event_data = CalendarEventCreate(
                title=f"{task.title} ({i+1}/{total})",
                start_time=start_time,
                end_time=end_time,
                description=f"Split task session {i+1} of {total}",
            )
            event = cal_service.create_event(event_data)
            created_event_ids.append(event.google_event_id)

            chunks_data.append({
                "scheduled_date": chunk_date,
                "start_time": start_time,
                "end_time": end_time,
                "duration_minutes": duration,
                "google_event_id": event.google_event_id,
            })

        # Create TaskChunk records
        task_chunk_service.create_chunks(db, task_id, user_id, chunks_data)

        # Update parent task: status=DOING, due_date=last chunk date
        last_date = chunks_data[-1]["scheduled_date"]
        task_service.update_task(db, task, status=TaskStatus.DOING, due_date=last_date)

        # Regenerate planner for affected dates
        affected_dates = {cd["scheduled_date"] for cd in chunks_data}
        for d in affected_dates:
            try:
                generate_plan_for_date(db, user_id, d, force=True)
            except Exception as e:
                logger.warning("[split_task] Plan regen failed for %s: %s", d, e)

        logger.info(
            "[split_task] Split task %s into %d chunks with calendar events",
            task_id, total,
        )

        return {
            "action": "split",
            "task_id": task_id,
            "title": task.title,
            "total_chunks": total,
            "chunks": [
                {
                    "index": i,
                    "date": str(cd["scheduled_date"]),
                    "start": cd["start_time"].isoformat(),
                    "end": cd["end_time"].isoformat(),
                    "duration_minutes": cd["duration_minutes"],
                    "google_event_id": cd["google_event_id"],
                }
                for i, cd in enumerate(chunks_data)
            ],
            "_ws_event": "task_updated",
            "_ws_data": {"id": task_id, "title": task.title, "action": "split"},
        }

    except Exception as e:
        # Rollback: delete any calendar events we created
        for event_id in created_event_ids:
            try:
                cal_service.delete_event(event_id)
            except Exception:
                pass
        logger.error("[split_task] Failed: %s", e, exc_info=True)
        return {"error": f"Failed to split task: {str(e)}"}


def handle_complete_task_chunk(db: Session, user_id: str, args: dict) -> dict:
    task_id = args.get("task_id")
    chunk_index = args.get("chunk_index")

    # Get chunks for task
    chunks = task_chunk_service.get_chunks_for_task(db, task_id)
    if not chunks:
        return {"error": f"Task {task_id} has no split sessions"}

    # Find target chunk
    target = None
    if chunk_index is not None:
        chunk_index = int(chunk_index)
        for c in chunks:
            if c.chunk_index == chunk_index:
                target = c
                break
        if not target:
            return {"error": f"Chunk index {chunk_index} not found"}
    else:
        # Find next scheduled chunk
        for c in chunks:
            if c.status == ChunkStatus.SCHEDULED:
                target = c
                break
        if not target:
            return {"error": "No more scheduled sessions to complete"}

    if target.status == ChunkStatus.COMPLETED:
        return {"error": f"Session {target.chunk_index + 1} is already completed"}

    # Mark as completed
    task_chunk_service.complete_chunk(db, target.id, user_id)

    # Auto-complete parent if all done
    parent_completed = task_chunk_service.auto_complete_parent_if_done(db, task_id)

    # Get updated progress
    progress = task_chunk_service.get_split_progress(db, task_id)

    task = task_service.get_task(db, task_id)
    title = task.title if task else "Unknown"

    result = {
        "action": "chunk_completed",
        "task_id": task_id,
        "title": title,
        "chunk_index": target.chunk_index,
        "chunk_label": f"Session {target.chunk_index + 1}/{target.total_chunks}",
        "progress": progress,
        "parent_completed": parent_completed,
        "_ws_event": "task_updated",
        "_ws_data": {"id": task_id, "title": title, "action": "chunk_completed"},
    }

    return result


TOOL_HANDLERS = {
    "get_dashboard_state": handle_get_dashboard_state,
    "update_task_status": handle_update_task_status,
    "log_habit_completion": handle_log_habit_completion,
    "get_calendar_events": handle_get_calendar_events,
    "commit_calendar_events": handle_commit_calendar_events,
    "negotiate_schedule": handle_negotiate_schedule,
    "plan_day": handle_plan_day,
    "get_planner_state": handle_get_planner_state,
    "regenerate_plan": handle_regenerate_plan,
    "split_task": handle_split_task,
    "complete_task_chunk": handle_complete_task_chunk,
}
