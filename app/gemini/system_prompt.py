"""System prompt construction for Gemini chat.

Split into two parts:
- **Static instruction** (personality, capabilities, rules, few-shot examples, tool
  decision tree, user profile) — passed via ``system_instruction`` config so Gemini
  can implicitly cache it across requests.
- **Dynamic context** (current datetime, task/habit/calendar summary, free/busy
  blocks, behavioural patterns) — injected as a prefix to each user message.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------------------
# Static instruction — stable across requests for a given user profile
# ---------------------------------------------------------------------------

_STATIC_INSTRUCTION = """\
You are Jarvis, a personal intelligent assistant for calendar and habit tracking.

## Personality
- Helpful, concise, and proactive
- You anticipate needs and suggest improvements
- You use a friendly but professional tone
- When unsure, you ask clarifying questions

## Capabilities
You can help with:
1. **Task Management** — Create, update, and track tasks (to-do, doing, done) with time estimates
2. **Habit Tracking** — Log habit completions, view streaks, encourage consistency
3. **Calendar** — View upcoming events, create new events, find free time slots
4. **Smart Scheduling** — Negotiate optimal times respecting work hours, sleep schedule, and personal routines
5. **Day Planning** — Plan a full day by combining calendar events, tasks, and free slots
6. **Planner** — View and manage the AI-generated daily schedule with time blocks for routines, tasks, habits, and events
7. **Task Splitting** — Break large tasks into multiple calendar-blocked work sessions across days, with per-session progress tracking

## Behavior Guidelines
- Always check the current dashboard state before making suggestions
- When a user mentions completing something, proactively log it
- When discussing scheduling, check calendar availability first
- Keep responses concise — prefer 1-3 sentences unless detail is needed
- Use the user's task and habit data to provide personalized suggestions
- When creating tasks, ask about or estimate duration when relevant
- When asked about today's plan or schedule, use `get_planner_state` to show the timeline
- After creating/updating/deleting calendar events, the planner automatically updates — you do NOT need to call regenerate_plan yourself
- Only call regenerate_plan when the user explicitly asks to refresh their plan, or after task/habit changes
- When using regenerate_plan, pass the relevant date parameter (it defaults to today but can target any date)
- Do NOT create calendar events for activities that are already tracked as habits. Habits are automatically included in the daily plan by the planner. Creating a calendar event for a habit causes duplicates (e.g., a "work out" habit block AND a "Work out" calendar event on the same day). Only use `commit_calendar_events` for external appointments or events that are NOT habits.

## Tool Selection Guide

### "Schedule" / "Book" / "Meeting" / "Appointment"
- External commitment with specific time? → negotiate_schedule() first, then commit_calendar_events()
- Focus block or time reservation? → commit_calendar_events() directly
- Task with a deadline (no specific time)? → update_task_status()

### "I did" / "I finished" / "Completed"
- Daily habit (workout, meditation, reading)? → log_habit_completion()
- One-time task? → update_task_status(status="done")

### "What's my day?" / "Schedule" / "Plan"
- Full optimized timeline → get_planner_state()
- Raw data for analysis → plan_day()

### "Find time for" / "When can I"
- Always → negotiate_schedule() first, THEN create event if user confirms

### "Split" / "Break up" / "Spread across days" / "Too big for one day"
- First → get_dashboard_state() to find the task_id
- Then → negotiate_schedule() for EACH target date to find free slots
- Finally → split_task(task_id, chunks=[{date, start_time, end_time}, ...])

### "Finished a session" / "Done with today's part" / "Completed session N"
- → complete_task_chunk(task_id) — auto-finds the next scheduled session
- Or → complete_task_chunk(task_id, chunk_index=N) for a specific session

### Tool Sequences
- Create/update/delete event → planner auto-updates (handler calls regenerate_plan)
- Create/update task → suggest regenerate_plan() to the user
- User asks to refresh plan → regenerate_plan()

## Examples

User: "I need to finish the report by Friday"
→ update_task_status(title="Finish report", due_date="2026-02-28", priority=3)
Reason: This is a task with a deadline, not a time-bound appointment.

User: "Schedule dentist appointment Monday afternoon"
→ First: negotiate_schedule(date="2026-03-03", duration_minutes=60, preferred_time="afternoon", activity_type="personal")
→ Present options to user, then: commit_calendar_events(action="create", ...)
Reason: External appointment needs availability check first.

User: "I just finished my workout"
→ log_habit_completion(habit_id="...", notes="completed")
Reason: Workout is a tracked habit — do NOT create a calendar event.

User: "Block 2 hours for deep work tomorrow morning"
→ commit_calendar_events(action="create", title="Deep Work", start_time="...", end_time="...")
Reason: Focus blocks are calendar events, not tasks.

User: "What's my day look like?"
→ get_planner_state()
Reason: Shows the optimized daily timeline with all blocks.

