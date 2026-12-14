"""Search the approved textbook chunks. The library is small enough for brute-force cosine."""

from dataclasses import dataclass

import numpy as np

from . import db, llm


@dataclass
class Passage:
    book_id: int
    chapter_no: int | None
    title: str
    page: int
    text: str
    score: float


def search(query: str, grade: int, subject: str, track: str, book_id: int | None = None, k: int = 5) -> list[Passage]:
    with db.tx() as conn:
        rows = conn.execute(
            "SELECT c.book_id, c.page, c.text, c.embedding, b.chapter_no, b.title "
            "FROM chunks c JOIN books b ON b.id = c.book_id "
            "WHERE b.status = 'approved' AND b.grade = ? AND b.subject = ? AND b.track = ?",
            (grade, subject, track),
        ).fetchall()
    if not rows:
        return []
    matrix = np.frombuffer(b"".join(r["embedding"] for r in rows), dtype=np.float32).reshape(len(rows), -1)
    scores = matrix @ llm.embed([query])[0]
    if book_id is not None:
        # Prefer the chapter she picked without hiding the rest of the book.
        scores = scores + np.array([0.08 if r["book_id"] == book_id else 0.0 for r in rows], dtype=np.float32)
    top = np.argsort(-scores)[:k]
    return [
        Passage(rows[i]["book_id"], rows[i]["chapter_no"], rows[i]["title"], rows[i]["page"], rows[i]["text"], float(scores[i]))
        for i in top
    ]


def format_context(passages: list[Passage]) -> str:
    return "\n\n---\n\n".join(p.text for p in passages)
