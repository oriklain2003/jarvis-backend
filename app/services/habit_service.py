from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.habit import Habit, HabitCompletion, HabitFrequency


def list_habits(db: Session, user_id: str, active_only: bool = True) -> list[Habit]:
    stmt = select(Habit).where(Habit.user_id == user_id, Habit.deleted_at.is_(None))
    if active_only:
        stmt = stmt.where(Habit.is_active.is_(True))
    stmt = stmt.order_by(Habit.created_at)
    return list(db.scalars(stmt).all())


def get_habit(db: Session, habit_id: str) -> Habit | None:
    habit = db.get(Habit, habit_id)
    if habit is None or habit.deleted_at is not None:
        return None
    return habit


def create_habit(
    db: Session,
    user_id: str,
    name: str,
    description: str | None = None,
    frequency: HabitFrequency = HabitFrequency.DAILY,
    target_count: int = 1,
    color: str | None = None,
    icon: str | None = None,
) -> Habit:
    habit = Habit(
        user_id=user_id,
        name=name,
        description=description,
        frequency=frequency,
        target_count=target_count,
        color=color,
        icon=icon,
    )
    db.add(habit)
    db.commit()
    db.refresh(habit)
    return habit


def update_habit(db: Session, habit: Habit, **kwargs) -> Habit:
    for field, value in kwargs.items():
        setattr(habit, field, value)
    db.commit()
    db.refresh(habit)
    return habit


def delete_habit(db: Session, habit: Habit) -> None:
    habit.deleted_at = datetime.now(timezone.utc)
    db.commit()


def log_completion(
    db: Session,
    habit: Habit,
    user_id: str,
    completed_date: date,
    count: int = 1,
    notes: str | None = None,
    source: str = "dashboard",
) -> HabitCompletion:
    # Upsert: find existing completion for this habit+date
    existing = db.scalars(
        select(HabitCompletion).where(
            HabitCompletion.habit_id == habit.id,
            HabitCompletion.completed_date == completed_date,
        )
    ).first()

    if existing:
        existing.count += count
        if notes:
            existing.notes = notes
        existing.source = source
        completion = existing
    else:
        completion = HabitCompletion(
            habit_id=habit.id,
            user_id=user_id,
            completed_date=completed_date,
            count=count,
            notes=notes,
            source=source,
        )
        db.add(completion)

    recompute_streaks(db, habit)
    db.commit()
    db.refresh(completion)
    return completion


def list_completions(
    db: Session,
    habit_id: str,
    start_date: date | None = None,
    end_date: date | None = None,
) -> list[HabitCompletion]:
    stmt = select(HabitCompletion).where(HabitCompletion.habit_id == habit_id)
    if start_date:
        stmt = stmt.where(HabitCompletion.completed_date >= start_date)
    if end_date:
        stmt = stmt.where(HabitCompletion.completed_date <= end_date)
    stmt = stmt.order_by(HabitCompletion.completed_date.desc())
    return list(db.scalars(stmt).all())


def recompute_streaks(db: Session, habit: Habit) -> None:
    completions = db.scalars(
        select(HabitCompletion)
        .where(HabitCompletion.habit_id == habit.id)
        .order_by(HabitCompletion.completed_date.desc())
    ).all()

    if not completions:
        habit.current_streak = 0
        habit.longest_streak = 0
        return

    dates = sorted({c.completed_date for c in completions}, reverse=True)

    # Current streak: count consecutive days from today backward
    today = date.today()
    current_streak = 0
    check_date = today
    for d in dates:
        if d > today:
            continue
        if d == check_date:
            current_streak += 1
            check_date -= timedelta(days=1)
        elif d < check_date:
            break

    # Longest streak: scan all dates
    sorted_asc = sorted(dates)
    longest = 1
    streak = 1
    for i in range(1, len(sorted_asc)):
        if sorted_asc[i] - sorted_asc[i - 1] == timedelta(days=1):
            streak += 1
            longest = max(longest, streak)
        else:
            streak = 1

    habit.current_streak = current_streak
    habit.longest_streak = max(longest, habit.longest_streak)
