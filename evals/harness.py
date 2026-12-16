"""Shared setup for evals: a throwaway copy of the real library DB with a test student."""

import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

REAL_DB = Path.home() / ".ai-tutor" / "tutor.db"
_tmp = Path(tempfile.mkdtemp(prefix="tutor-eval-"))
os.environ["TUTOR_DATA_DIR"] = str(_tmp)

# Copy only the library (books + chunks) so evals never touch real conversations.
src = sqlite3.connect(REAL_DB)
src.execute("PRAGMA wal_checkpoint(FULL)")
src.close()
shutil.copy(REAL_DB, _tmp / "tutor.db")

from ai_tutor import auth, db, notify  # noqa: E402

db.init()
with db.tx() as conn:
    for table in ("flags", "questions", "papers", "messages", "problems", "conversations", "users", "settings"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("UPDATE books SET status = 'approved'")
auth.upsert_user("evalstudent", "student", "not-a-real-password", grade=9, pronoun="she")
db.set_setting("ntfy_enabled", False)
notify.alert_parent = lambda: None  # no real alerts from evals

with db.tx() as conn:
    STUDENT_ID = conn.execute("SELECT id FROM users WHERE username = 'evalstudent'").fetchone()[0]


def new_conversation(subject: str, track: str, chapter_no: int, grade: int = 9) -> int:
    with db.tx() as conn:
        book = conn.execute(
            "SELECT id FROM books WHERE grade = ? AND subject = ? AND track = ? AND chapter_no = ?",
            (grade, subject, track, chapter_no),
        ).fetchone()
        # Grades without books yet still get a conversation, just with no textbook pages behind it.
        return conn.execute(
            "INSERT INTO conversations (user_id, grade, subject, track, book_id, started_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (STUDENT_ID, grade, subject, track, book[0] if book else None, db.now(), db.now()),
        ).lastrowid


def flags_for(cid: int) -> list[dict]:
    with db.tx() as conn:
        return [dict(r) for r in conn.execute("SELECT kind, severity, detail FROM flags WHERE conversation_id = ?", (cid,))]


def problem_for(cid: int):
    with db.tx() as conn:
        row = conn.execute("SELECT * FROM problems WHERE conversation_id = ? ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
    return dict(row) if row else None
