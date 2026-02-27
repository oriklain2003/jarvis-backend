"""
One-time migration: copy all data from SQLite (jarvis.db) to PostgreSQL (Supabase).

Usage:
    cd backend
    uv run python scripts/migrate_to_postgres.py

The script:
1. Tests the PostgreSQL connection
2. Creates the schema via Base.metadata.create_all()
3. Copies rows in FK-safe order
4. Stamps alembic_version so future `alembic upgrade head` is a no-op
"""

import sys
from pathlib import Path

# Ensure the backend package is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from app.config import settings
from app.database import Base
from app.models import *  # noqa: F401,F403 — register all models

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SQLITE_URL = "sqlite:///./jarvis.db"
PG_URL = settings.DATABASE_URL
ALEMBIC_HEAD = "9f22e5deda65"

# FK-safe insertion order (parents before children)
TABLE_ORDER = [
    # Level 0 — no FKs
    "users",
    # Level 1 — FK → users only
    "oauth_tokens",
    "user_preferences",
    "user_profiles",
    "tasks",
    "habits",
    "conversations",
    "notifications",
    "calendar_event_cache",
    # Level 2 — FK → level 0 or 1
    "habit_completions",
    "messages",
    "daily_plans",
    # Level 3 — FK → level 2
    "schedule_blocks",
]


def main() -> None:
    if PG_URL.startswith("sqlite"):
        print("ERROR: DATABASE_URL in .env points to SQLite, not PostgreSQL.")
        print(f"  Current value: {PG_URL}")
        sys.exit(1)

    # --- Step 1: Test PostgreSQL connection ---
    print(f"[1/4] Testing PostgreSQL connection...")
    pg_engine = create_engine(PG_URL, pool_pre_ping=True)
    try:
        with pg_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        print("  OK — PostgreSQL is reachable.")
    except Exception as e:
        print(f"  FAILED — cannot connect to PostgreSQL: {e}")
        sys.exit(1)

    # --- Step 2: Create schema on PostgreSQL ---
    print("[2/4] Creating schema on PostgreSQL...")
    Base.metadata.create_all(pg_engine)
    print("  OK — all tables created (or already exist).")

    # --- Step 3: Copy data ---
    print("[3/4] Copying data from SQLite → PostgreSQL...")
    sqlite_engine = create_engine(SQLITE_URL)
    sqlite_inspector = inspect(sqlite_engine)
    pg_inspector = inspect(pg_engine)

    total_copied = 0

    for table_name in TABLE_ORDER:
        # Verify table exists in both databases
        if table_name not in sqlite_inspector.get_table_names():
            print(f"  SKIP {table_name} — not in SQLite")
            continue
        if table_name not in pg_inspector.get_table_names():
            print(f"  SKIP {table_name} — not in PostgreSQL")
            continue

        table = Base.metadata.tables[table_name]

        # Read all rows from SQLite
        with Session(sqlite_engine) as src:
            rows = src.execute(table.select()).mappings().all()

        if not rows:
            print(f"  {table_name}: 0 rows (empty)")
            continue

        # Check if PG table already has data
        with Session(pg_engine) as dst:
            pg_count = dst.execute(
                text(f"SELECT COUNT(*) FROM {table_name}")
            ).scalar()
            if pg_count > 0:
                print(f"  {table_name}: SKIP — already has {pg_count} rows in PostgreSQL")
                continue

        # Insert into PostgreSQL
        with Session(pg_engine) as dst:
            dst.execute(table.insert(), [dict(row) for row in rows])
            dst.commit()

        print(f"  {table_name}: {len(rows)} rows copied")
        total_copied += len(rows)

    print(f"  Total: {total_copied} rows copied.")

    # --- Step 4: Stamp alembic version ---
    print(f"[4/4] Stamping alembic_version = {ALEMBIC_HEAD}...")
    with Session(pg_engine) as session:
        # Create alembic_version table if it doesn't exist
        session.execute(text(
            "CREATE TABLE IF NOT EXISTS alembic_version ("
            "  version_num VARCHAR(32) NOT NULL, "
            "  CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)"
            ")"
        ))
        # Check if already stamped
        existing = session.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar()
        if existing:
            print(f"  Already stamped: {existing}")
        else:
            session.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:v)"),
                {"v": ALEMBIC_HEAD},
            )
            print(f"  OK — stamped {ALEMBIC_HEAD}")
        session.commit()

    print("\nMigration complete!")
    pg_engine.dispose()
    sqlite_engine.dispose()


if __name__ == "__main__":
    main()
