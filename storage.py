"""SQLite persistence for bot users, test results, and resumable progress."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3


def _database_path() -> Path:
    return Path(os.getenv("DATABASE_PATH", "data/bot.sqlite3"))


@contextmanager
def _connection():
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def initialize_database() -> None:
    """Create the database schema if it does not exist yet."""
    with _connection() as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL DEFAULT '',
                full_name TEXT NOT NULL,
                city TEXT NOT NULL,
                registered_at TEXT NOT NULL,
                last_activity_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS test_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(user_id),
                test_key TEXT NOT NULL,
                test_name TEXT NOT NULL,
                score INTEGER NOT NULL CHECK (score >= 0),
                max_score INTEGER NOT NULL CHECK (max_score > 0),
                answers_json TEXT NOT NULL,
                completed_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_test_results_user_id
                ON test_results(user_id);

            CREATE TABLE IF NOT EXISTS user_progress (
                user_id INTEGER PRIMARY KEY,
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            PRAGMA user_version = 1;
            """
        )


def get_user(user_id: int) -> dict | None:
    with _connection() as connection:
        row = connection.execute(
            "SELECT user_id, username, full_name, city FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return dict(row) if row else None


def is_user_registered(user_id: int) -> bool:
    with _connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return row is not None


def touch_user(user_id: int) -> None:
    with _connection() as connection:
        connection.execute(
            "UPDATE users SET last_activity_at = ? WHERE user_id = ?",
            (_utc_now(), user_id),
        )


def save_user(user_id: int, username: str, full_name: str, city: str) -> None:
    now = _utc_now()
    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO users (user_id, username, full_name, city, registered_at, last_activity_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name,
                city = excluded.city,
                last_activity_at = excluded.last_activity_at
            """,
            (user_id, username, full_name, city, now, now),
        )


def load_user_progress(user_id: int) -> dict | None:
    with _connection() as connection:
        row = connection.execute(
            "SELECT state_json FROM user_progress WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return json.loads(row["state_json"]) if row else None


def save_user_progress(user_id: int, state: dict) -> None:
    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO user_progress (user_id, state_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                state_json = excluded.state_json,
                updated_at = excluded.updated_at
            """,
            (user_id, json.dumps(state, ensure_ascii=False), _utc_now()),
        )


def complete_test(
    user_id: int,
    test_key: str,
    test_name: str,
    score: int,
    max_score: int,
    answers: list[bool],
    state: dict,
) -> None:
    now = _utc_now()
    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO test_results (
                user_id, test_key, test_name, score, max_score, answers_json, completed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                test_key,
                test_name,
                score,
                max_score,
                json.dumps(answers),
                now,
            ),
        )
        connection.execute(
            """
            INSERT INTO user_progress (user_id, state_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                state_json = excluded.state_json,
                updated_at = excluded.updated_at
            """,
            (user_id, json.dumps(state, ensure_ascii=False), now),
        )
