"""Planner generation pipeline.

Generates daily schedules using a two-phase approach:
1. Deterministic phase: place fixed items (routines, calendar events, work hours)
2. AI phase: use Gemini to intelligently place tasks + habits into free slots

The orchestrator loops through days, checks staleness, and persists results.
"""

import json
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.calendar.service import CalendarService
from app.config import settings
from app.gemini.client import get_client, MODEL_NAME
from app.models.habit import Habit, HabitFrequency
from app.models.planner import BlockType, DailyPlan, PlanStatus
from app.models.task import Task, TaskStatus
from app.models.user import UserPreference, UserProfile
from app.services import planner_service, task_chunk_service, user_service

_DEFAULT_TZ = ZoneInfo("Asia/Jerusalem")

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_hhmm(t: str) -> tuple[int, int]:
    """Parse 'HH:MM' string to (hour, minute) tuple."""
    parts = t.strip().split(":")
    return int(parts[0]), int(parts[1])


def _hhmm_to_minutes(t: str) -> int:
    """Convert 'HH:MM' string to total minutes since midnight."""
    h, m = _parse_hhmm(t)
    return h * 60 + m


def _minutes_to_hhmm(m: int) -> str:
    """Convert minutes since midnight back to 'HH:MM' string."""
    m = m % (24 * 60)  # wrap around midnight
    return f"{m // 60:02d}:{m % 60:02d}"


def _build_month_context(
    db: Session, user_id: str, start_date: date, num_days: int, current_date: date
) -> str:
    """Build a compact one-line-per-day summary of existing plans for context.

    Queries DailyPlan summaries for the date range, excluding the current_date
    being planned. Returns a text block like:
        2026-02-28 (Fri): 3 tasks, 1 habits, 2 events
        2026-03-01 (Sat): 1 tasks, 0 habits, 0 events
    """
    plans = planner_service.get_plan_range(db, user_id, start_date, num_days)
    lines = []
    for plan in plans:
        if plan.plan_date == current_date:
            continue
        if plan.status.value not in ("ready", "generating"):
            continue
        day_label = plan.plan_date.strftime("%Y-%m-%d (%a)")
        summary = plan.summary or f"{plan.task_count} tasks, {plan.habit_count} habits, {plan.event_count} events"
        lines.append(f"{day_label}: {summary}")
    return "\n".join(lines) if lines else ""


# ---------------------------------------------------------------------------
# Deterministic placement
# ---------------------------------------------------------------------------


