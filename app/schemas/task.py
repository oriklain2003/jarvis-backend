from datetime import date, datetime

from pydantic import BaseModel, Field

from app.models.task import TaskStatus


class TaskCreate(BaseModel):
    title: str = Field(max_length=500)
    description: str | None = None
    status: TaskStatus = TaskStatus.TODO
    priority: int = Field(default=0, ge=0, le=5)
    due_date: date | None = None
    position: int = 0
    estimated_minutes: int | None = Field(default=None, ge=1, le=1440)


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=500)
    description: str | None = None
    status: TaskStatus | None = None
    priority: int | None = Field(default=None, ge=0, le=5)
    due_date: date | None = None
    position: int | None = None
    estimated_minutes: int | None = Field(default=None, ge=1, le=1440)
    actual_minutes: int | None = Field(default=None, ge=1, le=1440)


class TaskResponse(BaseModel):
    id: str
    user_id: str
    title: str
    description: str | None
    status: TaskStatus
    priority: int
    due_date: date | None
    position: int
    estimated_minutes: int | None
    actual_minutes: int | None
    completed_at: datetime | None
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    split_progress: dict | None = None

    model_config = {"from_attributes": True}
