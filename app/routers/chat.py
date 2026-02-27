import json
import logging
import time

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session
from starlette.responses import StreamingResponse

from app.auth import get_current_user
from app.database import get_db
from app.gemini.chat import process_message, process_message_stream
from app.models.user import User
from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ConversationResponse,
    MessageResponse,
)
from app.services import conversation_service
from app.websocket import manager

logger = logging.getLogger(__name__)


async def _broadcast(user_id: str, event_type: str, data: dict):
    await manager.broadcast_to_user(user_id, event_type, data)


router = APIRouter(prefix="/chat", tags=["chat"])


@router.post("", response_model=ChatResponse)
async def chat(
    body: ChatRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    t_req = time.perf_counter()

    # Get or create conversation
    t0 = time.perf_counter()
    if body.conversation_id:
        conv = conversation_service.get_conversation(db, body.conversation_id)
        if not conv or conv.user_id != user.id:
            raise HTTPException(status_code=404, detail="Conversation not found")
        conversation_id = conv.id
    else:
        conv = conversation_service.create_conversation(db, user.id)
        conversation_id = conv.id
    logger.info("[TIMING] get_or_create_conversation: %.3fs", time.perf_counter() - t0)

    # Process through Gemini
    response_text, thinking_text, ws_events, suggested_actions = await process_message(
        db, user.id, conversation_id, body.message, mode=body.mode.value
    )

    # Broadcast chat response
    background_tasks.add_task(
        _broadcast,
        user.id,
        "chat_response",
        {"conversation_id": conversation_id, "response": response_text},
    )

    # Broadcast any additional events collected from tool handlers
    # (e.g., calendar_event_created, task_updated, etc.)
    for event_type, event_data in ws_events:
        background_tasks.add_task(
            _broadcast,
            user.id,
            event_type,
            event_data,
        )

    logger.info("[TIMING] chat_endpoint TOTAL: %.3fs", time.perf_counter() - t_req)
    return ChatResponse(
        response=response_text,
        thinking=thinking_text,
        conversation_id=conversation_id,
        suggested_actions=suggested_actions,
    )


@router.post("/stream")
async def stream_chat(
    body: ChatRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Stream a chat response using Server-Sent Events.

    Each event is a JSON object on a `data:` line:
      data: {"type": "status", "data": "Checking your calendar..."}\n\n
      data: {"type": "text", "data": "Here is"}\n\n
      data: {"type": "text", "data": " your schedule"}\n\n
      data: {"type": "done", "data": {"conversation_id": "abc"}}\n\n

    After the stream ends the caller should invalidate cached queries; the
    assistant message has already been persisted to the DB.
    """
    # Get or create conversation
    if body.conversation_id:
        conv = conversation_service.get_conversation(db, body.conversation_id)
        if not conv or conv.user_id != user.id:
            raise HTTPException(status_code=404, detail="Conversation not found")
        conversation_id = conv.id
    else:
        conv = conversation_service.create_conversation(db, user.id)
        conversation_id = conv.id

    user_id = user.id
    mode = body.mode.value

    async def event_generator():
        ws_events_to_broadcast: list[tuple[str, dict]] = []
        try:
            async for event in process_message_stream(
                db, user_id, conversation_id, body.message, mode=mode,
            ):
                # Collect ws_events from the done payload for post-stream broadcast
                if event.get("type") == "done":
                    done_data = event.get("data", {})
                    ws_events_to_broadcast = done_data.pop("ws_events", [])
                    # Rewrite done payload without ws_events (frontend doesn't need them)
                    # but keep suggested_actions for quick action buttons
                    event = {"type": "done", "data": {
                        "conversation_id": done_data.get("conversation_id", conversation_id),
                        "suggested_actions": done_data.get("suggested_actions", []),
                    }}

                yield f"data: {json.dumps(event)}\n\n"
        except Exception:
            logger.exception("[stream_chat] Error during streaming")
            error_event = {"type": "error", "data": "An error occurred while processing your message."}
            yield f"data: {json.dumps(error_event)}\n\n"

        # Broadcast WebSocket events after streaming completes
        for event_type, event_data in ws_events_to_broadcast:
            await manager.broadcast_to_user(user_id, event_type, event_data)

        # Also broadcast chat_response so other tabs/WebSocket listeners update
        await manager.broadcast_to_user(
            user_id,
            "chat_response",
            {"conversation_id": conversation_id},
        )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/conversations", response_model=list[ConversationResponse])
def list_conversations(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return conversation_service.list_conversations(db, user.id)


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationResponse,
)
def get_conversation(
    conversation_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conv = conversation_service.get_conversation(db, conversation_id)
    if not conv or conv.user_id != user.id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageResponse],
)
def list_messages(
    conversation_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conv = conversation_service.get_conversation(db, conversation_id)
    if not conv or conv.user_id != user.id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation_service.list_messages(db, conversation_id)


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conv = conversation_service.get_conversation(db, conversation_id)
    if not conv or conv.user_id != user.id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conversation_service.delete_conversation(db, conv)
