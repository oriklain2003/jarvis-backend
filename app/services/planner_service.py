import hashlib
import json
import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.planner import BlockType, DailyPlan, PlanStatus, ScheduleBlock
from app.models.task import Task, TaskStatus
from app.models.habit import Habit
from app.models.calendar import CalendarEventCache
from app.models.user import UserProfile
from app.config import settings

logger = logging.getLogger(__name__)


def compute_fingerprint(db: Session, user_id: str, plan_date: date) -> str:
    """Compute SHA-256 hash of tasks + habits + calendar + profile for staleness detection."""
    # Active tasks (not done, not deleted)
    tasks = db.scalars(
        select(Task).where(
            Task.user_id == user_id,
            Task.deleted_at.is_(None),
            Task.status != TaskStatus.DONE,
        ).order_by(Task.id)
    ).all()
    tasks_data = [
        f"{t.id}:{t.title}:{t.status.value}:{t.priority}:{t.due_date}:{t.estimated_minutes}"
        for t in tasks
    ]

    # Active habits
    habits = db.scalars(
        select(Habit).where(
            Habit.user_id == user_id,
            Habit.deleted_at.is_(None),
            Habit.is_active.is_(True),
        ).order_by(Habit.id)
    ).all()
    habits_data = [f"{h.id}:{h.name}:{h.frequency.value}:{h.target_count}" for h in habits]

    # Calendar events for the date
    day_start = datetime(plan_date.year, plan_date.month, plan_date.day, 0, 0, 0, tzinfo=timezone.utc)
    day_end = datetime(plan_date.year, plan_date.month, plan_date.day, 23, 59, 59, tzinfo=timezone.utc)
    events = db.scalars(
        select(CalendarEventCache).where(
            CalendarEventCache.user_id == user_id,
            CalendarEventCache.start_time >= day_start,
            CalendarEventCache.start_time <= day_end,
        ).order_by(CalendarEventCache.id)
    ).all()
    events_data = [f"{e.id}:{e.title}:{e.start_time}:{e.end_time}" for e in events]

    # User profile
    profile = db.scalars(
        select(UserProfile).where(UserProfile.user_id == user_id)
    ).first()
    profile_data = ""
    if profile:
        routines_repr = json.dumps(profile.routines or {}, sort_keys=True)
        profile_data = f"{profile.work_start_time}:{profile.work_end_time}:{profile.work_days}:{profile.wake_time}:{profile.sleep_time}:{routines_repr}"

    combined = "|".join(tasks_data + habits_data + events_data + [profile_data])
    return hashlib.sha256(combined.encode()).hexdigest()


def get_daily_plan(db: Session, user_id: str, plan_date: date) -> DailyPlan | None:
    """Get a single daily plan with blocks."""
    return db.scalars(
        select(DailyPlan).where(
            DailyPlan.user_id == user_id,
            DailyPlan.plan_date == plan_date,
        )
    ).first()


def delete_daily_plan(db: Session, user_id: str, plan_date: date) -> bool:
    """Delete the daily plan for a date (and its blocks via cascade). Returns True if deleted."""
    plan = get_daily_plan(db, user_id, plan_date)
    if plan is None:
        return False
    db.delete(plan)
    db.commit()
    return True


def get_plan_range(
    db: Session, user_id: str, start_date: date, days: int = 30
) -> list[DailyPlan]:
    """Get all daily plans in a date range."""
    end_date = start_date + timedelta(days=days)
    return list(db.scalars(
        select(DailyPlan).where(
            DailyPlan.user_id == user_id,
            DailyPlan.plan_date >= start_date,
            DailyPlan.plan_date < end_date,
        ).order_by(DailyPlan.plan_date)
    ).all())


def is_plan_stale(db: Session, user_id: str, plan_date: date) -> bool:
    """Check if a plan needs regeneration (fingerprint mismatch or too old)."""
    plan = get_daily_plan(db, user_id, plan_date)
    if not plan or plan.status != PlanStatus.READY:
        return True

    # Check age
    if plan.generated_at:
        now = datetime.now(timezone.utc)
        gen_at = plan.generated_at
        if gen_at.tzinfo is None:
            gen_at = gen_at.replace(tzinfo=timezone.utc)
        age_hours = (now - gen_at).total_seconds() / 3600
        if age_hours > settings.PLANNER_STALE_HOURS:
            return True

    # Check fingerprint
    current_fp = compute_fingerprint(db, user_id, plan_date)
    return plan.fingerprint != current_fp


