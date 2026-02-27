import json
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.database import Base


class JsonDictType(TypeDecorator[dict | None]):
    """Stores a JSON object as Text; binds/returns dict for SQLite compatibility."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: dict | str | None, dialect) -> str | None:
        if value is None or value == "":
            return None
        if isinstance(value, dict):
            return json.dumps(value)
        return value if isinstance(value, str) else json.dumps(value)

    def process_result_value(self, value: str | None, dialect) -> dict | None:
        if value is None or value == "":
            return None
        if isinstance(value, str):
            return json.loads(value)
        return value


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    google_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    avatar_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    # Relationships
    oauth_token: Mapped["OAuthToken | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )
    preferences: Mapped["UserPreference | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )
    tasks: Mapped[list["Task"]] = relationship(back_populates="user", cascade="all, delete-orphan")  # noqa: F821
    habits: Mapped[list["Habit"]] = relationship(back_populates="user", cascade="all, delete-orphan")  # noqa: F821
    conversations: Mapped[list["Conversation"]] = relationship(back_populates="user", cascade="all, delete-orphan")  # noqa: F821
    notifications: Mapped[list["Notification"]] = relationship(back_populates="user", cascade="all, delete-orphan")  # noqa: F821
    profile: Mapped["UserProfile | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )


class OAuthToken(Base):
    __tablename__ = "oauth_tokens"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_type: Mapped[str] = mapped_column(
        String(50), nullable=False, default="Bearer"
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    scopes: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", comment="JSON array of scope strings"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    # Relationships
    user: Mapped["User"] = relationship(back_populates="oauth_token")


class UserPreference(Base):
    __tablename__ = "user_preferences"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    timezone: Mapped[str] = mapped_column(
        String(50), nullable=False, default="UTC"
    )
    theme: Mapped[str] = mapped_column(
        String(20), nullable=False, default="system"
    )
    daily_summary_time: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="HH:MM:SS format"
    )
    notification_settings: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="JSON object"
    )
    dashboard_layout: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="JSON object"
    )
    gemini_persona: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="JSON object"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    # Relationships
    user: Mapped["User"] = relationship(back_populates="preferences")


class UserProfile(Base):
    __tablename__ = "user_profiles"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    work_start_time: Mapped[str] = mapped_column(
        String(5), nullable=False, default="09:00"
    )
    work_end_time: Mapped[str] = mapped_column(
        String(5), nullable=False, default="18:00"
    )
    work_days: Mapped[str] = mapped_column(
        String(20), nullable=False, default="0,1,2,3,4",
        comment="Comma-separated day indices, 0=Mon"
    )
    wake_time: Mapped[str] = mapped_column(
        String(5), nullable=False, default="07:00"
    )
    sleep_time: Mapped[str] = mapped_column(
        String(5), nullable=False, default="23:00"
    )
    routines: Mapped[dict | None] = mapped_column(
        JsonDictType(), nullable=True, comment="JSON object with morning/evening routines, goals"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    # Relationships
    user: Mapped["User"] = relationship(back_populates="profile")
