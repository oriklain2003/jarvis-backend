from datetime import datetime
from pydantic import BaseModel
from app.models.conversation import MessageRole


from enum import Enum
from typing import Literal


class ChatMode(str, Enum):
    FAST = "fast"
    REASONING = "reasoning"


class ChatRequest(BaseModel):
    message: str
    conversation_id: str | None = None
    mode: ChatMode = ChatMode.FAST


class SuggestedAction(BaseModel):
    label: str  # e.g. "Mark as done"
    action_type: str  # "update_task_status" | "log_habit_completion" | "snooze_task"
    params: dict  # e.g. {"task_id": "...", "status": "done"} or {"habit_id": "..."}


class ChatResponse(BaseModel):
    response: str
    thinking: str | None = None
    conversation_id: str
    suggested_actions: list[SuggestedAction] = []


class ConversationResponse(BaseModel):
    id: str
    title: str | None
    summary: str | None
    is_active: bool
    message_count: int
    last_message_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class MessageResponse(BaseModel):
    id: str
    conversation_id: str
    role: MessageRole
    content: str | None
    thinking: str | None = None
    function_calls: str | None
    function_results: str | None
    created_at: datetime

    model_config = {"from_attributes": True}