def _place_routines(profile: UserProfile, plan_date: date, calendar_blocks: list[dict] | None = None) -> list[dict]:
    """Generate routine blocks from user profile.

    Creates blocks for wake-up, morning routine, lunch, evening routine,
    and sleep marker based on the user's configured times and routines.
    """
    blocks: list[dict] = []
    wake_minutes = _hhmm_to_minutes(profile.wake_time)
    sleep_minutes = _hhmm_to_minutes(profile.sleep_time)

    # Parse routines JSON if present
    routines_data: dict = {}
    if profile.routines:
        if isinstance(profile.routines, str):
            try:
                routines_data = json.loads(profile.routines)
            except (json.JSONDecodeError, TypeError):
                routines_data = {}
        elif isinstance(profile.routines, dict):
            routines_data = profile.routines

    # Wake block: wake_time to wake_time + 15 min
    blocks.append({
        "block_type": BlockType.ROUTINE,
        "title": "Wake Up",
        "description": None,
        "start_time": profile.wake_time,
        "end_time": _minutes_to_hhmm(wake_minutes + 15),
        "routine_key": "wake",
        "color": "slate",
        "is_locked": True,
    })

    # Morning routine: if profile.routines has "morning" key
    if routines_data.get("morning"):
        blocks.append({
            "block_type": BlockType.ROUTINE,
            "title": "Morning Routine",
            "description": routines_data["morning"] if isinstance(routines_data["morning"], str) else json.dumps(routines_data["morning"]),
            "start_time": _minutes_to_hhmm(wake_minutes + 15),
            "end_time": _minutes_to_hhmm(wake_minutes + 45),
            "routine_key": "morning_routine",
            "color": "slate",
            "is_locked": True,
        })

    # Lunch: 12:00 to 12:30
    blocks.append({
        "block_type": BlockType.ROUTINE,
        "title": "Lunch Break",
        "description": None,
        "start_time": "12:00",
        "end_time": "12:30",
        "routine_key": "lunch",
        "color": "slate",
        "is_locked": True,
    })

    # Evening routine: if profile.routines has "evening" key
    if routines_data.get("evening"):
        blocks.append({
            "block_type": BlockType.ROUTINE,
            "title": "Evening Routine",
            "description": routines_data["evening"] if isinstance(routines_data["evening"], str) else json.dumps(routines_data["evening"]),
            "start_time": _minutes_to_hhmm(sleep_minutes - 45),
            "end_time": _minutes_to_hhmm(sleep_minutes - 15),
            "routine_key": "evening_routine",
            "color": "slate",
            "is_locked": True,
        })

    # Sleep block: sleep_time marker
    blocks.append({
        "block_type": BlockType.ROUTINE,
        "title": "Sleep",
        "description": None,
        "start_time": profile.sleep_time,
        "end_time": profile.sleep_time,
        "routine_key": "sleep",
        "color": "slate",
        "is_locked": True,
    })

    # Shift or remove evening routine and sleep if they conflict with calendar events
    if calendar_blocks:
        evening_conflict = False
        latest_cal_end = 0  # Track the latest calendar event end (in minutes)
        for cal_block in calendar_blocks:
            cal_start = _hhmm_to_minutes(cal_block["start_time"])
            cal_end = _hhmm_to_minutes(cal_block["end_time"])
            # Handle cross-midnight calendar blocks: treat end as midnight
            if cal_end <= cal_start:
                cal_end = 24 * 60

            for routine_block in blocks:
                if routine_block.get("routine_key") != "evening_routine":
                    continue
                r_start = _hhmm_to_minutes(routine_block["start_time"])
                r_end = _hhmm_to_minutes(routine_block["end_time"])
                # Check if calendar event overlaps with evening routine
                if cal_start < r_end and cal_end > r_start:
                    evening_conflict = True
                    if cal_end > latest_cal_end:
                        latest_cal_end = cal_end
                    duration = r_end - r_start
                    new_start = cal_end
                    new_end = new_start + duration
                    if new_end <= 24 * 60:
                        # Shift to after the event
                        routine_block["start_time"] = _minutes_to_hhmm(new_start)
                        routine_block["end_time"] = _minutes_to_hhmm(new_end)
                        logger.info(
                            "Shifted Evening Routine to %s-%s due to calendar conflict",
                            routine_block["start_time"], routine_block["end_time"],
                        )
                    else:
                        # Can't fit after the event — remove the evening routine
                        routine_block["_remove"] = True
                        logger.info(
                            "Removed Evening Routine — no room after calendar event ending at %s",
                            _minutes_to_hhmm(cal_end),
                        )

        # Remove blocks marked for removal
        blocks = [b for b in blocks if not b.get("_remove")]

        # Shift sleep marker: if evening routine was removed or shifted
        if evening_conflict:
            sleep_block = next(
                (b for b in blocks if b.get("routine_key") == "sleep"), None
            )
            evening_block = next(
                (b for b in blocks if b.get("routine_key") == "evening_routine"), None
            )
            if sleep_block:
                if evening_block:
                    # Sleep follows the shifted evening routine
                    new_sleep_time = evening_block["end_time"]
                else:
                    # Evening routine was removed — sleep goes after the calendar event
                    new_sleep_time = _minutes_to_hhmm(latest_cal_end)
                sleep_block["start_time"] = new_sleep_time
                sleep_block["end_time"] = new_sleep_time
                logger.info("Shifted Sleep marker to %s", new_sleep_time)

    return blocks


