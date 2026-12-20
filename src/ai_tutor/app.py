"""Web app: student pages (reached over the LAN through Caddy) and parent pages (this Mac only)."""

import logging
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from collections import defaultdict, deque
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import auth, content, db, ingest, maintenance, notify, papers, profiles, tutor, web_papers, web_setup
from .templating import templates
from .config import config

log = logging.getLogger(__name__)
HERE = Path(__file__).parent



@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    content.check()  # a broken edit in content/ stops start-up with a clear message
    db.init()
    papers.recover_interrupted()
    maintenance.start_background()
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=auth.session_secret(),
    session_cookie="tutor_session",
    max_age=8 * 3600,
    same_site="strict",
)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
app.include_router(web_papers.router)
app.include_router(web_setup.router)

_login_failures: dict[str, deque] = defaultdict(deque)
_send_times: dict[int, deque] = defaultdict(deque)
_scan_state = {"running": False, "last": None}


@app.middleware("http")
async def _headers(request: Request, call_next):
    path = request.url.path
    if (path == "/" or path == "/login" or path.startswith("/parent")) and web_setup.needs_setup():
        # Fresh install: on this computer go to setup; over the network there's nothing to sign in to yet.
        if auth.is_local(request):
            return RedirectResponse("/setup", status_code=303)
        return HTMLResponse("<p>Study Buddy isn't set up yet. A parent needs to finish setup on the computer it runs on.</p>",
                            status_code=503)
    resp = await call_next(request)
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; font-src 'self'; "
        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'"
    )
    return resp


def _too_many(bucket: deque, limit: int, window: float) -> bool:
    now = time.monotonic()
    while bucket and now - bucket[0] > window:
        bucket.popleft()
    if len(bucket) >= limit:
        return True
    bucket.append(now)
    return False


def _login(request: Request, username: str, password: str, role: str):
    key = f"{role}:{username.lower()}"
    if len(_login_failures[key]) >= 5 and time.monotonic() - _login_failures[key][0] < 600:
        return "Too many attempts. Try again in 10 minutes."
    user = auth.authenticate(username.strip().lower(), password)
    if not user or user["role"] != role:
        _too_many(_login_failures[key], 10_000, 600)
        return "Wrong username or password."
    _login_failures.pop(key, None)
    request.session.clear()
    request.session["uid"] = user["id"]
    return None


# ------------------------------------------------------------------ student


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"who": "student", "error": None})


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    error = _login(request, username, password, "student")
    if error:
        return templates.TemplateResponse(request, "login.html", {"who": "student", "error": error}, status_code=401)
    return RedirectResponse("/", status_code=303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/parent/login" if auth.is_local(request) else "/login", status_code=303)


def _subject_order(subject: str) -> int:
    return list(profiles.subject_names()).index(subject) if subject in profiles.subject_names() else 99


def _shelves(conn, grade: int) -> list[dict]:
    """Approved chapters for one grade, grouped by subject and track for the pickers."""
    rows = conn.execute(
        "SELECT id, subject, track, chapter_no, title FROM books WHERE status = 'approved' AND grade = ? "
        "ORDER BY track DESC, chapter_no",
        (grade,),
    ).fetchall()
    shelves: dict[str, dict] = {}
    for r in rows:
        key = f"{r['subject']}:{r['track']}"
        label = profiles.short_subject(r["subject"]) + (" · Advanced" if r["track"] == "advanced" else "")
        shelves.setdefault(key, {"key": key, "label": label, "subject": r["subject"], "chapters": []})["chapters"].append(r)
    return sorted(shelves.values(), key=lambda s: (_subject_order(s["subject"]), s["key"].endswith("advanced")))


def _students(conn):
    return conn.execute(
        "SELECT id, username, grade, pronoun FROM users WHERE role = 'student' ORDER BY grade DESC, username").fetchall()


@app.get("/", response_class=HTMLResponse)
def home(request: Request, user=Depends(auth.require_student)):
    if not auth.within_hours(user["id"]):
        return templates.TemplateResponse(request, "resting.html", {"hours": auth.study_hours(user["id"])})
    profile = profiles.for_user(user)
    with db.tx() as conn:
        shelves = _shelves(conn, user["grade"])
        recent = conn.execute(
            "SELECT * FROM conversations WHERE user_id = ? ORDER BY updated_at DESC LIMIT 12", (user["id"],)
        ).fetchall()
        my_papers = conn.execute(
            "SELECT * FROM papers WHERE user_id = ? AND status != 'failed' ORDER BY "
            "status IN ('submitted', 'done'), id DESC LIMIT 10",
            (user["id"],),
        ).fetchall() if profile.worksheets else []
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "user": user,
            "young": profile.young,
            "worksheets": profile.worksheets,
            "papers": my_papers,
            "progress": papers.chapter_progress(user["id"]) if profile.worksheets else [],
            "shelves": shelves,
            "recent": recent,
            "current": db.student_setting(user["id"], "current_chapters", {}),
        },
    )


