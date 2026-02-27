from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.notification import Notification, NotificationStatus, NotificationType


def create_notification(
    db: Session,
    user_id: str,
    type: NotificationType,
    title: str,
    body: str | None = None,
    reference_type: str | None = None,
    reference_id: str | None = None,
    scheduled_for: datetime | None = None,
) -> Notification:
    notification = Notification(
        user_id=user_id,
        type=type,
        title=title,
        body=body,
        reference_type=reference_type,
        reference_id=reference_id,
        scheduled_for=scheduled_for,
        status=NotificationStatus.SENT,
        sent_at=datetime.now(timezone.utc),
    )
    db.add(notification)
    db.commit()
    db.refresh(notification)
    return notification


def list_notifications(
    db: Session,
    user_id: str,
    limit: int = 50,
    unread_only: bool = False,
) -> list[Notification]:
    stmt = (
        select(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.status != NotificationStatus.DISMISSED,
        )
    )
    if unread_only:
        stmt = stmt.where(Notification.status == NotificationStatus.SENT)
    stmt = stmt.order_by(Notification.created_at.desc()).limit(limit)
    return list(db.scalars(stmt).all())


def get_unread_count(db: Session, user_id: str) -> int:
    stmt = (
        select(func.count())
        .select_from(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.status == NotificationStatus.SENT,
        )
    )
    return db.scalar(stmt) or 0


def mark_as_read(db: Session, notification_id: str, user_id: str) -> Notification | None:
    notification = db.get(Notification, notification_id)
    if notification is None or notification.user_id != user_id:
        return None
    notification.status = NotificationStatus.READ
    notification.read_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(notification)
    return notification


def mark_all_as_read(db: Session, user_id: str) -> int:
    stmt = (
        select(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.status == NotificationStatus.SENT,
        )
    )
    notifications = list(db.scalars(stmt).all())
    now = datetime.now(timezone.utc)
    for n in notifications:
        n.status = NotificationStatus.READ
        n.read_at = now
    db.commit()
    return len(notifications)


def dismiss_notification(db: Session, notification_id: str, user_id: str) -> Notification | None:
    notification = db.get(Notification, notification_id)
    if notification is None or notification.user_id != user_id:
        return None
    notification.status = NotificationStatus.DISMISSED
    notification.dismissed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(notification)
    return notification
