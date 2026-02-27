"""Morning Briefing & Evening Review generation service.

Uses Gemini (MODEL_FAST) to generate concise daily briefings and reviews
based on the user's dashboard state (tasks, habits, calendar events).
"""

import json
import logging

from sqlalchemy.orm import Session

from google.genai import types as genai_types

from app.gemini.client import get_client, MODEL_FAST
from app.services import dashboard_service

logger = logging.getLogger(__name__)


async def generate_morning_briefing(db: Session, user_id: str) -> str:
    """Generate a concise morning briefing for the user.

    Fetches the user's dashboard state (tasks, habits, calendar events,
    profile) and asks Gemini to produce a short, actionable summary for
    the start of the day.

    Returns:
        The generated briefing text, or a fallback message on error.
    """
    try:
        state = dashboard_service.get_dashboard_state(db, user_id)
        state_json = json.dumps(state, indent=2, default=str)

        prompt = (
            "Generate a concise morning briefing for the user. "
            "Include: today's calendar events, pending tasks (prioritize overdue "
            "and high-priority), habit streaks at risk, and a brief motivational note. "
            "Keep it under 200 words. Format with bullet points.\n\n"
            f"Dashboard state:\n{state_json}"
        )

        client = get_client()
        response = client.models.generate_content(
            model=MODEL_FAST,
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                temperature=0.7,
                max_output_tokens=512,
            ),
        )

        if response.text:
            return response.text.strip()

        logger.warning("Gemini returned empty response for morning briefing (user=%s)", user_id)
        return "Good morning! Check your dashboard for today's tasks and events."

    except Exception:
        logger.exception("Failed to generate morning briefing for user=%s", user_id)
        return "Good morning! Check your dashboard for today's tasks and events."


async def generate_evening_review(db: Session, user_id: str) -> str:
    """Generate a concise evening review for the user.

    Fetches the user's dashboard state and asks Gemini to summarise what
    was accomplished today and what to expect tomorrow.

    Returns:
        The generated review text, or a fallback message on error.
    """
    try:
        state = dashboard_service.get_dashboard_state(db, user_id)
        state_json = json.dumps(state, indent=2, default=str)

        prompt = (
            "Generate a concise evening review. "
            "Summarize: tasks completed today, tasks that slipped, "
            "habit completions for today, and a brief preview of tomorrow. "
            "Keep it under 200 words.\n\n"
            f"Dashboard state:\n{state_json}"
        )

        client = get_client()
        response = client.models.generate_content(
            model=MODEL_FAST,
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                temperature=0.7,
                max_output_tokens=512,
            ),
        )

        if response.text:
            return response.text.strip()

        logger.warning("Gemini returned empty response for evening review (user=%s)", user_id)
        return "Good evening! Review your dashboard to see what you accomplished today."

    except Exception:
        logger.exception("Failed to generate evening review for user=%s", user_id)
        return "Good evening! Review your dashboard to see what you accomplished today."
