from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.conversation import Conversation, Message, MessageRole


def create_conversation(
    db: Session,
    user_id: str,
    title: str | None = None,
) -> Conversation:
    conversation = Conversation(user_id=user_id, title=title)
    db.add(conversation)
    db.commit()
    db.refresh(conversation)
    return conversation


def list_conversations(db: Session, user_id: str) -> list[Conversation]:
    stmt = (
        select(Conversation)
        .where(Conversation.user_id == user_id, Conversation.deleted_at.is_(None))
        .order_by(Conversation.last_message_at.desc().nulls_last(), Conversation.created_at.desc())
    )
    return list(db.scalars(stmt).all())


def get_conversation(db: Session, conversation_id: str) -> Conversation | None:
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.deleted_at is not None:
        return None
    return conv


def delete_conversation(db: Session, conversation: Conversation) -> None:
    conversation.deleted_at = datetime.now(timezone.utc)
    db.commit()


def add_message(
    db: Session,
    conversation_id: str,
    user_id: str,
    role: MessageRole,
    content: str | None = None,
    thinking: str | None = None,
    function_calls: str | None = None,
    function_results: str | None = None,
    token_count: int | None = None,
    model_id: str | None = None,
) -> Message:
    message = Message(
        conversation_id=conversation_id,
        user_id=user_id,
        role=role,
        content=content,
        thinking=thinking,
        function_calls=function_calls,
        function_results=function_results,
        token_count=token_count,
        model_id=model_id,
    )
    db.add(message)

    # Update conversation metadata
    conv = db.get(Conversation, conversation_id)
    if conv:
        conv.message_count += 1
        conv.last_message_at = datetime.now(timezone.utc)
        # Auto-set title from the first user message
        if conv.title is None and role == MessageRole.USER and content:
            title = content.strip()
            if len(title) > 60:
                title = title[:57] + "..."
            conv.title = title

    db.commit()
    db.refresh(message)
    return message


def list_messages(db: Session, conversation_id: str) -> list[Message]:
    stmt = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at)
    )
    return list(db.scalars(stmt).all())


def list_messages_windowed(
    db: Session, conversation_id: str, max_messages: int = 40,
) -> list[Message]:
    """Return the last N messages, ensuring function_call/result pairs stay intact.

    Messages with function_calls or function_results are paired with the
    preceding/following message. The window is adjusted so that no pair is
    split across the boundary.
    """
    all_msgs = list_messages(db, conversation_id)
    if len(all_msgs) <= max_messages:
        return all_msgs

    # Start from the end and work backward
    window = all_msgs[-max_messages:]

    # Ensure we don't split a function call/result pair at the boundary
    # The first message in the window should not be an orphaned function result
    while window and window[0].function_results and not window[0].function_calls:
        # This is a function result without its call — include the prior message
        idx = all_msgs.index(window[0])
        if idx > 0:
            window.insert(0, all_msgs[idx - 1])
        else:
            break

    return window


def backfill_conversation_titles(db: Session) -> int:
    """Set titles for conversations that don't have one, using the first user message."""
    stmt = select(Conversation).where(Conversation.title.is_(None), Conversation.deleted_at.is_(None))
    untitled = list(db.scalars(stmt).all())
    count = 0
    for conv in untitled:
        msg_stmt = (
            select(Message)
            .where(
                Message.conversation_id == conv.id,
                Message.role == MessageRole.USER,
                Message.content.isnot(None),
            )
            .order_by(Message.created_at)
            .limit(1)
        )
        first_msg = db.scalars(msg_stmt).first()
        if first_msg and first_msg.content:
            title = first_msg.content.strip()
            if len(title) > 60:
                title = title[:57] + "..."
            conv.title = title
            count += 1
    if count:
        db.commit()
    return count
