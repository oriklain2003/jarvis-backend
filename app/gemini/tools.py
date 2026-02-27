from google.genai import types

FunctionDeclaration = types.FunctionDeclaration
Tool = types.Tool

get_dashboard_state = FunctionDeclaration(
    name="get_dashboard_state",
    description="Get the current state of the user's dashboard. Call this FIRST when you need to understand the user's current situation before making changes. Returns tasks grouped by status, active habits with completions, and calendar overview.",
    parameters={
        "type": "object",
        "properties": {},
        "required": [],
    },
)

update_task_status = FunctionDeclaration(
    name="update_task_status",
    description="Create a new task or update an existing task's status, title, description, priority, or due date. Use this for work items with deadlines. For time-bound appointments, use commit_calendar_events instead. When creating: omit task_id. When updating: task_id is required.",
    parameters={
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "description": "ID of existing task to update. Omit to create a new task.",
            },
            "title": {
                "type": "string",
                "description": "Task title. Required when creating a new task.",
            },
            "status": {
                "type": "string",
                "enum": ["todo", "doing", "done"],
                "description": "Task status.",
            },
            "description": {
                "type": "string",
                "description": "Task description.",
            },
            "priority": {
                "type": "integer",
                "description": "Priority level 0-5 (0=none, 5=urgent).",
            },
            "due_date": {
                "type": "string",
                "description": "Due date in YYYY-MM-DD format.",
            },
            "estimated_minutes": {
                "type": "integer",
                "description": "Estimated duration in minutes (1-1440).",
            },
            "actual_minutes": {
                "type": "integer",
                "description": "Actual duration in minutes (for completed tasks).",
            },
        },
        "required": [],
    },
)

log_habit_completion = FunctionDeclaration(
    name="log_habit_completion",
    description="Record that a habit was completed today. Triggers streak recomputation. Use this for recurring daily habits (workout, meditation, reading). For one-time tasks, use update_task_status instead.",
    parameters={
        "type": "object",
        "properties": {
            "habit_id": {
                "type": "string",
                "description": "ID of the habit to mark as completed.",
            },
            "notes": {
                "type": "string",
                "description": "Optional notes about the completion.",
            },
        },
        "required": ["habit_id"],
    },
)

get_calendar_events = FunctionDeclaration(
    name="get_calendar_events",
    description="Get calendar events for a date range from the local cache. Returns event details including title, times, and location.",
    parameters={
        "type": "object",
        "properties": {
            "start_date": {
                "type": "string",
                "description": "Start date in YYYY-MM-DD format.",
            },
            "end_date": {
                "type": "string",
                "description": "End date in YYYY-MM-DD format.",
            },
        },
        "required": ["start_date", "end_date"],
    },
)

commit_calendar_events = FunctionDeclaration(
    name="commit_calendar_events",
    description="Create, update, or delete a Google Calendar event. For external appointments and time blocks ONLY. Do NOT create events for habits (they are tracked in the planner as habit blocks). Always include timezone offset in start_time and end_time.",
    parameters={
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["create", "update", "delete"],
                "description": "The action to perform.",
            },
            "event_id": {
                "type": "string",
                "description": "Google event ID. Required for update and delete.",
            },
            "title": {
                "type": "string",
                "description": "Event title. Required for create.",
            },
            "start_time": {
                "type": "string",
                "description": "Start time in ISO 8601 format with the user's local timezone offset (e.g., '2026-02-27T21:30:00+02:00'). Do NOT use UTC (Z suffix) — always use the user's local timezone offset.",
            },
            "end_time": {
                "type": "string",
                "description": "End time in ISO 8601 format with the user's local timezone offset (e.g., '2026-02-27T23:00:00+02:00'). Do NOT use UTC (Z suffix) — always use the user's local timezone offset.",
            },
            "description": {
                "type": "string",
                "description": "Event description.",
            },
            "location": {
                "type": "string",
                "description": "Event location.",
            },
        },
        "required": ["action"],
    },
)

