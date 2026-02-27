import asyncio
import json
import logging
import time
from datetime import date, timedelta

from google.genai import types as genai_types
from sqlalchemy.orm import Session

from app.config import settings
from app.gemini.classifier import classify_message
from app.gemini.client import get_client, MODEL_FAST, MODEL_REASONING
from app.gemini.system_prompt import build_static_instruction, build_dynamic_context
from app.gemini.tool_handlers import TOOL_HANDLERS
from app.gemini.tools import jarvis_tools
from app.models.conversation import MessageRole
from app.schemas.chat import SuggestedAction
from app.services import conversation_service, dashboard_service

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 5
MAX_SUGGESTED_ACTIONS = 3

# ---------------------------------------------------------------------------
# Safety settings — relaxed for personal assistant context
# ---------------------------------------------------------------------------
_SAFETY_SETTINGS = [
    genai_types.SafetySetting(
        category="HARM_CATEGORY_HARASSMENT",
        threshold="BLOCK_ONLY_HIGH",
    ),
    genai_types.SafetySetting(
        category="HARM_CATEGORY_HATE_SPEECH",
        threshold="BLOCK_ONLY_HIGH",
    ),
    genai_types.SafetySetting(
        category="HARM_CATEGORY_SEXUALLY_EXPLICIT",
        threshold="BLOCK_ONLY_HIGH",
    ),
    genai_types.SafetySetting(
        category="HARM_CATEGORY_DANGEROUS_CONTENT",
        threshold="BLOCK_MEDIUM_AND_ABOVE",
    ),
]


def _build_suggested_actions(tool_call_log: list[dict]) -> list[SuggestedAction]:
    """Analyze tool call results and generate contextual quick actions.

    Examines what tools were called during the conversation and suggests
    follow-up actions the user can execute with one click.
    Returns at most MAX_SUGGESTED_ACTIONS actions.
    """
    actions: list[SuggestedAction] = []
    seen_keys: set[str] = set()  # Prevent duplicate actions

    tomorrow = (date.today() + timedelta(days=1)).isoformat()

    for entry in tool_call_log:
        fn_name = entry["name"]
        result = entry["result"]

        if not isinstance(result, dict) or "error" in result:
            continue

        if fn_name == "update_task_status":
            task_id = result.get("task_id")
            title = result.get("title", "task")
            status = result.get("status")
            action = result.get("action")

            if not task_id:
                continue

            if action == "created":
                # Newly created task: offer "Start working" and "Snooze to tomorrow"
                key = f"start_{task_id}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    actions.append(SuggestedAction(
                        label=f'Start "{title}"',
                        action_type="update_task_status",
                        params={"task_id": task_id, "status": "doing"},
                    ))
                key = f"snooze_{task_id}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    actions.append(SuggestedAction(
                        label=f'Snooze to tomorrow',
                        action_type="snooze_task",
                        params={"task_id": task_id, "due_date": tomorrow},
                    ))
            elif status == "todo":
                # Task is in todo: offer "Mark as done" and "Start working"
                key = f"done_{task_id}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    actions.append(SuggestedAction(
                        label=f'Mark "{title}" done',
                        action_type="update_task_status",
                        params={"task_id": task_id, "status": "done"},
                    ))
                key = f"start_{task_id}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    actions.append(SuggestedAction(
                        label=f'Start "{title}"',
                        action_type="update_task_status",
                        params={"task_id": task_id, "status": "doing"},
                    ))
            elif status == "doing":
                # Task is in progress: offer "Mark as done"
                key = f"done_{task_id}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    actions.append(SuggestedAction(
                        label=f'Mark "{title}" done',
                        action_type="update_task_status",
                        params={"task_id": task_id, "status": "done"},
                    ))

        elif fn_name == "split_task":
            task_id = result.get("task_id")
            title = result.get("title", "task")
            total = result.get("total_chunks", 0)
            if task_id and total > 0:
                key = f"complete_chunk_{task_id}_0"
                if key not in seen_keys:
                    seen_keys.add(key)
                    actions.append(SuggestedAction(
                        label=f'Complete session 1/{total}',
                        action_type="complete_task_chunk",
                        params={"task_id": task_id, "chunk_index": "0"},
                    ))

        elif fn_name == "complete_task_chunk":
            task_id = result.get("task_id")
            progress = result.get("progress", {})
            scheduled = progress.get("scheduled", 0)
            completed = progress.get("completed", 0)
            total = progress.get("total", 0)
            if task_id and scheduled > 0:
                next_index = completed  # next chunk to complete
                key = f"complete_chunk_{task_id}_{next_index}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    actions.append(SuggestedAction(
                        label=f'Complete session {completed + 1}/{total}',
                        action_type="complete_task_chunk",
                        params={"task_id": task_id, "chunk_index": str(next_index)},
                    ))

        elif fn_name == "log_habit_completion":
            # Habit was just logged -- no further action needed
            pass

        elif fn_name == "get_dashboard_state":
            # Dashboard was queried: look at tasks and habits in the result
            tasks_data = result.get("tasks", {})
            habits_data = result.get("habits", [])

            # Suggest actions for todo/doing tasks (pick first incomplete ones)
            for task in tasks_data.get("doing", []):
                key = f"done_{task.get('id')}"
                if key not in seen_keys and task.get("id"):
                    seen_keys.add(key)
                    actions.append(SuggestedAction(
                        label=f'Mark "{task.get("title", "task")}" done',
                        action_type="update_task_status",
                        params={"task_id": task["id"], "status": "done"},
                    ))
                if len(actions) >= MAX_SUGGESTED_ACTIONS:
                    break

            for task in tasks_data.get("todo", []):
                key = f"start_{task.get('id')}"
                if key not in seen_keys and task.get("id"):
                    seen_keys.add(key)
                    actions.append(SuggestedAction(
                        label=f'Start "{task.get("title", "task")}"',
                        action_type="update_task_status",
                        params={"task_id": task["id"], "status": "doing"},
                    ))
                if len(actions) >= MAX_SUGGESTED_ACTIONS:
                    break

            # Suggest logging incomplete habits
            for habit in habits_data:
                if not habit.get("completed_today") and habit.get("id"):
                    key = f"log_{habit['id']}"
                    if key not in seen_keys:
                        seen_keys.add(key)
                        actions.append(SuggestedAction(
                            label=f'Log "{habit.get("name", "habit")}"',
                            action_type="log_habit_completion",
                            params={"habit_id": habit["id"]},
                        ))
                if len(actions) >= MAX_SUGGESTED_ACTIONS:
                    break

        if len(actions) >= MAX_SUGGESTED_ACTIONS:
            break

    return actions[:MAX_SUGGESTED_ACTIONS]


