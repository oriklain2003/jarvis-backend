from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.task import TaskCreate, TaskResponse, TaskUpdate
from app.schemas.task_chunk import TaskChunkResponse
from app.services import task_chunk_service, task_service
from app.websocket import manager


async def _broadcast(user_id: str, event_type: str, data: dict):
    await manager.broadcast_to_user(user_id, event_type, data)


router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("", response_model=list[TaskResponse])
def list_tasks(
    status=None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return task_service.list_tasks(db, user.id, status)


@router.get("/{task_id}", response_model=TaskResponse)
def get_task(task_id: str, db: Session = Depends(get_db)):
    task = task_service.get_task(db, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.post("", response_model=TaskResponse, status_code=201)
def create_task(
    body: TaskCreate,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    task = task_service.create_task(db, user_id=user.id, **body.model_dump())
    background_tasks.add_task(
        _broadcast,
        user.id,
        "task_created",
        {"id": task.id, "title": task.title, "status": task.status.value},
    )
    return task


@router.patch("/{task_id}", response_model=TaskResponse)
def update_task(
    task_id: str,
    body: TaskUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    task = task_service.get_task(db, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    updated = task_service.update_task(db, task, **body.model_dump(exclude_unset=True))
    background_tasks.add_task(
        _broadcast,
        updated.user_id,
        "task_updated",
        {"id": updated.id, "title": updated.title, "status": updated.status.value},
    )
    return updated


@router.delete("/{task_id}", status_code=204)
def delete_task(
    task_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    task = task_service.get_task(db, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    user_id = task.user_id
    task_service.delete_task(db, task)
    background_tasks.add_task(
        _broadcast,
        user_id,
        "task_deleted",
        {"id": task_id},
    )


# ---------------------------------------------------------------------------
# Task chunk endpoints (split tasks)
# ---------------------------------------------------------------------------


@router.get("/{task_id}/chunks", response_model=list[TaskChunkResponse])
def list_chunks(
    task_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    task = task_service.get_task(db, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task_chunk_service.get_chunks_for_task(db, task_id)


@router.patch("/{task_id}/chunks/{chunk_id}/complete", response_model=TaskChunkResponse)
def complete_chunk(
    task_id: str,
    chunk_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chunk = task_chunk_service.complete_chunk(db, chunk_id, user.id)
    if chunk is None:
        raise HTTPException(status_code=404, detail="Chunk not found")
    # Auto-complete parent if all chunks done
    task_chunk_service.auto_complete_parent_if_done(db, task_id)
    background_tasks.add_task(
        _broadcast,
        user.id,
        "task_updated",
        {"id": task_id, "chunk_id": chunk_id, "action": "chunk_completed"},
    )
    return chunk


@router.patch("/{task_id}/chunks/complete-next", response_model=TaskChunkResponse)
def complete_next_chunk(
    task_id: str,
    background_tasks: BackgroundTasks,
    chunk_index: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Complete the next scheduled chunk, or a specific chunk by index."""
    from app.models.task_chunk import ChunkStatus

    chunks = task_chunk_service.get_chunks_for_task(db, task_id)
    if not chunks:
        raise HTTPException(status_code=404, detail="Task has no split sessions")

    target = None
    if chunk_index is not None:
        for c in chunks:
            if c.chunk_index == chunk_index:
                target = c
                break
        if not target:
            raise HTTPException(status_code=404, detail=f"Chunk index {chunk_index} not found")
    else:
        for c in chunks:
            if c.status == ChunkStatus.SCHEDULED:
                target = c
                break
        if not target:
            raise HTTPException(status_code=400, detail="No more scheduled sessions")

    chunk = task_chunk_service.complete_chunk(db, target.id, user.id)
    if chunk is None:
        raise HTTPException(status_code=404, detail="Chunk not found")
    task_chunk_service.auto_complete_parent_if_done(db, task_id)
    background_tasks.add_task(
        _broadcast,
        user.id,
        "task_updated",
        {"id": task_id, "chunk_id": target.id, "action": "chunk_completed"},
    )
    return chunk


@router.patch("/{task_id}/chunks/{chunk_id}/skip", response_model=TaskChunkResponse)
def skip_chunk(
    task_id: str,
    chunk_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chunk = task_chunk_service.skip_chunk(db, chunk_id, user.id)
    if chunk is None:
        raise HTTPException(status_code=404, detail="Chunk not found")
    # Auto-complete parent if all non-skipped chunks are done
    task_chunk_service.auto_complete_parent_if_done(db, task_id)
    background_tasks.add_task(
        _broadcast,
        user.id,
        "task_updated",
        {"id": task_id, "chunk_id": chunk_id, "action": "chunk_skipped"},
    )
    return chunk