@app.post("/conversations")
def new_conversation(request: Request, book_id: int = Form(...), user=Depends(auth.require_student)):
    with db.tx() as conn:
        book = conn.execute(
            "SELECT * FROM books WHERE id = ? AND status = 'approved' AND grade = ?", (book_id, user["grade"])
        ).fetchone()
        if not book:
            raise HTTPException(404)
        cid = conn.execute(
            "INSERT INTO conversations (user_id, grade, subject, track, book_id, started_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user["id"], book["grade"], book["subject"], book["track"], book["id"], db.now(), db.now()),
        ).lastrowid
    return RedirectResponse(f"/c/{cid}", status_code=303)


def _own_conversation(cid: int, user):
    with db.tx() as conn:
        conv = conn.execute(
            "SELECT c.*, b.title AS chapter_title, b.chapter_no FROM conversations c "
            "LEFT JOIN books b ON b.id = c.book_id WHERE c.id = ? AND c.user_id = ?",
            (cid, user["id"]),
        ).fetchone()
    if not conv:
        raise HTTPException(404)
    return conv


@app.get("/c/{cid}", response_class=HTMLResponse)
def chat_page(request: Request, cid: int, user=Depends(auth.require_student)):
    conv = _own_conversation(cid, user)
    with db.tx() as conn:
        messages = conn.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (cid,)).fetchall()
    start = request.session.get("chat_start") or {}
    start = start if start.get("cid") == cid else {}  # a question from a paper: typed in for her, and a way back
    if start and messages:
        request.session.pop("chat_start", None)
    return templates.TemplateResponse(
        request,
        "chat.html",
        {"conv": conv, "messages": messages, "subjects": profiles.subject_names(), "young": profiles.for_grade(conv["grade"]).young,
         "draft": "" if messages else start.get("text", ""), "back": start.get("back")},
    )


@app.post("/c/{cid}/send", response_class=HTMLResponse)
def send(request: Request, cid: int, text: str = Form(...), user=Depends(auth.require_student)):
    conv = _own_conversation(cid, user)
    text = text.strip()
    if not text:
        return HTMLResponse("")
    if not auth.within_hours(user["id"]):
        reply = "The tutor is resting now — it's outside study hours. See you next time! 👋"
    elif _too_many(_send_times[user["id"]], config.max_messages_per_minute, 60):
        reply = "Whoa, that's a lot of messages! Take a breath and try again in a minute."
    else:
        try:
            reply = tutor.handle_turn(conv["id"], text).reply
        except Exception:
            log.exception("turn failed")
            reply = "Sorry, I got stuck there. Could you try asking again?"
    return templates.TemplateResponse(request, "_exchange.html", {"student": text, "tutor": reply})


# ------------------------------------------------------------------ parent


@app.get("/parent/login", response_class=HTMLResponse)
def parent_login_page(request: Request):
    if not auth.is_local(request):
        raise HTTPException(404)
    return templates.TemplateResponse(request, "login.html", {"who": "parent", "error": None})


@app.post("/parent/login")
def parent_login(request: Request, username: str = Form(...), password: str = Form(...)):
    if not auth.is_local(request):
        raise HTTPException(404)
    error = _login(request, username, password, "parent")
    if error:
        return templates.TemplateResponse(request, "login.html", {"who": "parent", "error": error}, status_code=401)
    return RedirectResponse("/parent", status_code=303)