def _json_safe(obj: dict) -> dict:
    """Ensure dict is JSON-serializable (Gemini expects serializable function response)."""
    return json.loads(json.dumps(obj, default=str))


def _log_token_usage(label: str, response) -> None:
    """Log token usage from a Gemini response if available."""
    usage = getattr(response, "usage_metadata", None)
    if usage:
        logger.info(
            "[TIMING] tokens (%s): prompt=%s output=%s cached=%s thinking=%s total=%s",
            label,
            getattr(usage, "prompt_token_count", "?"),
            getattr(usage, "candidates_token_count", "?"),
            getattr(usage, "cached_content_token_count", "?"),
            getattr(usage, "thinking_token_count", "?"),
            getattr(usage, "total_token_count", "?"),
        )


def _resolve_model_and_thinking(
    user_message: str, mode: str,
) -> tuple[str, genai_types.ThinkingConfig | None]:
    """Determine model and thinking config based on mode and message content.

    Returns (model_name, thinking_config_or_None).
    """
    if mode == "reasoning":
        # User explicitly chose reasoning mode
        return MODEL_REASONING, genai_types.ThinkingConfig(
            thinking_level="medium", include_thoughts=True,
        )

    # Auto-classify in fast (default) mode
    model_name, thinking_level = classify_message(user_message)
    logger.info(
        "[TIMING] classified: model=%s thinking=%s",
        model_name, thinking_level,
    )

    if thinking_level is None:
        return model_name, None

    return model_name, genai_types.ThinkingConfig(
        thinking_level=thinking_level, include_thoughts=True,
    )


