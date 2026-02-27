"""Heuristic message classifier for smart model selection.

Classifies user messages to determine the appropriate Gemini model
and thinking level without making an API call.
"""

import re

from app.gemini.client import MODEL_FAST, MODEL_REASONING


def classify_message(message: str) -> tuple[str, str | None]:
    """Classify a user message and return (model_name, thinking_level).

    Returns:
        Tuple of (model_name, thinking_level) where thinking_level is
        None (no thinking), "low", "medium", or "high".
    """
    msg = message.strip().lower()

    # --- Greetings and acknowledgments → Flash, no thinking ---
    if _is_greeting(msg):
        return MODEL_FAST, None

    # --- Simple status checks → Flash, no thinking ---
    if _is_status_check(msg):
        return MODEL_FAST, None

    # --- Direct commands → Flash, no thinking ---
    if _is_direct_command(msg):
        return MODEL_FAST, None

    # --- Complex multi-constraint reasoning → Pro, high thinking ---
    if _is_complex_reasoning(msg):
        return MODEL_REASONING, "high"

    # --- Scheduling/planning → Pro, medium thinking ---
    if _is_scheduling(msg):
        return MODEL_REASONING, "medium"

    # --- Analysis/insight → Pro, medium thinking ---
    if _is_analysis(msg):
        return MODEL_REASONING, "medium"

    # --- Default → Flash, low thinking ---
    return MODEL_FAST, "low"


# ---------------------------------------------------------------------------
# Pattern matchers
# ---------------------------------------------------------------------------

_GREETING_PATTERNS = re.compile(
    r"^(hi|hey|hello|howdy|sup|yo|good\s*(morning|afternoon|evening|night)|thanks|thank you|ok|okay|sure|got it|cool|great|nice|awesome|perfect|no|yes|yep|nope|bye|goodbye|see ya|later|gn)\b",
    re.IGNORECASE,
)

_STATUS_PATTERNS = re.compile(
    r"^(what|show|list|how many|any|do i have)\b.*(task|habit|event|todo|to-do|plan|schedule|calendar|streak|completion|doing|done)",
    re.IGNORECASE,
)

_DIRECT_COMMAND_PATTERNS = re.compile(
    r"^(mark|complete|finish|done|log|start|begin|delete|remove|cancel|add|create)\b",
    re.IGNORECASE,
)

_SCHEDULING_PATTERNS = re.compile(
    r"(schedule|book|plan\s*(my|the|a)|find\s*time|when\s*can\s*i|free\s*slot|available|rearrange|reschedule|move\s*(the|my)|block\s*time|block\s*\d|set\s*up|arrange|organize\s*my\s*day|optimize)",
    re.IGNORECASE,
)

_ANALYSIS_PATTERNS = re.compile(
    r"(analy[zs]e|insight|trend|how\s*am\s*i|progress|summar|review|reflect|assess|evaluate|compare|pattern|recommend|suggest\s*(a|an|some|how)|advice|what\s*should\s*i|help\s*me\s*(think|decide|figure|plan))",
    re.IGNORECASE,
)

_COMPLEX_PATTERNS = re.compile(
    r"(considering|taking\s*into\s*account|balance|trade-?off|priori[tz]|if\s*i\s*have\s*to\s*choose|most\s*important|given\s*that|assuming|best\s*(way|approach|strategy|order)|how\s*should\s*i\s*priori|which\s*(task|thing)s?\s*should\s*i\s*(do\s*)?first|reorder|juggle|overbooked|too\s*much\s*to\s*do)",
    re.IGNORECASE,
)


def _is_greeting(msg: str) -> bool:
    # Short messages (< 10 chars) that match greeting patterns
    return len(msg) < 30 and bool(_GREETING_PATTERNS.match(msg))


def _is_status_check(msg: str) -> bool:
    return bool(_STATUS_PATTERNS.match(msg))


def _is_direct_command(msg: str) -> bool:
    return bool(_DIRECT_COMMAND_PATTERNS.match(msg))


def _is_scheduling(msg: str) -> bool:
    return bool(_SCHEDULING_PATTERNS.search(msg))


def _is_analysis(msg: str) -> bool:
    return bool(_ANALYSIS_PATTERNS.search(msg))


def _is_complex_reasoning(msg: str) -> bool:
    return bool(_COMPLEX_PATTERNS.search(msg))
