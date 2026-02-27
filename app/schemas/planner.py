from datetime import date, datetime

from pydantic import BaseModel

from app.models.planner import BlockType, PlanStatus


class ScheduleBlockResponse(BaseModel):
    id: str
    daily_plan_id: str
    block_type: BlockType
    title: str
    description: str | None
    start_time: str
    end_time: str
    task_id: str | None
    habit_id: str | None
    calendar_event_id: str | None
    routine_key: str | None
    color: str | None
    position: int
    is_locked: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class DailyPlanResponse(BaseModel):
    id: str
    user_id: str
    plan_date: date
    status: PlanStatus
    fingerprint: str | None
    summary: str | None
    task_count: int
    habit_count: int
    event_count: int
    generated_at: datetime | None
    generation_duration_ms: int | None
    error_message: str | None
    blocks: list[ScheduleBlockResponse]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class DailyPlanSummary(BaseModel):
    plan_date: date
    status: PlanStatus
    summary: str | None
    task_count: int
    habit_count: int
    event_count: int
    generated_at: datetime | None

    model_config = {"from_attributes": True}


class PlannerRangeResponse(BaseModel):
    detailed_plans: list[DailyPlanResponse]
    summaries: list[DailyPlanSummary]
    is_generating: bool
    start_date: date
    end_date: date


class GeneratePlanRequest(BaseModel):
    start_date: date | None = None
    days: int = 30
    force: bool = False


class BlockUpdateRequest(BaseModel):
    start_time: str | None = None
    end_time: str | None = None
    is_locked: bool | None = None
    position: int | None = None