def _get_user_tz(db: Session, user_id: str) -> ZoneInfo:
    """Return the user's timezone as ZoneInfo, defaulting to Asia/Jerusalem."""
    prefs = db.scalars(
        select(UserPreference).where(UserPreference.user_id == user_id)
    ).first()
    tz_name = prefs.timezone if prefs and prefs.timezone and prefs.timezone != "UTC" else "Asia/Jerusalem"
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return _DEFAULT_TZ


def _place_calendar_events(
    db: Session, user_id: str, plan_date: date
) -> list[dict]:
    """Fetch cached calendar events for the day and convert to blocks."""
    cal_service = CalendarService(db, user_id)
    user_tz = _get_user_tz(db, user_id)

    # Query boundaries in the user's local timezone so we get the right day
    day_start = datetime(
        plan_date.year, plan_date.month, plan_date.day,
        0, 0, 0, tzinfo=user_tz,
    )
    day_end = datetime(
        plan_date.year, plan_date.month, plan_date.day,
        23, 59, 59, tzinfo=user_tz,
    )

    events = cal_service.get_cached_events(day_start, day_end)
    blocks: list[dict] = []

    for event in events:
        # Skip all-day events
        if event.is_all_day:
            continue

        # Convert to user's local timezone before extracting HH:MM
        local_start = event.start_time.astimezone(user_tz)
        local_end = event.end_time.astimezone(user_tz)

        start_hhmm = local_start.strftime("%H:%M")
        end_hhmm = local_end.strftime("%H:%M")

        blocks.append({
            "block_type": BlockType.CALENDAR,
            "title": event.title or "Calendar Event",
            "description": None,
            "start_time": start_hhmm,
            "end_time": end_hhmm,
            "calendar_event_id": str(event.id),
            "color": "blue",
            "is_locked": True,
        })

    return blocks


def _place_work_hours(profile: UserProfile, plan_date: date) -> list[dict]:
    """Create a work block if the plan_date is a configured work day."""
    # Parse comma-separated work day indices (0=Mon)
    work_day_indices: set[int] = set()
    if profile.work_days:
        for part in profile.work_days.split(","):
            part = part.strip()
            if part.isdigit():
                work_day_indices.add(int(part))

    if plan_date.weekday() not in work_day_indices:
        return []

    return [{
        "block_type": BlockType.WORK,
        "title": "Work",
        "description": None,
        "start_time": profile.work_start_time,
        "end_time": profile.work_end_time,
        "routine_key": "work",
        "color": "violet",
        "is_locked": True,
    }]


def _compute_free_slots(
    placed_blocks: list[dict], wake_time: str, sleep_time: str
) -> list[dict]:
    """Find gaps >= 15 minutes between placed blocks within wake-sleep window.

    Walks from wake_time to sleep_time, treating each placed block as an
    occupied interval, and returns free slot dicts for every unoccupied gap.
    """
    wake_min = _hhmm_to_minutes(wake_time)
    sleep_min = _hhmm_to_minutes(sleep_time)

    # Build sorted list of occupied intervals (start_min, end_min)
    occupied: list[tuple[int, int]] = []
    for block in placed_blocks:
        s = _hhmm_to_minutes(block["start_time"])
        e = _hhmm_to_minutes(block["end_time"])
        # Skip zero-duration markers (e.g., sleep marker)
        if s == e:
            continue
        # Clamp to wake-sleep window
        s = max(s, wake_min)
        e = min(e, sleep_min)
        if s < e:
            occupied.append((s, e))

    # Sort by start then by end
    occupied.sort()

    # Merge overlapping intervals
    merged: list[tuple[int, int]] = []
    for start, end in occupied:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))

    # Walk and find gaps
    free_slots: list[dict] = []
    cursor = wake_min

    for occ_start, occ_end in merged:
        if occ_start > cursor:
            gap = occ_start - cursor
            if gap >= 15:
                free_slots.append({
                    "block_type": BlockType.FREE,
                    "title": "Free",
                    "start_time": _minutes_to_hhmm(cursor),
                    "end_time": _minutes_to_hhmm(occ_start),
                    "color": "transparent",
                })
        cursor = max(cursor, occ_end)

    # Trailing gap
    if sleep_min > cursor:
        gap = sleep_min - cursor
        if gap >= 15:
            free_slots.append({
                "block_type": BlockType.FREE,
                "title": "Free",
                "start_time": _minutes_to_hhmm(cursor),
                "end_time": _minutes_to_hhmm(sleep_min),
                "color": "transparent",
            })

    return free_slots