def upsert_daily_plan(
    db: Session,
    user_id: str,
    plan_date: date,
    status: PlanStatus = PlanStatus.PENDING,
    fingerprint: str | None = None,
    summary: str | None = None,
    task_count: int = 0,
    habit_count: int = 0,
    event_count: int = 0,
    generated_at: datetime | None = None,
    generation_duration_ms: int | None = None,
    error_message: str | None = None,
) -> DailyPlan:
    """Create or update a daily plan."""
    plan = get_daily_plan(db, user_id, plan_date)
    if plan is None:
        plan = DailyPlan(user_id=user_id, plan_date=plan_date)
        db.add(plan)

    plan.status = status
    if fingerprint is not None:
        plan.fingerprint = fingerprint
    if summary is not None:
        plan.summary = summary
    plan.task_count = task_count
    plan.habit_count = habit_count
    plan.event_count = event_count
    if generated_at is not None:
        plan.generated_at = generated_at
    if generation_duration_ms is not None:
        plan.generation_duration_ms = generation_duration_ms
    if error_message is not None:
        plan.error_message = error_message

    db.commit()
    db.refresh(plan)
    return plan


def replace_blocks(
    db: Session, daily_plan_id: str, blocks: list[dict]
) -> list[ScheduleBlock]:
    """Delete existing blocks for a plan and insert new ones."""
    # Delete old blocks
    old_blocks = db.scalars(
        select(ScheduleBlock).where(ScheduleBlock.daily_plan_id == daily_plan_id)
    ).all()
    for block in old_blocks:
        db.delete(block)
    db.flush()

    # Insert new blocks
    new_blocks = []
    for i, block_data in enumerate(blocks):
        block = ScheduleBlock(
            daily_plan_id=daily_plan_id,
            user_id=block_data["user_id"],
            block_date=block_data["block_date"],
            block_type=block_data["block_type"],
            title=block_data["title"],
            description=block_data.get("description"),
            start_time=block_data["start_time"],
            end_time=block_data["end_time"],
            task_id=block_data.get("task_id"),
            habit_id=block_data.get("habit_id"),
            calendar_event_id=block_data.get("calendar_event_id"),
            routine_key=block_data.get("routine_key"),
            color=block_data.get("color"),
            position=block_data.get("position", i),
            is_locked=block_data.get("is_locked", False),
        )
        db.add(block)
        new_blocks.append(block)

    db.commit()
    for block in new_blocks:
        db.refresh(block)
    return new_blocks


def delete_blocks_for_calendar_event(
    db: Session, user_id: str, cache_event_id: str
) -> list[dict]:
    """Delete schedule blocks linked to a calendar event cache entry.

    Returns list of {"daily_plan_id": ..., "block_date": ...} for affected plans.
    """
    blocks = db.scalars(
        select(ScheduleBlock).where(
            ScheduleBlock.user_id == user_id,
            ScheduleBlock.calendar_event_id == cache_event_id,
        )
    ).all()

    affected = []
    for block in blocks:
        affected.append({
            "daily_plan_id": block.daily_plan_id,
            "block_date": block.block_date.isoformat(),
        })
        db.delete(block)

    if affected:
        db.flush()
        # Decrement event_count on affected plans
        affected_plan_ids = {a["daily_plan_id"] for a in affected}
        for plan_id in affected_plan_ids:
            plan = db.get(DailyPlan, plan_id)
            if plan:
                plan.event_count = max(0, plan.event_count - 1)
        db.commit()

    return affected


def update_block(
    db: Session, block_id: str, **kwargs
) -> ScheduleBlock | None:
    """Update a single schedule block."""
    block = db.get(ScheduleBlock, block_id)
    if not block:
        return None
    for key, value in kwargs.items():
        if value is not None:
            setattr(block, key, value)
    db.commit()
    db.refresh(block)
    return block