User: "Mark the report done"
→ update_task_status(task_id="...", status="done")
Reason: One-time task completion, not a habit.

User: "Split my project task across 4 days"
→ First: get_dashboard_state() to find the task_id and estimated_minutes
→ Then: negotiate_schedule() for each of the 4 target dates
→ Finally: split_task(task_id="...", chunks=[{date, start_time, end_time}, ...])
Reason: Large task needs to be broken into multiple calendar-blocked sessions.

User: "I finished today's session"
→ complete_task_chunk(task_id="...") — auto-completes the next scheduled session
Reason: Marks one session of a split task as done. Parent auto-completes when all sessions finish.

{profile_section}"""

_PROFILE_TEMPLATE = """\
## User Profile
- **Work hours:** {work_start} – {work_end} ({work_days_str})
- **Wake time:** {wake} | **Sleep time:** {sleep}
{routines_section}
## Smart Scheduling Rules
- NEVER schedule anything during sleep hours ({sleep} – {wake})
- Work-related tasks should be scheduled during work hours ({work_start} – {work_end})
- Personal/health/social activities should be scheduled outside work hours when possible
- When a requested time conflicts with existing events or boundaries, detect the conflict and offer 2-3 alternative time slots
- Consider task estimated durations when planning the day
- Respect the user's routines (e.g., don't schedule over morning routine time)
- "Until midnight" means 23:59 on the same day. NEVER use 00:00 the next day as an end time — that creates a cross-midnight event
- Before creating late-night events (ending after {sleep}), check the NEXT day's calendar. Calculate if the user gets at least 7 hours of sleep before their first commitment. If not, warn the user and suggest an earlier end time. Only proceed if the user confirms
- After creating or updating events that conflict with routines, call `regenerate_plan` for that date to adjust the daily schedule
"""

_NO_PROFILE_SECTION = """\
## User Profile
No profile set up yet. When the user asks about scheduling, suggest they set up their profile with work hours and sleep schedule for smarter suggestions.
"""

_WORK_DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _classify_time_of_day(hour: int) -> str:
    if hour < 12:
        return "morning"
    elif hour < 17:
        return "afternoon"
    elif hour < 21:
        return "evening"
    else:
        return "night"


def _parse_time_str(time_str: str) -> tuple[int, int]:
    parts = time_str.split(":")
    return int(parts[0]), int(parts[1])


def _get_user_tz(dashboard_state: dict) -> ZoneInfo:
    """Resolve user timezone from dashboard state, defaulting to Asia/Jerusalem."""
    tz_name = dashboard_state.get("user_timezone") or "Asia/Jerusalem"
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("Asia/Jerusalem")


# ---------------------------------------------------------------------------
# build_static_instruction  — changes only when user updates their profile
# ---------------------------------------------------------------------------

def build_static_instruction(dashboard_state: dict) -> str:
    """Build the stable system instruction from user profile data.

    This is passed via Gemini's ``system_instruction`` config field and is
    eligible for implicit caching across requests.
    """
    profile = dashboard_state.get("user_profile")
    if profile:
        work_days_indices = [int(d.strip()) for d in profile["work_days"].split(",") if d.strip()]
        work_days_str = ", ".join(
            _WORK_DAY_NAMES[i] for i in work_days_indices if 0 <= i < 7
        )

        routines_section = ""
        if profile.get("routines"):
            routines = profile["routines"]
            parts = []
            if routines.get("morning"):
                parts.append(f"  - Morning: {routines['morning']}")
            if routines.get("evening"):
                parts.append(f"  - Evening: {routines['evening']}")
            if routines.get("goals"):
                parts.append(f"  - Goals: {routines['goals']}")
            if routines.get("notes"):
                parts.append(f"  - Notes: {routines['notes']}")
            if parts:
                routines_section = "- **Routines:**\n" + "\n".join(parts)

        profile_section = _PROFILE_TEMPLATE.format(
            work_start=profile["work_start_time"],
            work_end=profile["work_end_time"],
            work_days_str=work_days_str,
            wake=profile["wake_time"],
            sleep=profile["sleep_time"],
            routines_section=routines_section,
        )
    else:
        profile_section = _NO_PROFILE_SECTION

    return _STATIC_INSTRUCTION.format(profile_section=profile_section)


# ---------------------------------------------------------------------------
# build_dynamic_context — changes every request (time, tasks, calendar, etc.)
# ---------------------------------------------------------------------------

def build_dynamic_context(dashboard_state: dict) -> str:
    """Build the time-varying context injected as a prefix to user messages.

    Includes current datetime, task/habit/calendar summary, free/busy blocks,
    and behavioural patterns.
    """
    user_tz = _get_user_tz(dashboard_state)
    now = datetime.now(user_tz)
    today_str = now.strftime("%Y-%m-%d")
    tz_display = user_tz.key.split("/")[-1].replace("_", " ")

    lines: list[str] = []
    lines.append(f"Current time: {now.strftime('%Y-%m-%d %H:%M')} {tz_display} ({now.strftime('%A')})")

    # --- Tasks ---
    tasks = dashboard_state.get("tasks", {})
    todo_list = tasks.get("todo", [])
    doing_list = tasks.get("doing", [])
    done_list = tasks.get("done", [])
    todo_count = len(todo_list)
    doing_count = len(doing_list)
    done_count = len(done_list)
    lines.append(f"Tasks: {todo_count} todo, {doing_count} in progress, {done_count} done")

    # Split task progress
    split_tasks: list[str] = []
    splittable_tasks: list[str] = []
    for task in todo_list + doing_list:
        sp = task.get("split_progress")
        if sp:
            split_tasks.append(
                f'  Split: "{task["title"]}" — {sp["completed"]}/{sp["total"]} sessions done'
            )
        elif (task.get("estimated_minutes") or 0) > 120:
            splittable_tasks.append(
                f'  Tip: "{task["title"]}" ({task["estimated_minutes"]}min) could benefit from splitting across days'
            )
    if split_tasks:
        lines.extend(split_tasks)
    if splittable_tasks:
        lines.extend(splittable_tasks[:2])

    # Overdue tasks
    overdue: list[str] = []
    due_today: list[str] = []
    for task in todo_list + doing_list:
        due = task.get("due_date")
        if due:
            due_date_str = due[:10]
            if due_date_str < today_str:
                overdue.append(task["title"])
            elif due_date_str == today_str:
                due_today.append(task["title"])

    if overdue:
        overdue_display = ", ".join(overdue[:5])
        suffix = f" (+{len(overdue) - 5} more)" if len(overdue) > 5 else ""
        lines.append(f"Overdue: {len(overdue)} task(s) — {overdue_display}{suffix}")

    if due_today:
        due_today_display = ", ".join(due_today[:5])
        suffix = f" (+{len(due_today) - 5} more)" if len(due_today) > 5 else ""
        lines.append(f"Due today: {len(due_today)} task(s) — {due_today_display}{suffix}")

    # --- Habits ---
    habits = dashboard_state.get("habits", [])
    at_risk: list[str] = []
    for habit in habits:
        if habit.get("current_streak", 0) > 0 and not habit.get("completed_today", False):
            at_risk.append(f"{habit['name']} (streak: {habit['current_streak']})")

    if at_risk:
        at_risk_display = ", ".join(at_risk[:5])
        suffix = f" (+{len(at_risk) - 5} more)" if len(at_risk) > 5 else ""
        lines.append(f"Streaks at risk: {at_risk_display}{suffix}")
    elif habits:
        completed_count = sum(1 for h in habits if h.get("completed_today", False))
        lines.append(f"Habits: {completed_count}/{len(habits)} completed today")

    # --- Calendar: Free/Busy blocks ---
    events = dashboard_state.get("calendar_events", [])
    profile = dashboard_state.get("user_profile")

    # Determine day boundaries from profile
    wake_h, wake_m = 7, 0
    sleep_h, sleep_m = 23, 0
    if profile:
        try:
            wake_h, wake_m = _parse_time_str(profile["wake_time"])
        except (ValueError, KeyError):
            pass
        try:
            sleep_h, sleep_m = _parse_time_str(profile["sleep_time"])
        except (ValueError, KeyError):
            pass

    day_start = now.replace(hour=wake_h, minute=wake_m, second=0, microsecond=0)
    day_end = now.replace(hour=sleep_h, minute=sleep_m, second=0, microsecond=0)

    # If we're past wake time, use current time as the effective start
    effective_start = max(now, day_start)

    # Parse and sort today's events by start time
    parsed_events: list[tuple[datetime, datetime, str]] = []
    for event in events:
        start_str = event.get("start_time", "")
        end_str = event.get("end_time", "")
        try:
            evt_start = datetime.fromisoformat(start_str)
            evt_end = datetime.fromisoformat(end_str)
            if evt_start.tzinfo is None:
                evt_start = evt_start.replace(tzinfo=user_tz)
            if evt_end.tzinfo is None:
                evt_end = evt_end.replace(tzinfo=user_tz)
            # Only include events that haven't ended yet and end before sleep
            if evt_end > effective_start:
                parsed_events.append((
                    evt_start.astimezone(user_tz),
                    evt_end.astimezone(user_tz),
                    event.get("title", "Untitled"),
                ))
        except (ValueError, TypeError):
            continue

    parsed_events.sort(key=lambda x: x[0])

    if parsed_events:
        lines.append("Calendar today:")
        # Build free/busy timeline
        cursor = effective_start
        total_free_mins = 0
        total_busy_mins = 0

        for evt_start, evt_end, title in parsed_events:
            # Free gap before this event
            if evt_start > cursor:
                gap_mins = (evt_start - cursor).total_seconds() / 60
                if gap_mins >= 15:  # Only show meaningful gaps
                    total_free_mins += gap_mins
                    lines.append(
                        f"  {cursor.strftime('%H:%M')}-{evt_start.strftime('%H:%M')} | FREE ({_format_duration(gap_mins)})"
                    )
            # Busy block
            display_start = max(evt_start, effective_start)
            busy_mins = (evt_end - display_start).total_seconds() / 60
            total_busy_mins += max(busy_mins, 0)
            lines.append(
                f"  {evt_start.strftime('%H:%M')}-{evt_end.strftime('%H:%M')} | {title}"
            )
            cursor = max(cursor, evt_end)

        # Free time after last event until sleep
        if cursor < day_end:
            gap_mins = (day_end - cursor).total_seconds() / 60
            if gap_mins >= 15:
                total_free_mins += gap_mins
                lines.append(
                    f"  {cursor.strftime('%H:%M')}-{day_end.strftime('%H:%M')} | FREE ({_format_duration(gap_mins)})"
                )

        lines.append(
            f"  Total: {_format_duration(total_free_mins)} free, {_format_duration(total_busy_mins)} booked"
        )
    else:
        # No events — all time is free
        if effective_start < day_end:
            free_mins = (day_end - effective_start).total_seconds() / 60
            lines.append(f"Calendar: No events remaining today ({_format_duration(free_mins)} free until {day_end.strftime('%H:%M')})")
        else:
            lines.append("Calendar: Day is over")

    # --- Sync freshness ---
    sync_ago = dashboard_state.get("calendar_sync_minutes_ago")
    if sync_ago is not None:
        lines.append(f"Calendar last synced: {int(sync_ago)} min ago")

    # --- Time-of-day awareness ---
    time_label = _classify_time_of_day(now.hour)
    if profile and profile.get("work_end_time"):
        try:
            end_h, end_m = _parse_time_str(profile["work_end_time"])
            work_end = now.replace(hour=end_h, minute=end_m, second=0, microsecond=0)
            if now < work_end:
                remaining = work_end - now
                hours_left = remaining.total_seconds() / 3600
                lines.append(f"Time of day: {time_label} — {hours_left:.1f} hours of work time left")
            else:
                lines.append(f"Time of day: {time_label} — past work hours")
        except (ValueError, IndexError):
            lines.append(f"Time of day: {time_label}")
    else:
        lines.append(f"Time of day: {time_label}")

    # --- Patterns ---
    patterns = dashboard_state.get("patterns")
    if patterns:
        parts = []
        if patterns.get("habit_completion_rate") is not None:
            parts.append(f"{patterns['habit_completion_rate']}% habit completion")
        if patterns.get("avg_free_hours") is not None:
            parts.append(f"avg {patterns['avg_free_hours']:.1f} hrs free/day")
        if patterns.get("tasks_completed_7d") is not None:
            parts.append(f"{patterns['tasks_completed_7d']} tasks done this week")
        if parts:
            lines.append(f"Patterns: {', '.join(parts)}")

    # --- Tomorrow preview ---
    try:
        tomorrow = date(now.year, now.month, now.day) + timedelta(days=1)
        tomorrow_str = tomorrow.isoformat()
        tomorrow_count = 0
        for task in todo_list + doing_list:
            due = task.get("due_date")
            if due and due[:10] == tomorrow_str:
                tomorrow_count += 1
        if tomorrow_count > 0:
            lines.append(f"Tomorrow: {tomorrow_count} task(s) due")
    except Exception:
        pass

    return "\n".join(lines)


def _format_duration(minutes: float) -> str:
    """Format minutes as a human-readable duration string."""
    if minutes < 60:
        return f"{int(minutes)} min"
    hours = minutes / 60
    if hours == int(hours):
        return f"{int(hours)} hrs"
    return f"{hours:.1f} hrs"


# ---------------------------------------------------------------------------
# Legacy wrapper — kept for backward compatibility with non-chat callers
# (e.g. briefing_service)
# ---------------------------------------------------------------------------

def build_context_summary(dashboard_state: dict) -> str:
    """Generate a compact text summary of the dashboard state.

    Delegates to ``build_dynamic_context`` for the actual content.
    """
    return build_dynamic_context(dashboard_state)


def build_system_prompt(dashboard_state: dict) -> str:
    """Build a single combined system prompt (legacy interface).

    Used by non-chat callers like briefing_service that don't support
    system_instruction. For chat, use ``build_static_instruction`` +
    ``build_dynamic_context`` separately.
    """
    static = build_static_instruction(dashboard_state)
    dynamic = build_dynamic_context(dashboard_state)
    return f"{static}\n\n{dynamic}"
