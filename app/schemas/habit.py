from datetime import date, datetime

from pydantic import BaseModel, Field

from app.models.habit import HabitFrequency


class HabitCreate(BaseModel):
    name: str = Field(max_length=255)
    description: str | None = None
    frequency: HabitFrequency = HabitFrequency.DAILY
    target_count: int = Field(default=1, ge=1)
    color: str | None = Field(default=None, max_length=7)
    icon: str | None = Field(default=None, max_length=50)


class HabitUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    description: str | None = None
    frequency: HabitFrequency | None = None
    target_count: int | None = Field(default=None, ge=1)
    color: str | None = Field(default=None, max_length=7)
    icon: str | None = Field(default=None, max_length=50)
    is_active: bool | None = None


class HabitResponse(BaseModel):
    id: str
    user_id: str
    name: str
    description: str | None
    frequency: HabitFrequency
    target_count: int
    color: str | None
    icon: str | None
    current_streak: int
    longest_streak: int
    is_active: bool
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class HabitCompletionCreate(BaseModel):
    completed_date: date
    count: int = Field(default=1, ge=1)
    notes: str | None = None
    source: str = Field(default="dashboard", max_length=20)


class HabitCompletionResponse(BaseModel):
    id: str
    habit_id: str
    user_id: str
    completed_date: date
    count: int
    notes: str | None
    source: str
    created_at: datetime

    model_config = {"from_attributes": True}
