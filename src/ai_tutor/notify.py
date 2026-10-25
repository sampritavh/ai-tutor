"""Parent alerts: a macOS notification plus a content-free push via ntfy.sh."""

import logging
import secrets
import subprocess

import httpx

from . import db

log = logging.getLogger(__name__)

ALERT_TEXT = "Tutor flagged a conversation — please check the dashboard."


def ntfy_topic() -> str:
    topic = db.get_setting("ntfy_topic")
    if not topic:
        topic = "tutor-" + secrets.token_urlsafe(18)
        db.set_setting("ntfy_topic", topic)
    return topic


def alert_parent() -> None:
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{ALERT_TEXT}" with title "AI Tutor" sound name "Glass"'],
            check=False,
            timeout=5,
        )
    except Exception:
        log.exception("macOS notification failed")
    if db.get_setting("ntfy_enabled", True):
        try:
            httpx.post(
                f"https://ntfy.sh/{ntfy_topic()}",
                content=ALERT_TEXT.encode(),
                headers={"Title": "AI Tutor", "Priority": "high", "Tags": "warning"},
                timeout=10,
            )
        except Exception:
            log.exception("ntfy push failed")