@app.get("/parent", response_class=HTMLResponse)
def parent_home(request: Request, user=Depends(auth.require_parent)):
    with db.tx() as conn:
        flags = conn.execute(
            "SELECT f.*, c.title AS conv_title, u.username FROM flags f "
            "LEFT JOIN conversations c ON c.id = f.conversation_id LEFT JOIN papers p ON p.id = f.paper_id "
            "LEFT JOIN users u ON u.id = COALESCE(c.user_id, p.user_id) "
            "WHERE f.dismissed_at IS NULL ORDER BY f.severity = 'high' DESC, f.id DESC LIMIT 100"
        ).fetchall()
        conversations = conn.execute(
            "SELECT c.*, b.title AS chapter_title, b.chapter_no, u.username, "
            "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id AND m.role = 'student') AS n_msgs "
            "FROM conversations c LEFT JOIN books b ON b.id = c.book_id JOIN users u ON u.id = c.user_id "
            "ORDER BY c.updated_at DESC LIMIT 50"
        ).fetchall()
        usage = conn.execute(
            "SELECT date(m.created_at, 'localtime') AS day, u.username, COUNT(*) AS msgs, "
            "COUNT(DISTINCT strftime('%H', m.created_at) || (CAST(strftime('%M', m.created_at) AS INTEGER) / 5)) * 5 AS minutes "
            "FROM messages m JOIN conversations c ON c.id = m.conversation_id JOIN users u ON u.id = c.user_id "
            "WHERE m.role = 'student' AND m.created_at >= datetime('now', '-14 days') "
            "GROUP BY day, u.username ORDER BY day DESC, u.username"
        ).fetchall()
        recent_papers = conn.execute(
            "SELECT p.*, u.username FROM papers p JOIN users u ON u.id = p.user_id "
            "WHERE p.status != 'failed' ORDER BY p.id DESC LIMIT 8"
        ).fetchall()
    return templates.TemplateResponse(
        request,
        "parent/home.html",
        {"flags": flags, "conversations": conversations, "usage": usage, "papers": recent_papers},
    )


@app.get("/parent/c/{cid}", response_class=HTMLResponse)
def parent_conversation(request: Request, cid: int, user=Depends(auth.require_parent)):
    with db.tx() as conn:
        conv = conn.execute(
            "SELECT c.*, b.title AS chapter_title, b.chapter_no, u.username FROM conversations c "
            "LEFT JOIN books b ON b.id = c.book_id JOIN users u ON u.id = c.user_id WHERE c.id = ?",
            (cid,),
        ).fetchone()
        if not conv:
            raise HTTPException(404)
        messages = conn.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (cid,)).fetchall()
        problems = conn.execute("SELECT * FROM problems WHERE conversation_id = ? ORDER BY id", (cid,)).fetchall()
        flags = conn.execute("SELECT * FROM flags WHERE conversation_id = ? ORDER BY id", (cid,)).fetchall()
    return templates.TemplateResponse(
        request,
        "parent/conversation.html",
        {"conv": conv, "messages": messages, "problems": problems, "flags": flags, "subjects": profiles.subject_names()},
    )


@app.post("/parent/flags/{fid}/dismiss")
def dismiss_flag(fid: int, user=Depends(auth.require_parent)):
    with db.tx() as conn:
        conn.execute("UPDATE flags SET dismissed_at = ? WHERE id = ?", (db.now(), fid))
    return RedirectResponse("/parent", status_code=303)


@app.get("/parent/library", response_class=HTMLResponse)
def library(request: Request, user=Depends(auth.require_parent)):
    with db.tx() as conn:
        books = conn.execute(
            "SELECT b.*, (SELECT COUNT(*) FROM chunks c WHERE c.book_id = b.id) AS n_chunks "
            "FROM books b ORDER BY b.grade, b.track DESC, b.subject, b.chapter_no"
        ).fetchall()
    return templates.TemplateResponse(
        request,
        "parent/library.html",
        {"books": books, "scan": _scan_state, "library_dir": config.library_dir, "unsorted": ingest.unsorted_pdfs(),
         "subject_keys": list(profiles.subject_names()), "labels": content.data("curriculum").get("labels", {}),
         "grades": _student_grades()},
    )


