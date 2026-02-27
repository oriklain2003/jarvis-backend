from datetime import datetime

from pydantic import BaseModel, Field


class UserPreferenceCreate(BaseModel):
    user_id: str
    timezone: str = Field(default="UTC", max_length=50)
    theme: str = Field(default="system", max_length=20)
    daily_summary_time: str | None = Field(default=None, max_length=8)
    notification_settings: dict | None = None
    dashboard_layout: dict | None = None
    gemini_persona: dict | None = None


class UserPreferenceUpdate(BaseModel):
    timezone: str | None = Field(default=None, max_length=50)
    theme: str | None = Field(default=None, max_length=20)
    daily_summary_time: str | None = Field(default=None, max_length=8)
    notification_settings: dict | None = None
    dashboard_layout: dict | None = None
    gemini_persona: dict | None = None


class UserPreferenceResponse(BaseModel):
    id: str
    user_id: str
    timezone: str
    theme: str
    daily_summary_time: str | None
    notification_settings: dict | None
    dashboard_layout: dict | None
    gemini_persona: dict | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
