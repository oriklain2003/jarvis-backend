from datetime import datetime

from pydantic import BaseModel

from app.models.notification import NotificationStatus, NotificationType


class NotificationCreate(BaseModel):
    type: NotificationType
    title: str
    body: str | None = None
    reference_type: str | None = None
    reference_id: str | None = None
    scheduled_for: datetime | None = None


class NotificationResponse(BaseModel):
    id: str
    type: NotificationType
    status: NotificationStatus
    title: str
    body: str | None
    reference_type: str | None
    reference_id: str | None
    scheduled_for: datetime | None
    sent_at: datetime | None
    read_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class UnreadCountResponse(BaseModel):
    count: int