# ---------------------------------------------------------------------------
# Data fetching for AI phase
# ---------------------------------------------------------------------------


def _get_pending_tasks(
    db: Session, user_id: str, plan_date: date
) -> list[Task]:
    """Get tasks that are not done, not deleted, and due on or before plan_date (or no due date)."""
    return list(
        db.scalars(
            select(Task)
            .where(
                Task.user_id == user_id,
                Task.deleted_at.is_(None),
                Task.status != TaskStatus.DONE,
                or_(
                    Task.due_date <= plan_date,
                    Task.due_date.is_(None),
                ),
            )
            .order_by(Task.priority.desc(), Task.position.asc())
        ).all()
    )


def _filter_habits_for_date(
    db: Session, user_id: str, plan_date: date
) -> list[Habit]:
    """Get active habits that apply to the given date based on frequency rules."""
    all_habits = list(
        db.scalars(
            select(Habit).where(
                Habit.user_id == user_id,
                Habit.deleted_at.is_(None),
                Habit.is_active.is_(True),
            )
        ).all()
    )

    weekday = plan_date.weekday()  # 0=Monday
    filtered: list[Habit] = []

    for habit in all_habits:
        if habit.frequency == HabitFrequency.DAILY:
            filtered.append(habit)
        elif habit.frequency == HabitFrequency.WEEKDAYS:
            if weekday < 5:
                filtered.append(habit)
        elif habit.frequency == HabitFrequency.WEEKLY:
            if weekday == 0:  # Monday
                filtered.append(habit)
        elif habit.frequency == HabitFrequency.CUSTOM:
            # Custom frequency: always include, let AI decide placement
            filtered.append(habit)

    return filtered


# ---------------------------------------------------------------------------
# AI phase
# ---------------------------------------------------------------------------


