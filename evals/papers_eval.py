"""Build real worksheets/tests from the textbooks and print them with their keys, for a human to read.

    uv run python evals/papers_eval.py                 # default set
    uv run python evals/papers_eval.py math:9 evs:10   # subject:chapter, grade 4
"""

import json
import sys
import time

import harness
from ai_tutor import auth, db, papers

auth.upsert_user("evalyoung", "student", "not-a-real-password", grade=4, pronoun="she")
with db.tx() as conn:
    YOUNG = conn.execute("SELECT id FROM users WHERE username = 'evalyoung'").fetchone()[0]


def book(subject: str, chapter: int) -> int:
    with db.tx() as conn:
        return conn.execute(
            "SELECT id FROM books WHERE grade = 4 AND subject = ? AND chapter_no = ?", (subject, chapter)
        ).fetchone()[0]


def run(subject: str, chapter: int, kind: str, n: int) -> None:
    t = time.monotonic()
    pid = papers.create(YOUNG, kind, [book(subject, chapter)], n, "parent")
    papers._builder.submit(lambda: None).result()  # wait for the build queue
    with db.tx() as conn:
        p = conn.execute("SELECT * FROM papers WHERE id = ?", (pid,)).fetchone()
        qs = conn.execute("SELECT * FROM questions WHERE paper_id = ? ORDER BY position", (pid,)).fetchall()
    print(f"\n=== {p['title']} [{p['status']}] {len(qs)}/{n} questions, {time.monotonic() - t:.0f}s {p['error'] or ''}")
    for q in qs:
        opts = f"  {json.loads(q['options'])}" if json.loads(q["options"]) else ""
        print(f"{q['position']:>2}. [{q['section']}, {q['marks']:g}, p.{q['page']}] {q['prompt']}{opts}\n      KEY: {q['answer']}")


if __name__ == "__main__":
    args = sys.argv[1:] or ["math:9:test:10", "evs:10:worksheet:6", "english:5:worksheet:6"]
    for a in args:
        subject, chapter, *rest = a.split(":")
        kind = rest[0] if rest else "worksheet"
        n = int(rest[1]) if len(rest) > 1 else 6
        run(subject, int(chapter), kind, n)
