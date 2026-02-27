import logging

from pydantic import model_validator
from pydantic_settings import BaseSettings

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    DATABASE_URL: str = "sqlite:///./jarvis.db"
    APP_NAME: str = "Jarvis"
    DEBUG: bool = True

    # Google OAuth
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = "http://localhost:8000/auth/callback"

    # Session / JWT
    SESSION_SECRET_KEY: str = "change-me-in-production"

    # Frontend
    FRONTEND_URL: str = "http://localhost:5173"

    # Gemini
    GEMINI_API_KEY: str = ""

    # Calendar sync
    CALENDAR_SYNC_STALE_MINUTES: int = 15
    CALENDAR_BG_SYNC_INTERVAL_MINUTES: int = 30

    # Briefing / Review
    BRIEFING_CHECK_INTERVAL_MINUTES: int = 5

    # Planner
    PLANNER_STALE_HOURS: int = 6
    PLANNER_DETAILED_DAYS: int = 3
    MAX_HISTORY_MESSAGES: int = 40

    # Deployment
    PORT: int = 8000
    ALLOWED_ORIGINS: str = ""

    model_config = {"env_file": ".env", "extra": "ignore"}

    @model_validator(mode="after")
    def _validate_production_config(self):
        """Fail fast if production config is missing critical values."""
        if not self.DEBUG:
            errors = []
            if self.SESSION_SECRET_KEY == "change-me-in-production":
                errors.append(
                    "SESSION_SECRET_KEY is still the default placeholder"
                )
            if self.DATABASE_URL.startswith("sqlite"):
                errors.append(
                    "DATABASE_URL must not be SQLite in production"
                )
            if not self.GOOGLE_CLIENT_ID:
                errors.append("GOOGLE_CLIENT_ID is required")
            if not self.GOOGLE_CLIENT_SECRET:
                errors.append("GOOGLE_CLIENT_SECRET is required")
            if not self.GEMINI_API_KEY:
                errors.append("GEMINI_API_KEY is required")
            if "localhost" in self.FRONTEND_URL:
                errors.append(
                    "FRONTEND_URL must not contain 'localhost' in production"
                )
            if errors:
                raise ValueError(
                    "Production config validation failed:\n  - "
                    + "\n  - ".join(errors)
                )
        else:
            if self.SESSION_SECRET_KEY == "change-me-in-production":
                logger.warning(
                    "Using default SESSION_SECRET_KEY — change this before deploying"
                )
        return self


settings = Settings()