def _build_config(
    thinking_config: genai_types.ThinkingConfig | None,
    static_instruction: str,
) -> genai_types.GenerateContentConfig:
    """Build the GenerateContentConfig with system_instruction, tools, safety."""
    kwargs: dict = {
        "system_instruction": static_instruction,
        "tools": [jarvis_tools],
        "automatic_function_calling": genai_types.AutomaticFunctionCallingConfig(
            disable=True,
        ),
        "safety_settings": _SAFETY_SETTINGS,
    }
    if thinking_config is not None:
        kwargs["thinking_config"] = thinking_config
    return genai_types.GenerateContentConfig(**kwargs)


def _build_contents(
    messages: list, user_message: str, dynamic_context: str,
) -> list[genai_types.Content]:
    """Build Gemini contents list from DB messages + current user message."""
    contents: list[genai_types.Content] = []

    # Convert DB messages to Gemini format (excluding the latest user message)
    for msg in messages[:-1]:
        if msg.role == MessageRole.USER:
            contents.append(genai_types.Content(
                role="user",
                parts=[genai_types.Part(text=msg.content or "")],
            ))
        elif msg.role == MessageRole.ASSISTANT:
            contents.append(genai_types.Content(
                role="model",
                parts=[genai_types.Part(text=msg.content or "")],
            ))

    # Add the current user message with dynamic context prefix
    contents.append(genai_types.Content(
        role="user",
        parts=[genai_types.Part(
            text=f"[Context]\n{dynamic_context}\n\n{user_message}"
        )],
    ))

    return contents


# ---------------------------------------------------------------------------
# Non-streaming endpoint
# ---------------------------------------------------------------------------

