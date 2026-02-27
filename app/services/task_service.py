from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.task import Task, TaskStatus


def list_tasks(db: Session, user_id: str, status: TaskStatus | None = None) -> list[Task]:
    stmt = select(Task).where(Task.user_id == user_id, Task.deleted_at.is_(None))
    if status is not None:
        stmt = stmt.where(Task.status == status)
    stmt = stmt.order_by(Task.position, Task.created_at)
    return list(db.scalars(stmt).all())


def get_task(db: Session, task_id: str) -> Task | None:
    task = db.get(Task, task_id)
    if task is None or task.deleted_at is not None:
        return None
    return task


def create_task(
    db: Session,
    user_id: str,
    title: str,
    description: str | None = None,
    status: TaskStatus = TaskStatus.TODO,
    priority: int = 0,
    due_date: date | None = None,
    position: int = 0,
    estimated_minutes: int | None = None,
) -> Task:
    task = Task(
        user_id=user_id,
        title=title,
        description=description,
        status=status,
        priority=priority,
        due_date=due_date,
        position=position,
        estimated_minutes=estimated_minutes,
    )
    if status == TaskStatus.DONE:
        task.completed_at = datetime.now(timezone.utc)
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def update_task(db: Session, task: Task, **kwargs) -> Task:
    for field, value in kwargs.items():
        setattr(task, field, value)
    # Auto-set completed_at when status transitions
    if "status" in kwargs:
        if kwargs["status"] == TaskStatus.DONE and task.completed_at is None:
            task.completed_at = datetime.now(timezone.utc)
        elif kwargs["status"] != TaskStatus.DONE:
            task.completed_at = None
    db.commit()
    db.refresh(task)
    return task


def delete_task(db: Session, task: Task) -> None:
    task.deleted_at = datetime.now(timezone.utc)
    db.commit()