def _gemini_place_flexible_items(
    free_slots: list[dict],
    tasks: list[Task],
    habits: list[Habit],
    profile: UserProfile,
    month_context: str | None = None,
) -> list[dict]:
    """Use Gemini to intelligently place tasks and habits into free slots.

    Makes a single Gemini generate_content call with a structured prompt
    describing available free slots, pending tasks, and active habits.
    Returns a list of block dicts with appropriate types and colors.
    """
    if not free_slots or (not tasks and not habits):
        return []

    # Build free slots description
    slots_desc = []
    for slot in free_slots:
        slots_desc.append({
            "start": slot["start_time"],
            "end": slot["end_time"],
            "duration_minutes": _hhmm_to_minutes(slot["end_time"]) - _hhmm_to_minutes(slot["start_time"]),
        })

    # Build tasks description
    tasks_desc = []
    for t in tasks:
        tasks_desc.append({
            "id": t.id,
            "title": t.title,
            "priority": t.priority,
            "estimated_minutes": t.estimated_minutes or 30,
            "due_date": str(t.due_date) if t.due_date else None,
            "status": t.status.value,
        })

    # Build habits description
    habits_desc = []
    for h in habits:
        entry = {
            "id": h.id,
            "name": h.name,
            "frequency": h.frequency.value,
        }
        if h.description:
            entry["description"] = h.description
        habits_desc.append(entry)

    # Build user context lines from profile + routines
    user_context_lines = [
        f"- Work hours: {profile.work_start_time} to {profile.work_end_time}",
        f"- Wake time: {profile.wake_time}, Sleep time: {profile.sleep_time}",
    ]

    # Parse routines JSON for additional preferences
    routines_data: dict = {}
    if profile.routines:
        if isinstance(profile.routines, str):
            try:
                routines_data = json.loads(profile.routines)
            except (json.JSONDecodeError, TypeError):
                routines_data = {}
        elif isinstance(profile.routines, dict):
            routines_data = profile.routines

    if routines_data.get("morning"):
        morning_text = routines_data["morning"] if isinstance(routines_data["morning"], str) else json.dumps(routines_data["morning"])
        user_context_lines.append(f"- Morning routine: {morning_text}")
    if routines_data.get("evening"):
        evening_text = routines_data["evening"] if isinstance(routines_data["evening"], str) else json.dumps(routines_data["evening"])
        user_context_lines.append(f"- Evening routine: {evening_text}")
    if routines_data.get("goals"):
        goals_text = routines_data["goals"] if isinstance(routines_data["goals"], str) else json.dumps(routines_data["goals"])
        user_context_lines.append(f"- Daily goals: {goals_text}")
    if routines_data.get("notes"):
        notes_text = routines_data["notes"] if isinstance(routines_data["notes"], str) else json.dumps(routines_data["notes"])
        user_context_lines.append(f"- Scheduling preferences: {notes_text}")

    user_context = "\n".join(user_context_lines)

    # Optional month context section
    month_context_section = ""
    if month_context:
        month_context_section = f"""
## Other Days This Month (context only — do NOT schedule items for other days)
{month_context}
"""

    prompt = f"""You are an intelligent schedule planner. Place the following tasks and habits into the available free time slots.

## Available Free Slots
{json.dumps(slots_desc, indent=2)}

## Pending Tasks (ordered by priority, highest first)
{json.dumps(tasks_desc, indent=2)}

## Active Habits for Today
{json.dumps(habits_desc, indent=2)}

## User Context
{user_context}
{month_context_section}
## Rules
1. High priority tasks (priority 4-5) should be scheduled first, ideally during peak energy hours (morning or early work hours).
2. Tasks with sooner due dates should be scheduled earlier in the day.
3. Habits should be 15-30 minutes each.
4. Tasks default to 30 minutes if no estimated_minutes is given (but use the provided estimate when available).
5. Do NOT overfill the schedule. Leave some free time for breaks and flexibility.
6. Place health/exercise habits in the morning when possible.
7. Place work-related tasks during work hours ({profile.work_start_time}-{profile.work_end_time}). Follow any scheduling preferences noted above.
8. Each item must fit entirely within a single free slot. Do not split items across slots.
9. Do not exceed the duration of any free slot.
10. It is fine to leave some tasks or habits unscheduled if there is not enough free time.

## Response Format
Return ONLY a valid JSON array of placements. No markdown, no code fences, no explanation. Each element:
{{"item_type": "task" or "habit", "item_id": "<id>", "title": "<title>", "start_time": "HH:MM", "end_time": "HH:MM"}}

If nothing can be placed, return an empty array: []
"""

    try:
        client = get_client()
        response = client.models.generate_content(model=MODEL_NAME, contents=prompt)

        if not response.text:
            logger.warning("Gemini returned empty response for planner placement")
            return []

        # Extract JSON from response (handle potential markdown wrapping)
        text = response.text.strip()
        # Remove markdown code fences if present
        if text.startswith("```"):
            # Strip opening fence (possibly with language tag)
            text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
            text = re.sub(r"\n?```$", "", text)
            text = text.strip()

        placements = json.loads(text)

        if not isinstance(placements, list):
            logger.warning("Gemini returned non-list response: %s", type(placements))
            return []

        # Build valid task/habit ID sets for validation
        valid_task_ids = {t.id for t in tasks}
        valid_habit_ids = {h.id for h in habits}

        # Convert placements to block dicts
        blocks: list[dict] = []
        for placement in placements:
            item_type = placement.get("item_type")
            item_id = placement.get("item_id")
            title = placement.get("title", "")
            start_time = placement.get("start_time")
            end_time = placement.get("end_time")

            # Validate required fields
            if not all([item_type, item_id, start_time, end_time]):
                logger.debug("Skipping invalid placement: %s", placement)
                continue

            # Validate time format
            try:
                _parse_hhmm(start_time)
                _parse_hhmm(end_time)
            except (ValueError, IndexError):
                logger.debug("Skipping placement with invalid time: %s", placement)
                continue

            # Validate that the item fits within a free slot
            start_min = _hhmm_to_minutes(start_time)
            end_min = _hhmm_to_minutes(end_time)
            if end_min <= start_min:
                logger.debug("Skipping placement with end <= start: %s", placement)
                continue

            if item_type == "task":
                if item_id not in valid_task_ids:
                    logger.debug("Skipping placement with unknown task_id: %s", item_id)
                    continue
                blocks.append({
                    "block_type": BlockType.TASK,
                    "title": title,
                    "description": None,
                    "start_time": start_time,
                    "end_time": end_time,
                    "task_id": item_id,
                    "color": "amber",
                    "is_locked": False,
                })
            elif item_type == "habit":
                if item_id not in valid_habit_ids:
                    logger.debug("Skipping placement with unknown habit_id: %s", item_id)
                    continue
                blocks.append({
                    "block_type": BlockType.HABIT,
                    "title": title,
                    "description": None,
                    "start_time": start_time,
                    "end_time": end_time,
                    "habit_id": item_id,
                    "color": "green",
                    "is_locked": False,
                })
            else:
                logger.debug("Skipping placement with unknown item_type: %s", item_type)

        logger.info(
            "Gemini placed %d items (%d tasks, %d habits) from %d placements returned",
            len(blocks),
            sum(1 for b in blocks if b["block_type"] == BlockType.TASK),
            sum(1 for b in blocks if b["block_type"] == BlockType.HABIT),
            len(placements),
        )
        return blocks

    except json.JSONDecodeError as exc:
        logger.error("Failed to parse Gemini planner response as JSON: %s", exc)
        return []
    except Exception as exc:
        logger.error("Gemini planner placement failed: %s", exc, exc_info=True)
        return []


