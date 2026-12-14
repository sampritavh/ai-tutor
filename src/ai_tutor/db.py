"""SQLite storage. One file, WAL mode, a fresh connection per unit of work."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Iterator

from .config import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('student', 'parent')),
    grade INTEGER,                  -- students only
    pw_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- One row per chapter PDF in the library.
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    sha256 TEXT NOT NULL,
    grade INTEGER NOT NULL DEFAULT 9,
    subject TEXT NOT NULL,          -- math | science | evs | english
    track TEXT NOT NULL,            -- standard | advanced
    chapter_no INTEGER,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'hidden')),
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    page INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_book ON chunks(book_id);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    grade INTEGER NOT NULL DEFAULT 9,
    subject TEXT NOT NULL,
    track TEXT NOT NULL,
    book_id INTEGER REFERENCES books(id),
    title TEXT,
    summary TEXT,
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('student', 'tutor')),
    content TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_conv ON messages(conversation_id, id);

-- A problem the student is working on. The solution never leaves the server.
CREATE TABLE IF NOT EXISTS problems (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    statement TEXT NOT NULL,
    solution TEXT NOT NULL,
    final_answer TEXT NOT NULL,
    hints_given INTEGER NOT NULL DEFAULT 0,
    wrong_attempts INTEGER NOT NULL DEFAULT 0,
    twin_shown INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'solved', 'closed')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flags (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
    message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
    kind TEXT NOT NULL,             -- distress | unsafe | jailbreak | off_topic | leak_blocked
    severity TEXT NOT NULL CHECK (severity IN ('low', 'high')),
    detail TEXT NOT NULL,
    excerpt TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    dismissed_at TEXT
);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    config.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# Columns added after v1. Databases created before then (only grade 9 existed) get them here.
_MIGRATIONS = [
    ("users", "grade", "ALTER TABLE users ADD COLUMN grade INTEGER"),
    ("books", "grade", "ALTER TABLE books ADD COLUMN grade INTEGER NOT NULL DEFAULT 9"),
    ("conversations", "grade", "ALTER TABLE conversations ADD COLUMN grade INTEGER NOT NULL DEFAULT 9"),
]


def init() -> None:
    with tx() as conn:
        conn.executescript(SCHEMA)
        for table, column, sql in _MIGRATIONS:
            if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(sql)
                if table == "users":
                    conn.execute("UPDATE users SET grade = 9 WHERE role = 'student'")


def get_setting(key: str, default: Any = None) -> Any:
    with tx() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def student_setting(user_id: int, key: str, default: Any = None) -> Any:
    """A per-child setting, falling back to the household-wide value from before there were two children."""
    return get_setting(f"{key}:{user_id}", get_setting(key, default))


def set_setting(key: str, value: Any) -> None:
    with tx() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )
