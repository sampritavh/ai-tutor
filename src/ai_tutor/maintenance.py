"""Daily housekeeping: after the retention period, keep a summary and drop the transcript.

Conversations with an open (undismissed) flag are kept in full until the parent dismisses it.
"""

import logging
import threading
import time

from . import db, llm
from .config import config

log = logging.getLogger(__name__)


def summarise(conversation_id: int) -> str:
    with db.tx() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,)
        ).fetchall()
    if not rows:
        return ""
    transcript = "\n".join(f"{r['role']}: {r['content'][:500]}" for r in rows)[:12000]
    return llm.chat(
        [{"role": "user", "content": "Summarise this tutoring session for a parent in 2-3 sentences: topics covered, "
          f"how the student did, anything worth following up.\n\n{transcript}"}],
        temperature=0.2,
    )


def prune_old_logs() -> int:
    cutoff = f"-{config.log_retention_days} days"
    with db.tx() as conn:
        ids = [
            r["id"]
            for r in conn.execute(
                "SELECT c.id FROM conversations c WHERE c.updated_at < datetime('now', ?) "
                "AND EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id) "
                "AND NOT EXISTS (SELECT 1 FROM flags f WHERE f.conversation_id = c.id AND f.dismissed_at IS NULL)",
                (cutoff,),
            )
        ]
    for cid in ids:
        try:
            summary = summarise(cid)
        except Exception:
            log.exception("summary failed for conversation %s; keeping it for now", cid)
            continue
        with db.tx() as conn:
            conn.execute("UPDATE conversations SET summary = ? WHERE id = ?", (summary, cid))
            conn.execute("DELETE FROM messages WHERE conversation_id = ?", (cid,))
            conn.execute("DELETE FROM problems WHERE conversation_id = ?", (cid,))
    return len(ids)


def start_background() -> None:
    def loop():
        while True:
            try:
                n = prune_old_logs()
                if n:
                    log.info("summarised and pruned %d old conversations", n)
            except Exception:
                log.exception("maintenance failed")
            time.sleep(24 * 3600)

    threading.Thread(target=loop, daemon=True, name="maintenance").start()