async def process_message(
    db: Session,
    user_id: str,
    conversation_id: str,
    user_message: str,
    mode: str = "fast",
) -> tuple[str, str | None, list[tuple[str, dict]], list[SuggestedAction]]:
    """Process a chat message through Gemini with tool calling.

    Args:
        mode: "fast" (auto-classify) or "reasoning" (pro, with thinking).

    Returns (response_text, thinking_text, ws_events, suggested_actions) where
    ws_events is a list of (event_type, data) tuples that should be broadcast
    via WebSocket and suggested_actions is a list of quick actions for the frontend.
    """
    ws_events: list[tuple[str, dict]] = []
    tool_call_log: list[dict] = []
    t_start = time.perf_counter()

    # 1. Save user message to DB
    t0 = time.perf_counter()
    conversation_service.add_message(
        db,
        conversation_id=conversation_id,
        user_id=user_id,
        role=MessageRole.USER,
        content=user_message,
    )
    logger.info("[TIMING] save_user_message: %.3fs", time.perf_counter() - t0)

    # 2. Build conversation history (windowed)
    t0 = time.perf_counter()
    messages = conversation_service.list_messages_windowed(
        db, conversation_id, max_messages=settings.MAX_HISTORY_MESSAGES,
    )
    logger.info("[TIMING] list_messages (%d msgs): %.3fs", len(messages), time.perf_counter() - t0)

    # 3. Get current dashboard state and build prompts
    t0 = time.perf_counter()
    state = dashboard_service.get_dashboard_state(db, user_id)
    static_instruction = build_static_instruction(state)
    dynamic_context = build_dynamic_context(state)
    logger.info("[TIMING] build_prompts: %.3fs", time.perf_counter() - t0)

    # 4. Resolve model and config
    model_name, thinking_config = _resolve_model_and_thinking(user_message, mode)
    config = _build_config(thinking_config, static_instruction)
    contents = _build_contents(messages, user_message, dynamic_context)

    client = get_client()
    logger.info(
        "[process_message] Sending to Gemini: user=%s model=%s msg=%r history_len=%d",
        user_id, model_name, user_message[:100], len(contents),
    )

    # 5. Initial Gemini call
    t0 = time.perf_counter()
    response = client.models.generate_content(
        model=model_name,
        contents=contents,
        config=config,
    )
    logger.info("[TIMING] gemini_initial_call: %.3fs", time.perf_counter() - t0)
    _log_token_usage("initial", response)

    # 6. Handle function calling loop
    for iteration in range(MAX_TOOL_ITERATIONS):
        function_calls = []
        for candidate in response.candidates:
            for part in candidate.content.parts:
                if part.function_call is not None:
                    function_calls.append(part.function_call)

        if not function_calls:
            logger.info("[process_message] No more function calls at iteration %d", iteration)
            break

        logger.info("[TIMING] --- tool iteration %d: %d call(s) ---", iteration, len(function_calls))

        function_responses = []
        fc_data = []
        fr_data = []

        for fc in function_calls:
            fn_name = fc.name
            fn_args = dict(fc.args) if fc.args else {}

            logger.info("[process_message] Calling tool: %s(%s)", fn_name, fn_args)
            fc_data.append({"name": fn_name, "args": fn_args})

            t0 = time.perf_counter()
            handler = TOOL_HANDLERS.get(fn_name)
            if handler:
                result = handler(db, user_id, fn_args)
            else:
                result = {"error": f"Unknown function: {fn_name}"}
            logger.info("[TIMING] tool_%s: %.3fs", fn_name, time.perf_counter() - t0)

            logger.info("[process_message] Tool %s result: %s", fn_name, str(result)[:200])

            # Collect WebSocket events from tool results
            if isinstance(result, dict) and "_ws_event" in result:
                ws_events.append((result.pop("_ws_event"), result.pop("_ws_data")))

            fr_data.append({"name": fn_name, "result": result})
            tool_call_log.append({"name": fn_name, "args": fn_args, "result": result})

            safe_result = _json_safe(result)
            function_responses.append(
                genai_types.Part(
                    function_response=genai_types.FunctionResponse(
                        name=fn_name,
                        response=safe_result,
                    )
                )
            )

        # Save function call/result message
        t0 = time.perf_counter()
        conversation_service.add_message(
            db,
            conversation_id=conversation_id,
            user_id=user_id,
            role=MessageRole.ASSISTANT,
            function_calls=json.dumps(fc_data),
            function_results=json.dumps(fr_data),
        )
        logger.info("[TIMING] save_tool_message (iter %d): %.3fs", iteration, time.perf_counter() - t0)

        # Append model's response and function results to contents for next call
        contents.append(response.candidates[0].content)
        contents.append(genai_types.Content(
            role="user",
            parts=function_responses,
        ))

        # Send function results back to Gemini
        t0 = time.perf_counter()
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            logger.info("[TIMING] gemini_followup_call (iter %d): %.3fs", iteration, time.perf_counter() - t0)
            _log_token_usage(f"followup_{iteration}", response)
        except Exception as e:
            logger.info("[TIMING] gemini_followup_call (iter %d, FAILED): %.3fs", iteration, time.perf_counter() - t0)
            if "MALFORMED_FUNCTION_CALL" in str(e) or "StopCandidate" in str(e):
                logger.warning("[process_message] Function call error: %s", e)
                final_text = "I used the tools you asked for but couldn't finish a full reply. Check your dashboard for updates."
                conversation_service.add_message(
                    db,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    role=MessageRole.ASSISTANT,
                    content=final_text,
                )
                return final_text, None, ws_events, []
            raise

    # 7. Extract final text response and thinking
    final_text = ""
    thinking_text = ""
    for candidate in response.candidates:
        for part in candidate.content.parts:
            if hasattr(part, "thought") and part.thought:
                thinking_text += part.text
            elif hasattr(part, "text") and part.text:
                final_text += part.text

    if not final_text:
        final_text = "I processed your request but don't have additional comments."

    logger.info("[process_message] Final response: %r", final_text[:200])

    # 8. Save assistant response
    t0 = time.perf_counter()
    conversation_service.add_message(
        db,
        conversation_id=conversation_id,
        user_id=user_id,
        role=MessageRole.ASSISTANT,
        content=final_text,
        thinking=thinking_text or None,
    )
    logger.info("[TIMING] save_assistant_message: %.3fs", time.perf_counter() - t0)

    # 9. Generate suggested actions from tool call results
    suggested_actions = _build_suggested_actions(tool_call_log)
    logger.info("[process_message] Suggested actions: %d", len(suggested_actions))

    logger.info("[TIMING] process_message TOTAL: %.3fs", time.perf_counter() - t_start)

    return final_text, thinking_text or None, ws_events, suggested_actions