negotiate_schedule = FunctionDeclaration(
    name="negotiate_schedule",
    description="Find available time slots on a given date. Always call this BEFORE commit_calendar_events for appointments that need availability checking. Uses the user's profile (work hours, sleep schedule) to determine boundaries.",
    parameters={
        "type": "object",
        "properties": {
            "date": {
                "type": "string",
                "description": "Date to check in YYYY-MM-DD format.",
            },
            "duration_minutes": {
                "type": "integer",
                "description": "How many minutes the activity needs.",
            },
            "preferred_time": {
                "type": "string",
                "enum": ["morning", "afternoon", "evening"],
                "description": "Preferred time of day.",
            },
            "activity_type": {
                "type": "string",
                "enum": ["work", "personal", "health", "social"],
                "description": "Type of activity — determines whether to search within or outside work hours.",
            },
        },
        "required": ["date", "duration_minutes"],
    },
)

plan_day = FunctionDeclaration(
    name="plan_day",
    description="Get raw day data (calendar events, pending tasks with durations, free time slots, feasibility) for analysis. For the optimized daily timeline, use get_planner_state instead.",
    parameters={
        "type": "object",
        "properties": {
            "date": {
                "type": "string",
                "description": "Date to plan in YYYY-MM-DD format.",
            },
        },
        "required": ["date"],
    },
)

get_planner_state = FunctionDeclaration(
    name="get_planner_state",
    description="Get the AI-generated daily plan for a specific date. Use this when the user asks about their schedule, plan, timeline, or what's coming up. Shows all blocks: routines, calendar events, tasks, habits, work hours, free time. Different from plan_day() which shows raw unscheduled data.",
    parameters={
        "type": "object",
        "properties": {
            "date": {
                "type": "string",
                "description": "Date to get the plan for in YYYY-MM-DD format. Defaults to today if not specified.",
            },
        },
        "required": [],
    },
)

regenerate_plan = FunctionDeclaration(
    name="regenerate_plan",
    description="Trigger regeneration of the AI daily plan for a specific date. Only call this when the user explicitly asks to refresh their plan, or after task/habit changes. Calendar event changes auto-trigger regeneration.",
    parameters={
        "type": "object",
        "properties": {
            "date": {
                "type": "string",
                "description": "Date to regenerate the plan for in YYYY-MM-DD format. Defaults to today if not specified.",
            },
            "reason": {
                "type": "string",
                "description": "Brief reason for regeneration (e.g., 'task added', 'user requested').",
            },
        },
        "required": [],
    },
)

split_task = FunctionDeclaration(
    name="split_task",
    description=(
        "Split a large task into multiple calendar-blocked work sessions across different days. "
        "Before calling this, you MUST: 1) call get_dashboard_state to get the task_id, "
        "2) call negotiate_schedule for EACH target date to find available time slots. "
        "Each chunk creates a Google Calendar event and tracks completion progress. "
        "The parent task auto-completes when all sessions are finished."
    ),
    parameters={
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "description": "ID of the existing task to split.",
            },
            "chunks": {
                "type": "array",
                "description": "Array of work sessions to create (2-10 chunks).",
                "items": {
                    "type": "object",
                    "properties": {
                        "date": {
                            "type": "string",
                            "description": "Date for this session in YYYY-MM-DD format.",
                        },
                        "start_time": {
                            "type": "string",
                            "description": "Start time in ISO 8601 format with timezone offset (e.g., '2026-02-28T09:00:00+02:00').",
                        },
                        "end_time": {
                            "type": "string",
                            "description": "End time in ISO 8601 format with timezone offset (e.g., '2026-02-28T10:00:00+02:00').",
                        },
                    },
                    "required": ["date", "start_time", "end_time"],
                },
            },
        },
        "required": ["task_id", "chunks"],
    },
)

complete_task_chunk = FunctionDeclaration(
    name="complete_task_chunk",
    description=(
        "Mark a session of a split task as completed. "
        "If chunk_index is omitted, completes the next scheduled (uncompleted) session. "
        "When all sessions are done, the parent task auto-completes to 'done'."
    ),
    parameters={
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "description": "ID of the split task.",
            },
            "chunk_index": {
                "type": "integer",
                "description": "0-based index of the specific session to complete. If omitted, completes the next scheduled session.",
            },
        },
        "required": ["task_id"],
    },
)

# Combine all tools into a single Tool object
jarvis_tools = Tool(
    function_declarations=[
        get_dashboard_state,
        update_task_status,
        log_habit_completion,
        get_calendar_events,
        commit_calendar_events,
        negotiate_schedule,
        plan_day,
        get_planner_state,
        regenerate_plan,
        split_task,
        complete_task_chunk,
    ]
)
