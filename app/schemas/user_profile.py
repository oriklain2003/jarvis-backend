from datetime import datetime

from pydantic import BaseModel, Field, field_validator


def _validate_hhmm(v: str) -> str:
    parts = v.split(":")
    if len(parts) != 2:
        raise ValueError("Must be HH:MM format")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("Invalid time value")
    return v


class UserProfileCreate(BaseModel):
    work_start_time: str = Field(default="09:00", max_length=5)
    work_end_time: str = Field(default="18:00", max_length=5)
    work_days: str = Field(default="0,1,2,3,4", max_length=20)
    wake_time: str = Field(default="07:00", max_length=5)
    sleep_time: str = Field(default="23:00", max_length=5)
    routines: dict | None = None

    @field_validator("work_start_time", "work_end_time", "wake_time", "sleep_time")
    @classmethod
    def validate_time(cls, v: str) -> str:
        return _validate_hhmm(v)


class UserProfileUpdate(BaseModel):
    work_start_time: str | None = Field(default=None, max_length=5)
    work_end_time: str | None = Field(default=None, max_length=5)
    work_days: str | None = Field(default=None, max_length=20)
    wake_time: str | None = Field(default=None, max_length=5)
    sleep_time: str | None = Field(default=None, max_length=5)
    routines: dict | None = None

    @field_validator("work_start_time", "work_end_time", "wake_time", "sleep_time")
    @classmethod
    def validate_time(cls, v: str | None) -> str | None:
        if v is not None:
            return _validate_hhmm(v)
        return v


class UserProfileResponse(BaseModel):
    id: str
    user_id: str
    work_start_time: str
    work_end_time: str
    work_days: str
    wake_time: str
    sleep_time: str
    routines: dict | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