# ---------------------------------------------------------------------------
# Default profile for users without one
# ---------------------------------------------------------------------------


def _get_profile_or_default(db: Session, user_id: str) -> UserProfile:
    """Load user profile or return a synthetic default profile."""
    profile = user_service.get_profile(db, user_id)
    if profile is not None:
        return profile

    # Create a transient default profile (not persisted)
    default = UserProfile(
        user_id=user_id,
        work_start_time="09:00",
        work_end_time="18:00",
        work_days="0,1,2,3,4",
        wake_time="07:00",
        sleep_time="23:00",
        routines=None,
    )
    return default


# ---------------------------------------------------------------------------
# Single-day orchestrator
# ---------------------------------------------------------------------------


def generate_plan_for_date(
    db: Session,
    user_id: str,
    plan_date: date,
    force: bool = False,
    skip_ai: bool = False,
    _scheduled_task_ids: set[str] | None = None,
    month_context: str | None = None,
) -> DailyPlan:
    """Generate (or regenerate) a daily plan for a single date.

    Args:
        _scheduled_task_ids: Task IDs already scheduled on previous days
            (used by multi-day orchestrator to prevent cross-day duplicates).
            Mutated in-place — newly scheduled task IDs are added after generation.

    Steps:
    1. Check staleness (skip if not stale and not force)
    2. Mark plan as "generating"
    3. Load user profile
    4. Deterministic phase: routines + calendar + work hours
    5. Compute free slots
    6. Get pending tasks (excluding already-scheduled) and filtered habits
    7. AI phase: Gemini placement (unless skip_ai is True)
    8. Merge all blocks, sort by start_time
    9. Compute fingerprint
    10. Persist with status=ready
    11. Return the plan
    """
    start_ts = time.time()

    # 1. Staleness check
    if not force and not planner_service.is_plan_stale(db, user_id, plan_date):
        existing = planner_service.get_daily_plan(db, user_id, plan_date)
        if existing:
            logger.debug(
                "Plan for user=%s date=%s is fresh, skipping generation",
                user_id, plan_date,
            )
            return existing

    # 2. Mark as generating
    plan = planner_service.upsert_daily_plan(
        db, user_id, plan_date, status=PlanStatus.GENERATING,
    )

    try:
        # 3. Load profile
        profile = _get_profile_or_default(db, user_id)

        # 4. Deterministic phase (calendar first so routines can shift around them)
        calendar_blocks = _place_calendar_events(db, user_id, plan_date)
        routine_blocks = _place_routines(profile, plan_date, calendar_blocks=calendar_blocks)
        work_blocks = _place_work_hours(profile, plan_date)

        placed_blocks = routine_blocks + calendar_blocks + work_blocks

        # 5. Compute free slots
        free_slots = _compute_free_slots(
            placed_blocks, profile.wake_time, profile.sleep_time,
        )

        # 6. Get pending tasks (excluding already-scheduled and split tasks)
        tasks = _get_pending_tasks(db, user_id, plan_date)
        if _scheduled_task_ids:
            tasks = [t for t in tasks if t.id not in _scheduled_task_ids]
        # Filter out tasks that have active chunks (they appear as calendar events instead)
        split_task_ids = task_chunk_service.get_task_ids_with_chunks(db, user_id)
        if split_task_ids:
            tasks = [t for t in tasks if t.id not in split_task_ids]
        habits = _filter_habits_for_date(db, user_id, plan_date)

        # 6b. Deduplicate: remove habits that already have a matching calendar event
        # This prevents the AI from scheduling e.g. a "work out" habit block
        # when there's already a "Work out" calendar event on the same day.
        if calendar_blocks and habits:
            cal_titles_norm = [
                b["title"].lower().strip() for b in calendar_blocks if b.get("title")
            ]
            def _habit_covered_by_event(habit_name: str) -> bool:
                name = habit_name.lower().strip()
                for cal_title in cal_titles_norm:
                    if name == cal_title or name in cal_title or cal_title in name:
                        return True
                return False
            habits = [h for h in habits if not _habit_covered_by_event(h.name)]

        # 7. AI phase
        ai_blocks: list[dict] = []
        if not skip_ai:
            ai_blocks = _gemini_place_flexible_items(
                free_slots, tasks, habits, profile,
                month_context=month_context,
            )

        # Track which tasks were scheduled on this day (for cross-day dedup)
        if _scheduled_task_ids is not None:
            for block in ai_blocks:
                if block.get("task_id"):
                    _scheduled_task_ids.add(block["task_id"])

        # 8. Merge all blocks and sort by start_time
        all_blocks = placed_blocks + ai_blocks
        all_blocks.sort(key=lambda b: _hhmm_to_minutes(b["start_time"]))

        # Add user_id and block_date to each block dict for persistence
        for block in all_blocks:
            block["user_id"] = user_id
            block["block_date"] = plan_date

        # Count items by type
        task_count = sum(1 for b in all_blocks if b.get("block_type") == BlockType.TASK)
        habit_count = sum(1 for b in all_blocks if b.get("block_type") == BlockType.HABIT)
        event_count = sum(1 for b in all_blocks if b.get("block_type") == BlockType.CALENDAR)

        # 9. Compute fingerprint
        fingerprint = planner_service.compute_fingerprint(db, user_id, plan_date)

        # 10. Persist
        elapsed_ms = int((time.time() - start_ts) * 1000)
        now = datetime.now(timezone.utc)

        plan = planner_service.upsert_daily_plan(
            db,
            user_id,
            plan_date,
            status=PlanStatus.READY,
            fingerprint=fingerprint,
            summary=f"{task_count} tasks, {habit_count} habits, {event_count} events",
            task_count=task_count,
            habit_count=habit_count,
            event_count=event_count,
            generated_at=now,
            generation_duration_ms=elapsed_ms,
            error_message=None,
        )

        planner_service.replace_blocks(db, plan.id, all_blocks)

        logger.info(
            "Generated plan for user=%s date=%s in %dms: %d blocks (%d tasks, %d habits, %d events)",
            user_id, plan_date, elapsed_ms, len(all_blocks),
            task_count, habit_count, event_count,
        )

        # 11. Return
        return plan

    except Exception as exc:
        # 12. On error: mark failed
        elapsed_ms = int((time.time() - start_ts) * 1000)
        error_msg = f"{type(exc).__name__}: {exc}"
        logger.error(
            "Plan generation failed for user=%s date=%s: %s",
            user_id, plan_date, error_msg, exc_info=True,
        )
        plan = planner_service.upsert_daily_plan(
            db,
            user_id,
            plan_date,
            status=PlanStatus.FAILED,
            generation_duration_ms=elapsed_ms,
            error_message=error_msg,
        )
        return plan