# ---------------------------------------------------------------------------
# Human-readable status labels for tool calls (used by streaming endpoint)
# ---------------------------------------------------------------------------
_TOOL_STATUS_LABELS: dict[str, str] = {
    "get_dashboard_state": "Checking your dashboard...",
    "update_task_status": "Updating your tasks...",
    "log_habit_completion": "Logging habit completion...",
    "get_calendar_events": "Checking your calendar...",
    "commit_calendar_events": "Updating your calendar...",
    "negotiate_schedule": "Finding free time slots...",
    "plan_day": "Planning your day...",
    "get_planner_state": "Loading your daily plan...",
    "regenerate_plan": "Regenerating your plan...",
    "split_task": "Splitting task across multiple days...",
    "complete_task_chunk": "Completing task session...",
}


# ---------------------------------------------------------------------------
# Streaming endpoint
# ---------------------------------------------------------------------------

async def process_message_stream(
    db: Session,
    user_id: str,
    conversation_id: str,
    user_message: str,
    mode: str = "fast",
):
    """Process a chat message through Gemini with streaming response.

    This is an async generator that yields dict objects representing SSE events:
      {"type": "status", "data": "..."}    -- tool execution status
      {"type": "tool_call", "data": {...}}  -- tool call details
      {"type": "thinking", "data": "..."}  -- thinking text chunk
      {"type": "text", "data": "..."}      -- text response chunk
      {"type": "done", "data": {"conversation_id": "...", "ws_events": [...]}}

    The tool calling loop runs non-streaming. The final text response uses
    generate_content_stream() for real token-by-token streaming.
    """
    ws_events: list[tuple[str, dict]] = []
    tool_call_log: list[dict] = []
    t_start = time.perf_counter()

    # 1. Save user message to DB
    conversation_service.add_message(
        db,
        conversation_id=conversation_id,
        user_id=user_id,
        role=MessageRole.USER,
        content=user_message,
    )

    # 2. Build conversation history (windowed)
    messages = conversation_service.list_messages_windowed(
        db, conversation_id, max_messages=settings.MAX_HISTORY_MESSAGES,
    )

    # 3. Get current dashboard state and build prompts
    state = dashboard_service.get_dashboard_state(db, user_id)
    static_instruction = build_static_instruction(state)
    dynamic_context = build_dynamic_context(state)

    # 4. Resolve model and config
    model_name, thinking_config = _resolve_model_and_thinking(user_message, mode)
    config = _build_config(thinking_config, static_instruction)
    contents = _build_contents(messages, user_message, dynamic_context)

    client = get_client()
    logger.info(
        "[process_message_stream] Sending to Gemini: user=%s model=%s msg=%r history_len=%d",
        user_id, model_name, user_message[:100], len(contents),
    )

    # 5. Tool calling loop (non-streaming — need full response to detect tool calls)
    t0 = time.perf_counter()
    response = client.models.generate_content(
        model=model_name,
        contents=contents,
        config=config,
    )
    logger.info("[TIMING] gemini_stream_initial_call: %.3fs", time.perf_counter() - t0)
    _log_token_usage("stream_initial", response)

    had_tool_calls = False

    for iteration in range(MAX_TOOL_ITERATIONS):
        function_calls = []
        for candidate in response.candidates:
            for part in candidate.content.parts:
                if part.function_call is not None:
                    function_calls.append(part.function_call)

        if not function_calls:
            break

        had_tool_calls = True
        logger.info("[TIMING] --- stream tool iteration %d: %d call(s) ---", iteration, len(function_calls))

        function_responses = []
        fc_data = []
        fr_data = []

        for fc in function_calls:
            fn_name = fc.name
            fn_args = dict(fc.args) if fc.args else {}

            # Yield status event so the UI knows what is happening
            status_label = _TOOL_STATUS_LABELS.get(fn_name, f"Running {fn_name}...")
            yield {"type": "status", "data": status_label}
            await asyncio.sleep(0)  # Flush SSE before blocking handler

            logger.info("[process_message_stream] Calling tool: %s(%s)", fn_name, fn_args)
            fc_data.append({"name": fn_name, "args": fn_args})

            t0 = time.perf_counter()
            handler = TOOL_HANDLERS.get(fn_name)
            if handler:
                result = handler(db, user_id, fn_args)
            else:
                result = {"error": f"Unknown function: {fn_name}"}
            logger.info("[TIMING] stream_tool_%s: %.3fs", fn_name, time.perf_counter() - t0)

            # Collect WebSocket events from tool results
            if isinstance(result, dict) and "_ws_event" in result:
                ws_events.append((result.pop("_ws_event"), result.pop("_ws_data")))

            fr_data.append({"name": fn_name, "result": result})
            tool_call_log.append({"name": fn_name, "args": fn_args, "result": result})

            safe_result = _json_safe(result)
            function_responses.append(
                genai_types.Part(
                    function_response=genai_types.FunctionResponse(
                        name=fn_name,
                        response=safe_result,
                    )
                )
            )

            # Yield tool_call event
            yield {"type": "tool_call", "data": {"name": fn_name, "args": fn_args}}

        # Save function call/result message
        conversation_service.add_message(
            db,
            conversation_id=conversation_id,
            user_id=user_id,
            role=MessageRole.ASSISTANT,
            function_calls=json.dumps(fc_data),
            function_results=json.dumps(fr_data),
        )

        # Append model's response and function results to contents
        contents.append(response.candidates[0].content)
        contents.append(genai_types.Content(
            role="user",
            parts=function_responses,
        ))

        # Non-streaming follow-up call (need full response to check for more tool calls)
        t0 = time.perf_counter()
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            logger.info("[TIMING] gemini_stream_followup (iter %d): %.3fs", iteration, time.perf_counter() - t0)
            _log_token_usage(f"stream_followup_{iteration}", response)
        except Exception as e:
            logger.info("[TIMING] gemini_stream_followup (iter %d, FAILED): %.3fs", iteration, time.perf_counter() - t0)
            if "MALFORMED_FUNCTION_CALL" in str(e) or "StopCandidate" in str(e):
                logger.warning("[process_message_stream] Function call error: %s", e)
                fallback = "I used the tools you asked for but couldn't finish a full reply. Check your dashboard for updates."
                conversation_service.add_message(
                    db,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    role=MessageRole.ASSISTANT,
                    content=fallback,
                )
                yield {"type": "text", "data": fallback}
                yield {"type": "done", "data": {
                    "conversation_id": conversation_id,
                    "ws_events": [(et, ed) for et, ed in ws_events],
                }}
                return
            raise

    # 6b. If tool iterations exhausted and last response is still a tool call,
    # force a text-only summary from Gemini.
    if had_tool_calls:
        last_has_tool_calls = any(
            part.function_call is not None
            for candidate in response.candidates
            for part in candidate.content.parts
        )
        if last_has_tool_calls:
            logger.warning(
                "[process_message_stream] Exhausted %d iterations, forcing text-only response",
                MAX_TOOL_ITERATIONS,
            )
            yield {"type": "status", "data": "Finishing up..."}
            await asyncio.sleep(0)

            contents.append(response.candidates[0].content)
            contents.append(genai_types.Content(
                role="user",
                parts=[genai_types.Part(
                    text="Summarize what you just did. Do not call any more tools."
                )],
            ))

            no_tools_config = genai_types.GenerateContentConfig(
                system_instruction=static_instruction,
                safety_settings=_SAFETY_SETTINGS,
            )
            if thinking_config is not None:
                no_tools_config = genai_types.GenerateContentConfig(
                    system_instruction=static_instruction,
                    safety_settings=_SAFETY_SETTINGS,
                    thinking_config=thinking_config,
                )

            t0 = time.perf_counter()
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=no_tools_config,
            )
            logger.info("[TIMING] gemini_forced_text_call: %.3fs", time.perf_counter() - t0)
            _log_token_usage("forced_text", response)

    # 7. Stream the final response
    #
    # If tool calls happened, we already have the final non-streaming response
    # from the last follow-up call. We use that directly.
    # If NO tool calls happened, we also already have the response from the
    # initial call.
    #
    # For true streaming: make one more streaming call without tools to get
    # the final text streamed. This only benefits messages that had tool calls
    # (the response after tools is the interesting one to stream).
    # For no-tool messages, we stream the already-obtained response.

    final_text = ""
    thinking_text = ""

    if had_tool_calls:
        # We have the final response from the tool loop — try to stream it
        # by making a final streaming call. Build a config without tools
        # so Gemini just generates the final text response.
        #
        # Append the last non-streaming response to contents so context is
        # preserved, then make a streaming call asking for the summary.
        try:
            # Extract text from the non-streaming response first
            for candidate in response.candidates:
                for part in candidate.content.parts:
                    if hasattr(part, "thought") and part.thought:
                        if part.text:
                            thinking_text += part.text
                    elif hasattr(part, "text") and part.text:
                        final_text += part.text

            # Yield thinking if present
            if thinking_text:
                yield {"type": "thinking", "data": thinking_text}

            if final_text:
                # Stream the already-obtained text in real chunks
                # (sentence boundaries for natural feel)
                for chunk in _split_into_chunks(final_text):
                    yield {"type": "text", "data": chunk}
                    await asyncio.sleep(0.03)
            else:
                final_text = "I processed your request but don't have additional comments."
                yield {"type": "text", "data": final_text}

        except Exception as e:
            logger.warning("[process_message_stream] Streaming extraction failed: %s", e)
            final_text = final_text or "I processed your request but don't have additional comments."
            yield {"type": "text", "data": final_text}
    else:
        # No tool calls — stream the initial response using generate_content_stream
        # Rebuild contents for a streaming call
        try:
            t0 = time.perf_counter()
            stream_response = client.models.generate_content_stream(
                model=model_name,
                contents=contents,
                config=config,
            )
            for chunk in stream_response:
                if not chunk.candidates:
                    continue
                for part in chunk.candidates[0].content.parts:
                    if hasattr(part, "thought") and part.thought:
                        if part.text:
                            thinking_text += part.text
                            yield {"type": "thinking", "data": part.text}
                    elif hasattr(part, "text") and part.text:
                        final_text += part.text
                        yield {"type": "text", "data": part.text}

                # Log token usage from the final chunk
                _log_token_usage("stream_final", chunk)

            logger.info("[TIMING] gemini_stream_final: %.3fs", time.perf_counter() - t0)

        except Exception as e:
            logger.warning("[process_message_stream] True streaming failed, using fallback: %s", e)
            # Fallback: use the non-streaming response we already have
            for candidate in response.candidates:
                for part in candidate.content.parts:
                    if hasattr(part, "thought") and part.thought:
                        if part.text:
                            thinking_text += part.text
                    elif hasattr(part, "text") and part.text:
                        final_text += part.text
            if thinking_text:
                yield {"type": "thinking", "data": thinking_text}
            if final_text:
                for chunk in _split_into_chunks(final_text):
                    yield {"type": "text", "data": chunk}
                    await asyncio.sleep(0.03)

    if not final_text:
        final_text = "I processed your request but don't have additional comments."
        yield {"type": "text", "data": final_text}

    logger.info("[process_message_stream] Final response: %r", final_text[:200])

    # 8. Save assistant response to DB
    conversation_service.add_message(
        db,
        conversation_id=conversation_id,
        user_id=user_id,
        role=MessageRole.ASSISTANT,
        content=final_text,
        thinking=thinking_text or None,
    )

    # 9. Generate suggested actions from tool call results
    suggested_actions = _build_suggested_actions(tool_call_log)
    logger.info("[process_message_stream] Suggested actions: %d", len(suggested_actions))

    logger.info("[TIMING] process_message_stream TOTAL: %.3fs", time.perf_counter() - t_start)

    # 10. Yield done event with conversation_id, ws_events, and suggested_actions
    yield {"type": "done", "data": {
        "conversation_id": conversation_id,
        "ws_events": [(et, ed) for et, ed in ws_events],
        "suggested_actions": [a.model_dump() for a in suggested_actions],
    }}


def _split_into_chunks(text: str, target_size: int = 40) -> list[str]:
    """Split text into natural chunks for progressive rendering.

    Tries to break at sentence/clause boundaries rather than arbitrary
    character positions.
    """
    if len(text) <= target_size:
        return [text]

    chunks: list[str] = []
    pos = 0
    while pos < len(text):
        end = min(pos + target_size, len(text))
        if end < len(text):
            # Try to find a sentence/clause boundary near the target
            for delim in (". ", "! ", "? ", ", ", "; ", " "):
                boundary = text.rfind(delim, pos, end + 10)
                if boundary > pos:
                    end = boundary + len(delim)
                    break
        chunks.append(text[pos:end])
        pos = end

    return chunks
