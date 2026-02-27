from datetime import date, datetime

from pydantic import BaseModel

from app.models.task_chunk import ChunkStatus


class TaskChunkResponse(BaseModel):
    id: str
    task_id: str
    user_id: str
    chunk_index: int
    total_chunks: int
    scheduled_date: date
    start_time: datetime | None
    end_time: datetime | None
    duration_minutes: int
    google_event_id: str | None
    status: ChunkStatus
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class SplitProgress(BaseModel):
    total: int
    completed: int
    scheduled: int
    skipped: int
