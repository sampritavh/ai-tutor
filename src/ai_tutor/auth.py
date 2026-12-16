"""Passwords, sessions, and the rules for who may reach which pages."""

import hashlib
import hmac
import secrets
from datetime import datetime

from fastapi import HTTPException, Request

from . import db
from .config import config

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULT_HOURS = {d: ["16:00", "21:00"] for d in DAYS[:5]} | {d: ["10:00", "20:00"] for d in DAYS[5:]}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    _, salt, digest = stored.split("$")
    candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(candidate.hex(), digest)


def session_secret() -> str:
    path = config.secret_path
    if not path.exists():
        config.data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip()


def upsert_user(username: str, role: str, password: str, grade: int | None = None, pronoun: str | None = None) -> None:
    """Create a user, or reset the password (and grade). The pronoun is only changed when one is given."""
    if role == "student" and grade is None:
        raise ValueError("a student needs a grade")
    if pronoun is not None and pronoun not in ("she", "he", "they"):
        raise ValueError("pronoun must be she, he or they")
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO users (username, role, grade, pronoun, pw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(username) DO UPDATE SET pw_hash = excluded.pw_hash, role = excluded.role, "
            "grade = excluded.grade, pronoun = COALESCE(?, pronoun)",
            (username, role, grade if role == "student" else None, pronoun or "they", hash_password(password), db.now(),
             pronoun),
        )


def authenticate(username: str, password: str):
    with db.tx() as conn:
        user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if user and verify_password(password, user["pw_hash"]):
        return user
    return None


def is_local(request: Request) -> bool:
    """True only for requests made on this Mac directly, not through the Caddy LAN proxy.

    The app listens on 127.0.0.1 only. Caddy always sets X-Forwarded-For on what it
    proxies, so its presence means the request came from the network.
    """
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1") and "x-forwarded-for" not in request.headers


def current_user(request: Request):
    uid = request.session.get("uid")
    if not uid:
        return None
    with db.tx() as conn:
        return conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()


def require_student(request: Request):
    user = current_user(request)
    if not user or user["role"] != "student":
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def require_parent(request: Request):
    if not is_local(request):
        raise HTTPException(status_code=404)
    user = current_user(request)
    if not user or user["role"] != "parent":
        raise HTTPException(status_code=303, headers={"Location": "/parent/login"})
    return user


def study_hours(user_id: int) -> dict:
    return db.student_setting(user_id, "allowed_hours", DEFAULT_HOURS)


def within_hours(user_id: int, at: datetime | None = None) -> bool:
    at = at or datetime.now()
    hours = study_hours(user_id)
    window = hours.get(DAYS[at.weekday()])
    if not window:
        return False
    return window[0] <= at.strftime("%H:%M") < window[1]
