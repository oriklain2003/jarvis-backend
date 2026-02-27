import logging
from datetime import date, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import settings
from app.database import SessionLocal, get_db
from app.models.user import User
from app.schemas.planner import (
    BlockUpdateRequest,
    DailyPlanResponse,
    DailyPlanSummary,
    GeneratePlanRequest,
    PlannerRangeResponse,
    ScheduleBlockResponse,
)
from app.services import planner_service
from app.services import planner_generator
from app.websocket import manager

logger = logging.getLogger(__name__)


async def _broadcast(user_id: str, event_type: str, data: dict):
    await manager.broadcast_to_user(user_id, event_type, data)


async def _generate_and_broadcast(
    db_factory, user_id: str, start_date, days: int, *, force: bool = False
):
    import asyncio

    db = db_factory()
    try:
        plans = await asyncio.to_thread(
            planner_generator.generate_plan_for_user,
            db,
            user_id,
            start_date,
            days,
            force=force,
        )
        await manager.broadcast_to_user(user_id, "plan_generated", {
            "count": len(plans),
            "start_date": start_date.isoformat(),
        })
    except Exception as e:
        logger.exception("Background plan generation failed")
    finally:
        db.close()


def _collect_scheduled_task_ids(db: Session, user_id: str, exclude_date: date) -> set[str]:
    """Query ScheduleBlock to find task IDs already scheduled on other days."""
    from app.models.planner import ScheduleBlock, BlockType
    blocks = db.scalars(
        select(ScheduleBlock).where(
            ScheduleBlock.user_id == user_id,
            ScheduleBlock.block_type == BlockType.TASK,
            ScheduleBlock.block_date != exclude_date,
            ScheduleBlock.task_id.isnot(None),
        )
    ).all()
    return {b.task_id for b in blocks}


async def _generate_single_day_with_ai(
    db_factory, user_id: str, plan_date: date
):
    """Generate a single day with AI, collecting cross-day dedup info."""
    import asyncio
    db = db_factory()
    try:
        # Collect already-scheduled task IDs from other days
        scheduled_ids = _collect_scheduled_task_ids(db, user_id, plan_date)

        # Build month context
        month_ctx = planner_generator._build_month_context(
            db, user_id, date.today(), 30, plan_date
        )

        await asyncio.to_thread(
            planner_generator.generate_plan_for_date,
            db,
            user_id,
            plan_date,
            force=True,
            skip_ai=False,
            _scheduled_task_ids=scheduled_ids,
            month_context=month_ctx,
        )
        await manager.broadcast_to_user(user_id, "plan_generated", {
            "count": 1,
            "start_date": plan_date.isoformat(),
        })
    except Exception:
        logger.exception("Background single-day AI generation failed")
    finally:
        db.close()


router = APIRouter(prefix="/planner", tags=["planner"])


@router.get("/range", response_model=PlannerRangeResponse)
def get_plan_range(
    background_tasks: BackgroundTasks,
    start_date: date | None = None,
    days: int = 30,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    start = start_date or date.today()
    end = start + timedelta(days=days)

    plans = planner_service.get_plan_range(db, user.id, start, days)

    # Check if we need to generate
    needs_generation = len(plans) == 0
    if not needs_generation:
        # Check if first day is stale
        needs_generation = planner_service.is_plan_stale(db, user.id, start)

    is_generating = any(p.status.value == "generating" for p in plans) if plans else False

    if needs_generation and not is_generating:
        is_generating = True
        background_tasks.add_task(
            _generate_and_broadcast, SessionLocal, user.id, start, days
        )

    # Split into detailed and summaries
    detailed_cutoff = settings.PLANNER_DETAILED_DAYS
    detailed_plans = plans[:detailed_cutoff]
    summary_plans = plans[detailed_cutoff:]

    return PlannerRangeResponse(
        detailed_plans=[DailyPlanResponse.model_validate(p) for p in detailed_plans],
        summaries=[DailyPlanSummary.model_validate(p) for p in summary_plans],
        is_generating=is_generating,
        start_date=start,
        end_date=end,
    )


@router.get("/{plan_date}", response_model=DailyPlanResponse)
def get_daily_plan(
    plan_date: date,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    plan = planner_service.get_daily_plan(db, user.id, plan_date)

    if plan is None:
        # Generate on-demand
        plan = planner_generator.generate_plan_for_date(db, user.id, plan_date)
        if plan is None:
            raise HTTPException(status_code=404, detail="Plan not found and generation failed")

    return plan


@router.post("/generate", status_code=202)
def generate_plans(
    body: GeneratePlanRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    start = body.start_date or date.today()
    background_tasks.add_task(
        _generate_and_broadcast, SessionLocal, user.id, start, body.days
    )
    return {"status": "accepted", "message": "Plan generation started"}


@router.post("/regenerate-detailed", status_code=202)
def regenerate_detailed_days(
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete all AI-planned days and regenerate the full 30-day range."""
    start = date.today()
    detailed_days = settings.PLANNER_DETAILED_DAYS

    # Delete the first N detailed days
    for offset in range(detailed_days):
        planner_service.delete_daily_plan(db, user.id, start + timedelta(days=offset))

    background_tasks.add_task(
        _generate_and_broadcast, SessionLocal, user.id, start, 30, force=True
    )
    return {"status": "accepted", "message": f"Regenerating {detailed_days} detailed days"}


@router.post("/{plan_date}/plan-with-ai", status_code=202)
def plan_day_with_ai(
    plan_date: date,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Generate a full AI plan for a specific day (typically a summary-only day)."""
    planner_service.delete_daily_plan(db, user.id, plan_date)
    background_tasks.add_task(
        _generate_single_day_with_ai, SessionLocal, user.id, plan_date
    )
    return {"status": "accepted", "message": f"AI planning started for {plan_date}"}


@router.post("/{plan_date}/regenerate", status_code=202)
def regenerate_plan_for_date(
    plan_date: date,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete the plan for the given date and regenerate it from scratch."""
    planner_service.delete_daily_plan(db, user.id, plan_date)
    background_tasks.add_task(
        _generate_and_broadcast,
        SessionLocal,
        user.id,
        plan_date,
        1,
        force=True,
    )
    return {"status": "accepted", "message": "Plan regeneration started"}


@router.patch("/blocks/{block_id}", response_model=ScheduleBlockResponse)
def update_block(
    block_id: str,
    body: BlockUpdateRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    block = planner_service.update_block(db, block_id, **body.model_dump(exclude_unset=True))
    if block is None:
        raise HTTPException(status_code=404, detail="Block not found")

    background_tasks.add_task(
        _broadcast,
        user.id,
        "plan_updated",
        {"block_id": block.id, "daily_plan_id": block.daily_plan_id},
    )
    return block