# ---------------------------------------------------------------------------
# Multi-day orchestrator
# ---------------------------------------------------------------------------


def generate_plan_for_user(
    db: Session,
    user_id: str,
    start_date: date | None = None,
    num_days: int = 30,
    force: bool = False,
) -> list[DailyPlan]:
    """Generate plans for a user across multiple days.

    The first PLANNER_DETAILED_DAYS days get full AI-powered generation.
    Remaining days get lightweight deterministic-only generation (no AI call)
    to reduce latency and API costs. Users can trigger full generation for
    any individual day on demand.

    Args:
        db: Database session.
        user_id: The user to generate plans for.
        start_date: First day to plan. Defaults to today.
        num_days: Total number of days to generate. Defaults to 30.
        force: If True, regenerate even if plans are fresh.

    Returns:
        List of DailyPlan objects for the requested date range.
    """
    if start_date is None:
        start_date = date.today()

    detailed_days = getattr(settings, "PLANNER_DETAILED_DAYS", 3)
    plans: list[DailyPlan] = []

    # Track tasks scheduled across days to prevent the same task from
    # appearing on multiple days.  The set is passed by reference and
    # mutated by each generate_plan_for_date call.
    scheduled_task_ids: set[str] = set()

    for offset in range(num_days):
        current_date = start_date + timedelta(days=offset)
        use_ai = offset < detailed_days

        logger.info(
            "Generating plan day %d/%d: user=%s date=%s ai=%s scheduled_so_far=%d",
            offset + 1, num_days, user_id, current_date, use_ai,
            len(scheduled_task_ids),
        )

        # Build month context for AI days
        month_ctx = None
        if use_ai:
            month_ctx = _build_month_context(db, user_id, start_date, num_days, current_date)

        plan = generate_plan_for_date(
            db,
            user_id,
            current_date,
            force=force,
            skip_ai=not use_ai,
            _scheduled_task_ids=scheduled_task_ids,
            month_context=month_ctx,
        )
        plans.append(plan)

    logger.info(
        "Completed plan generation for user=%s: %d days (%d detailed, %d lightweight)",
        user_id, num_days, min(detailed_days, num_days),
        max(0, num_days - detailed_days),
    )

    return plans
