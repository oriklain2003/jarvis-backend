import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from app.config import settings


# ---------------------------------------------------------------------------
# Logging setup — JSON for production (CloudWatch), human-readable for dev
# ---------------------------------------------------------------------------
class _JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        log_obj = {
            "timestamp": self.formatTime(record, datefmt="%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info and record.exc_info[0] is not None:
            log_obj["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_obj, default=str)


def _setup_logging() -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    handler = logging.StreamHandler(sys.stdout)

    if settings.DEBUG:
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s [%(name)s] %(message)s",
                datefmt="%H:%M:%S",
            )
        )
    else:
        handler.setFormatter(_JSONFormatter())
        # Reduce noise from chatty libraries in production
        for noisy in ("sqlalchemy.engine", "httpx", "httpcore"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

    root.addHandler(handler)


_setup_logging()

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, text

from app.auth import decode_jwt
from app.calendar.service import sync_active_users
from app.database import SessionLocal
from app.models.notification import Notification, NotificationType
from app.models.user import UserProfile
from app.routers import auth, calendar, chat, habits, notifications, planner, tasks, user_preferences, user_profile
from app.services import conversation_service, notification_service
from app.services.briefing_service import generate_morning_briefing, generate_evening_review
from app.websocket import manager
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

# Israel timezone used for briefing/review scheduling
_ISRAEL_TZ = ZoneInfo("Asia/Jerusalem")


async def _background_sync_loop():
    """Periodically sync calendar events for all active users."""
    interval = settings.CALENDAR_BG_SYNC_INTERVAL_MINUTES * 60
    while True:
        await asyncio.sleep(interval)
        try:
            db = SessionLocal()
            try:
                results = await asyncio.to_thread(sync_active_users, db)
                logger.info("Background calendar sync completed: %s", results)
                for user_id, count in results.items():
                    if count >= 0:
                        await manager.broadcast_to_user(
                            user_id,
                            "calendar_synced",
                            {
                                "count": count,
                                "source": "background",
                                "synced_at": datetime.now(timezone.utc).isoformat(),
                            },
                        )
            finally:
                db.close()
        except Exception:
            logger.exception("Background calendar sync error")


def _has_briefing_today(db, user_id: str, title: str) -> bool:
    """Check if a notification with the given title was already sent today (Israel TZ)."""
    today_israel = datetime.now(_ISRAEL_TZ).date()
    # Convert Israel midnight to UTC for the query window
    day_start_utc = datetime(
        today_israel.year, today_israel.month, today_israel.day,
        tzinfo=_ISRAEL_TZ,
    ).astimezone(timezone.utc)
    day_end_utc = day_start_utc + timedelta(days=1)

    stmt = (
        select(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.type == NotificationType.REMINDER,
            Notification.title == title,
            Notification.created_at >= day_start_utc,
            Notification.created_at < day_end_utc,
        )
        .limit(1)
    )
    return db.scalars(stmt).first() is not None


async def _morning_briefing_loop():
    """Periodically check if any user should receive a morning briefing.

    Runs every BRIEFING_CHECK_INTERVAL_MINUTES minutes. For each user with
    a UserProfile, checks if the current Israel time is within 5 minutes of
    their configured wake_time, and if they have not already received a
    morning briefing today. If conditions are met, generates a briefing via
    Gemini and stores it as a notification.
    """
    interval = settings.BRIEFING_CHECK_INTERVAL_MINUTES * 60
    while True:
        await asyncio.sleep(interval)
        try:
            db = SessionLocal()
            try:
                now_israel = datetime.now(_ISRAEL_TZ)
                now_minutes = now_israel.hour * 60 + now_israel.minute

                profiles = await asyncio.to_thread(
                    lambda: list(db.scalars(select(UserProfile)).all())
                )

                for profile in profiles:
                    try:
                        parts = profile.wake_time.split(":")
                        wake_minutes = int(parts[0]) * 60 + int(parts[1])
                    except (ValueError, IndexError):
                        continue

                    diff = now_minutes - wake_minutes
                    if diff < 0 or diff > 5:
                        continue

                    # Check if already sent today
                    already_sent = await asyncio.to_thread(
                        _has_briefing_today, db, profile.user_id, "Morning Briefing"
                    )
                    if already_sent:
                        continue

                    logger.info(
                        "Generating morning briefing for user=%s (wake_time=%s)",
                        profile.user_id, profile.wake_time,
                    )

                    briefing_text = await generate_morning_briefing(db, profile.user_id)

                    notif = await asyncio.to_thread(
                        notification_service.create_notification,
                        db,
                        profile.user_id,
                        NotificationType.REMINDER,
                        "Morning Briefing",
                        briefing_text,
                    )

                    await manager.broadcast_to_user(
                        profile.user_id,
                        "notification_created",
                        {
                            "id": notif.id,
                            "type": notif.type.value,
                            "title": notif.title,
                            "created_at": notif.created_at.isoformat() if notif.created_at else None,
                        },
                    )

            finally:
                db.close()
        except Exception:
            logger.exception("Morning briefing loop error")


async def _evening_review_loop():
    """Periodically check if any user should receive an evening review.

    Same cadence as the morning loop. Triggers 1 hour before the user's
    configured sleep_time (Israel TZ). If conditions are met, generates
    an evening review via Gemini and stores it as a notification.
    """
    interval = settings.BRIEFING_CHECK_INTERVAL_MINUTES * 60
    while True:
        await asyncio.sleep(interval)
        try:
            db = SessionLocal()
            try:
                now_israel = datetime.now(_ISRAEL_TZ)
                now_minutes = now_israel.hour * 60 + now_israel.minute

                profiles = await asyncio.to_thread(
                    lambda: list(db.scalars(select(UserProfile)).all())
                )

                for profile in profiles:
                    try:
                        parts = profile.sleep_time.split(":")
                        sleep_minutes = int(parts[0]) * 60 + int(parts[1])
                    except (ValueError, IndexError):
                        continue

                    # Trigger 1 hour before sleep time
                    target_minutes = sleep_minutes - 60
                    if target_minutes < 0:
                        target_minutes += 24 * 60  # wrap around midnight

                    diff = now_minutes - target_minutes
                    if diff < 0 or diff > 5:
                        continue

                    # Check if already sent today
                    already_sent = await asyncio.to_thread(
                        _has_briefing_today, db, profile.user_id, "Evening Review"
                    )
                    if already_sent:
                        continue

                    logger.info(
                        "Generating evening review for user=%s (sleep_time=%s, trigger=%s)",
                        profile.user_id,
                        profile.sleep_time,
                        f"{target_minutes // 60:02d}:{target_minutes % 60:02d}",
                    )

                    review_text = await generate_evening_review(db, profile.user_id)

                    notif = await asyncio.to_thread(
                        notification_service.create_notification,
                        db,
                        profile.user_id,
                        NotificationType.REMINDER,
                        "Evening Review",
                        review_text,
                    )

                    await manager.broadcast_to_user(
                        profile.user_id,
                        "notification_created",
                        {
                            "id": notif.id,
                            "type": notif.type.value,
                            "title": notif.title,
                            "created_at": notif.created_at.isoformat() if notif.created_at else None,
                        },
                    )

            finally:
                db.close()
        except Exception:
            logger.exception("Evening review loop error")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # One-time: backfill conversation titles for existing untitled conversations
    try:
        db = SessionLocal()
        try:
            count = conversation_service.backfill_conversation_titles(db)
            if count:
                logger.info("Backfilled %d conversation title(s)", count)
        finally:
            db.close()
    except Exception:
        logger.exception("Conversation title backfill error")

    bg_tasks = {
        "calendar_sync": asyncio.create_task(_background_sync_loop()),
        "morning_briefing": asyncio.create_task(_morning_briefing_loop()),
        "evening_review": asyncio.create_task(_evening_review_loop()),
    }
    logger.info("Started %d background tasks: %s", len(bg_tasks), list(bg_tasks.keys()))

    yield

    # Graceful shutdown: cancel all background tasks and wait for them
    logger.info("Shutting down — cancelling background tasks...")
    for t in bg_tasks.values():
        t.cancel()

    results = await asyncio.gather(*bg_tasks.values(), return_exceptions=True)
    for name, result in zip(bg_tasks.keys(), results):
        if isinstance(result, asyncio.CancelledError):
            logger.info("Background task '%s' cancelled cleanly", name)
        elif isinstance(result, Exception):
            logger.error("Background task '%s' exited with error: %s", name, result)
        else:
            logger.info("Background task '%s' finished", name)

    logger.info("Shutdown complete")


app = FastAPI(title=settings.APP_NAME, version="0.1.0", lifespan=lifespan)

# Build CORS allowed origins from FRONTEND_URL + ALLOWED_ORIGINS
_cors_origins = [settings.FRONTEND_URL]
if settings.ALLOWED_ORIGINS:
    _cors_origins.extend(
        origin.strip()
        for origin in settings.ALLOWED_ORIGINS.split(",")
        if origin.strip()
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(tasks.router)
app.include_router(habits.router)
app.include_router(user_preferences.router)
app.include_router(calendar.router)
app.include_router(user_profile.router)
app.include_router(chat.router)
app.include_router(planner.router)
app.include_router(notifications.router)


@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.get("/health/ready")
def readiness_check():
    """Deep health check — verifies DB connectivity for App Runner readiness probe."""
    try:
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
        finally:
            db.close()
        return {"status": "ok", "db": "connected"}
    except Exception as exc:
        from fastapi.responses import JSONResponse
        return JSONResponse(
            status_code=503,
            content={"status": "unhealthy", "db": str(exc)},
        )


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, token: str | None = None):
    # Authenticate via query param token or session cookie
    auth_token = token
    if not auth_token:
        auth_token = websocket.cookies.get("session_token")

    if not auth_token:
        await websocket.close(code=4001, reason="Missing token")
        return

    try:
        payload = decode_jwt(auth_token)
        user_id = payload.get("sub")
        if not user_id:
            await websocket.close(code=4001, reason="Invalid token")
            return
    except Exception:
        await websocket.close(code=4001, reason="Invalid token")
        return

    await manager.connect(websocket, user_id)
    try:
        while True:
            # Keep connection alive, handle pings
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        manager.disconnect(websocket, user_id)
