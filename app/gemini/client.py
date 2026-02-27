from google import genai

from app.config import settings

_client: genai.Client | None = None
MODEL_FAST = "gemini-3-flash-preview"
MODEL_REASONING = "gemini-3-pro-preview"
MODEL_NAME = MODEL_REASONING  # default for non-chat callers (e.g. planner)


def get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=settings.GEMINI_API_KEY)
    return _client