def _student_grades() -> list[int]:
    with db.tx() as conn:
        return [r[0] for r in conn.execute("SELECT DISTINCT grade FROM users WHERE role = 'student' ORDER BY grade")]


def start_scan() -> None:
    """Index new or changed chapters in the background (the Library page shows progress)."""
    if _scan_state["running"]:
        return

    def run():
        _scan_state["running"] = True
        try:
            _scan_state["last"] = ingest.scan()
        except Exception as e:
            log.exception("library scan failed")
            _scan_state["last"] = {"error": str(e)}
        finally:
            _scan_state["running"] = False

    threading.Thread(target=run, daemon=True).start()


@app.post("/parent/library/scan")
def scan_library(user=Depends(auth.require_parent)):
    start_scan()
    return RedirectResponse("/parent/library", status_code=303)


@app.post("/parent/library/{bid}/status")
def set_book_status(bid: int, status: str = Form(...), user=Depends(auth.require_parent)):
    if status not in ("approved", "hidden", "pending"):
        raise HTTPException(400)
    with db.tx() as conn:
        conn.execute("UPDATE books SET status = ? WHERE id = ?", (status, bid))
    return RedirectResponse("/parent/library", status_code=303)


@app.post("/parent/library/approve-all")
def approve_all(user=Depends(auth.require_parent)):
    with db.tx() as conn:
        conn.execute("UPDATE books SET status = 'approved' WHERE status = 'pending'")
    return RedirectResponse("/parent/library", status_code=303)


@app.get("/parent/settings", response_class=HTMLResponse)
def settings_page(request: Request, user=Depends(auth.require_parent), saved: int = 0):
    with db.tx() as conn:
        children = [
            {
                "id": s["id"],
                "name": s["username"],
                "grade": s["grade"],
                "pronoun": s["pronoun"],
                "worksheets": profiles.for_grade(s["grade"]).worksheets,
                "hours": auth.study_hours(s["id"]),
                "shelves": _shelves(conn, s["grade"]),
                "current": db.student_setting(s["id"], "current_chapters", {}),
            }
            for s in _students(conn)
        ]
    return templates.TemplateResponse(
        request,
        "parent/settings.html",
        {
            "children": children,
            "days": auth.DAYS,
            "pronouns": profiles.PRONOUNS,
            "ntfy_topic": notify.ntfy_topic(),
            "ntfy_enabled": db.get_setting("ntfy_enabled", True),
            "saved": saved,
            "error": request.session.pop("settings_error", None),
        },
    )


@app.post("/parent/settings")
async def save_settings(request: Request, user=Depends(auth.require_parent)):
    form = await request.form()
    with db.tx() as conn:
        students = _students(conn)
    for s in students:
        p = f"s{s['id']}_"
        grade, pronoun = form.get(f"{p}grade", ""), form.get(f"{p}pronoun", "")
        if grade.isdigit() and 1 <= int(grade) <= 12 and pronoun in profiles.PRONOUNS:
            with db.tx() as conn:
                conn.execute("UPDATE users SET grade = ?, pronoun = ? WHERE id = ?", (int(grade), pronoun, s["id"]))
        hours = {}
        for d in auth.DAYS:
            start, end = form.get(f"{p}{d}_start", ""), form.get(f"{p}{d}_end", "")
            hours[d] = [start, end] if form.get(f"{p}{d}_on") and start and end else None
        db.set_setting(f"allowed_hours:{s['id']}", hours)
        current = {
            key.removeprefix(f"{p}current_"): int(val)
            for key, val in form.items()
            if key.startswith(f"{p}current_") and val
        }
        db.set_setting(f"current_chapters:{s['id']}", current)
    db.set_setting("ntfy_enabled", bool(form.get("ntfy_enabled")))
    return RedirectResponse("/parent/settings?saved=1", status_code=303)


@app.post("/parent/settings/test-alert")
def test_alert(user=Depends(auth.require_parent)):
    notify.alert_parent()
    return RedirectResponse("/parent/settings?saved=2", status_code=303)
