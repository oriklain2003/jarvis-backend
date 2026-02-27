from datetime import date

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.habit import (
    HabitCompletionCreate,
    HabitCompletionResponse,
    HabitCreate,
    HabitResponse,
    HabitUpdate,
)
from app.services import habit_service
from app.websocket import manager


async def _broadcast(user_id: str, event_type: str, data: dict):
    await manager.broadcast_to_user(user_id, event_type, data)


router = APIRouter(prefix="/habits", tags=["habits"])


@router.get("", response_model=list[HabitResponse])
def list_habits(
    active_only: bool = True,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return habit_service.list_habits(db, user.id, active_only)


@router.get("/{habit_id}", response_model=HabitResponse)
def get_habit(habit_id: str, db: Session = Depends(get_db)):
    habit = habit_service.get_habit(db, habit_id)
    if habit is None:
        raise HTTPException(status_code=404, detail="Habit not found")
    return habit


@router.post("", response_model=HabitResponse, status_code=201)
def create_habit(
    body: HabitCreate,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    habit = habit_service.create_habit(db, user_id=user.id, **body.model_dump())
    background_tasks.add_task(
        _broadcast,
        user.id,
        "habit_created",
        {"id": habit.id, "name": habit.name},
    )
    return habit


@router.patch("/{habit_id}", response_model=HabitResponse)
def update_habit(
    habit_id: str,
    body: HabitUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    habit = habit_service.get_habit(db, habit_id)
    if habit is None:
        raise HTTPException(status_code=404, detail="Habit not found")
    updated = habit_service.update_habit(db, habit, **body.model_dump(exclude_unset=True))
    background_tasks.add_task(
        _broadcast,
        updated.user_id,
        "habit_updated",
        {"id": updated.id, "name": updated.name},
    )
    return updated


@router.delete("/{habit_id}", status_code=204)
def delete_habit(
    habit_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    habit = habit_service.get_habit(db, habit_id)
    if habit is None:
        raise HTTPException(status_code=404, detail="Habit not found")
    user_id = habit.user_id
    habit_service.delete_habit(db, habit)
    background_tasks.add_task(
        _broadcast,
        user_id,
        "habit_deleted",
        {"id": habit_id},
    )


@router.post(
    "/{habit_id}/completions",
    response_model=HabitCompletionResponse,
    status_code=201,
)
def log_completion(
    habit_id: str,
    body: HabitCompletionCreate,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    habit = habit_service.get_habit(db, habit_id)
    if habit is None:
        raise HTTPException(status_code=404, detail="Habit not found")
    completion = habit_service.log_completion(
        db,
        habit,
        user_id=user.id,
        completed_date=body.completed_date,
        count=body.count,
        notes=body.notes,
        source=body.source,
    )
    background_tasks.add_task(
        _broadcast,
        user.id,
        "habit_completion_logged",
        {
            "id": completion.id,
            "habit_id": habit_id,
            "completed_date": str(body.completed_date),
            "source": body.source,
        },
    )
    return completion


@router.get(
    "/{habit_id}/completions",
    response_model=list[HabitCompletionResponse],
)
def list_completions(
    habit_id: str,
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
):
    return habit_service.list_completions(db, habit_id, start_date, end_date)
