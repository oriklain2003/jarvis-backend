"""Service layer for task chunk operations (split tasks across days)."""

import logging
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.task import Task, TaskStatus
from app.models.task_chunk import ChunkStatus, TaskChunk

logger = logging.getLogger(__name__)


def create_chunks(
    db: Session,
    task_id: str,
    user_id: str,
    chunks_data: list[dict],
) -> list[TaskChunk]:
    """Create chunk records for a split task.

    Args:
        chunks_data: list of dicts with keys: scheduled_date, start_time,
            end_time, duration_minutes, google_event_id (optional).
    """
    total = len(chunks_data)
    chunks = []
    for i, data in enumerate(chunks_data):
        chunk = TaskChunk(
            task_id=task_id,
            user_id=user_id,
            chunk_index=i,
            total_chunks=total,
            scheduled_date=data["scheduled_date"],
            start_time=data.get("start_time"),
            end_time=data.get("end_time"),
            duration_minutes=data["duration_minutes"],
            google_event_id=data.get("google_event_id"),
            status=ChunkStatus.SCHEDULED,
        )
        db.add(chunk)
        chunks.append(chunk)
    db.commit()
    for c in chunks:
        db.refresh(c)
    return chunks


def get_chunks_for_task(db: Session, task_id: str) -> list[TaskChunk]:
    """Get all chunks for a task, ordered by chunk_index."""
    return list(
        db.scalars(
            select(TaskChunk)
            .where(TaskChunk.task_id == task_id)
            .order_by(TaskChunk.chunk_index)
        ).all()
    )


def complete_chunk(db: Session, chunk_id: str, user_id: str) -> TaskChunk | None:
    """Mark a chunk as COMPLETED."""
    chunk = db.scalars(
        select(TaskChunk).where(
            TaskChunk.id == chunk_id,
            TaskChunk.user_id == user_id,
        )
    ).first()
    if not chunk:
        return None
    chunk.status = ChunkStatus.COMPLETED
    chunk.completed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(chunk)
    return chunk


def skip_chunk(db: Session, chunk_id: str, user_id: str) -> TaskChunk | None:
    """Mark a chunk as SKIPPED."""
    chunk = db.scalars(
        select(TaskChunk).where(
            TaskChunk.id == chunk_id,
            TaskChunk.user_id == user_id,
        )
    ).first()
    if not chunk:
        return None
    chunk.status = ChunkStatus.SKIPPED
    db.commit()
    db.refresh(chunk)
    return chunk


def get_split_progress(db: Session, task_id: str) -> dict:
    """Get split progress for a single task."""
    chunks = get_chunks_for_task(db, task_id)
    if not chunks:
        return {}
    total = len(chunks)
    completed = sum(1 for c in chunks if c.status == ChunkStatus.COMPLETED)
    scheduled = sum(1 for c in chunks if c.status == ChunkStatus.SCHEDULED)
    skipped = sum(1 for c in chunks if c.status == ChunkStatus.SKIPPED)
    return {
        "total": total,
        "completed": completed,
        "scheduled": scheduled,
        "skipped": skipped,
    }


def get_split_progress_bulk(db: Session, task_ids: list[str]) -> dict[str, dict]:
    """Get split progress for multiple tasks in a single query.

    Returns a dict mapping task_id to progress dict. Only includes tasks
    that actually have chunks.
    """
    if not task_ids:
        return {}

    rows = db.execute(
        select(
            TaskChunk.task_id,
            TaskChunk.status,
            func.count().label("cnt"),
        )
        .where(TaskChunk.task_id.in_(task_ids))
        .group_by(TaskChunk.task_id, TaskChunk.status)
    ).all()

    # Aggregate per task_id
    progress: dict[str, dict] = {}
    for task_id, status, cnt in rows:
        if task_id not in progress:
            progress[task_id] = {
                "total": 0,
                "completed": 0,
                "scheduled": 0,
                "skipped": 0,
            }
        progress[task_id]["total"] += cnt
        if status == ChunkStatus.COMPLETED:
            progress[task_id]["completed"] = cnt
        elif status == ChunkStatus.SCHEDULED:
            progress[task_id]["scheduled"] = cnt
        elif status == ChunkStatus.SKIPPED:
            progress[task_id]["skipped"] = cnt

    return progress


def has_active_chunks(db: Session, task_id: str) -> bool:
    """Check if a task has any non-completed chunks (scheduled)."""
    count = db.scalar(
        select(func.count())
        .select_from(TaskChunk)
        .where(
            TaskChunk.task_id == task_id,
            TaskChunk.status == ChunkStatus.SCHEDULED,
        )
    )
    return (count or 0) > 0


def get_task_ids_with_chunks(db: Session, user_id: str) -> set[str]:
    """Get all task IDs that have any chunks (for filtering in planner)."""
    rows = db.scalars(
        select(TaskChunk.task_id)
        .where(TaskChunk.user_id == user_id)
        .distinct()
    ).all()
    return set(rows)


def auto_complete_parent_if_done(db: Session, task_id: str) -> bool:
    """If all non-skipped chunks are COMPLETED, set parent task to DONE.

    Returns True if the parent was auto-completed.
    """
    chunks = get_chunks_for_task(db, task_id)
    if not chunks:
        return False

    non_skipped = [c for c in chunks if c.status != ChunkStatus.SKIPPED]
    if not non_skipped:
        return False

    all_done = all(c.status == ChunkStatus.COMPLETED for c in non_skipped)
    if not all_done:
        return False

    task = db.scalars(select(Task).where(Task.id == task_id)).first()
    if not task or task.status == TaskStatus.DONE:
        return False

    task.status = TaskStatus.DONE
    task.completed_at = datetime.now(timezone.utc)
    db.commit()
    logger.info("Auto-completed parent task %s (all chunks done)", task_id)
    return True


def delete_chunks_for_task(
    db: Session,
    task_id: str,
    cal_service=None,
) -> int:
    """Delete all chunks for a task. Optionally delete linked calendar events.

    Returns number of chunks deleted.
    """
    chunks = get_chunks_for_task(db, task_id)
    if not chunks:
        return 0

    for chunk in chunks:
        if cal_service and chunk.google_event_id:
            try:
                cal_service.delete_event(chunk.google_event_id)
            except Exception as e:
                logger.warning(
                    "Failed to delete calendar event %s for chunk %s: %s",
                    chunk.google_event_id, chunk.id, e,
                )
        db.delete(chunk)

    db.commit()
    return len(chunks)
