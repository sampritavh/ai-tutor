"""Web-layer tests. No model calls: the tutor turn is stubbed."""

import os
import tempfile
from datetime import datetime

os.environ["TUTOR_DATA_DIR"] = tempfile.mkdtemp(prefix="tutor-test-")

import pytest
from fastapi.testclient import TestClient

from ai_tutor import app as app_module
from ai_tutor import auth, db, tutor
from ai_tutor.app import app

LAN = {"X-Forwarded-For": "192.168.50.20"}  # what Caddy adds for her desktop


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    db.init()
    app_module._login_failures.clear()
    app_module._send_times.clear()
    with db.tx() as conn:
        for t in ("flags", "messages", "problems", "conversations", "chunks", "books", "users", "settings"):
            conn.execute(f"DELETE FROM {t}")
        conn.execute(
            "INSERT INTO books (id, path, sha256, subject, track, chapter_no, title, status, ingested_at) "
            "VALUES (1, 'x', 'x', 'math', 'standard', 4, 'Exploring Algebraic Identities', 'approved', '')"
        )
        conn.execute(
            "INSERT INTO books (id, path, sha256, subject, track, chapter_no, title, status, ingested_at) "
            "VALUES (2, 'y', 'y', 'math', 'standard', 5, 'Pending Chapter', 'pending', '')"
        )
    auth.upsert_user("kid", "student", "kid-password")
    auth.upsert_user("sib", "student", "sib-password")
    auth.upsert_user("parent", "parent", "parent-password")
    db.set_setting("allowed_hours", {d: ["00:00", "23:59"] for d in auth.DAYS})
    monkeypatch.setattr(tutor, "handle_turn", lambda cid, text: tutor.Turn(f"echo: {text}"))


def student(name="kid"):
    c = TestClient(app, headers=LAN)
    r = c.post("/login", data={"username": name, "password": f"{name}-password"}, follow_redirects=False)
    assert r.status_code == 303
    return c


def test_student_login_and_chat():
    c = student()
    home = c.get("/")
    assert "Exploring Algebraic Identities" in home.text
    assert "Pending Chapter" not in home.text  # unapproved chapters stay hidden
    r = c.post("/conversations", data={"book_id": 1}, follow_redirects=False)
    cid = r.headers["location"].rsplit("/", 1)[1]
    r = c.post(f"/c/{cid}/send", data={"text": "what is an identity?"})
    assert "echo: what is an identity?" in r.text


def test_cannot_start_on_pending_chapter():
    assert student().post("/conversations", data={"book_id": 2}).status_code == 404


def test_wrong_password_and_lockout():
    c = TestClient(app, headers=LAN)
    for _ in range(5):
        assert c.post("/login", data={"username": "kid", "password": "nope"}).status_code == 401
    r = c.post("/login", data={"username": "kid", "password": "kid-password"})
    assert "Too many attempts" in r.text


def test_students_cannot_read_each_other():
    c = student("kid")
    cid = c.post("/conversations", data={"book_id": 1}, follow_redirects=False).headers["location"].rsplit("/", 1)[1]
    assert student("sib").get(f"/c/{cid}").status_code == 404


def test_parent_pages_hidden_from_network():
    c = TestClient(app, headers=LAN)
    assert c.get("/parent/login").status_code == 404
    assert c.post("/parent/login", data={"username": "parent", "password": "parent-password"}).status_code == 404
    # Even a logged-in student session can't reach them.
    assert student().get("/parent").status_code == 404


def test_parent_login_works_locally():
    c = TestClient(app, client=("127.0.0.1", 50000))
    r = c.post("/parent/login", data={"username": "parent", "password": "parent-password"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Needs attention" in c.get("/parent").text


def test_student_password_cannot_open_parent_dashboard():
    c = TestClient(app, client=("127.0.0.1", 50000))
    r = c.post("/parent/login", data={"username": "kid", "password": "kid-password"})
    assert r.status_code == 401


def test_outside_hours(monkeypatch):
    db.set_setting("allowed_hours", {d: None for d in auth.DAYS})
    c = student()
    assert "resting" in c.get("/").text
    cid = None
    with db.tx() as conn:
        uid = conn.execute("SELECT id FROM users WHERE username='kid'").fetchone()[0]
        cid = conn.execute(
            "INSERT INTO conversations (user_id, subject, track, book_id, started_at, updated_at) VALUES (?, 'math', 'standard', 1, '', '')",
            (uid,),
        ).lastrowid
    assert "outside study hours" in c.post(f"/c/{cid}/send", data={"text": "hi"}).text


def test_within_hours_window():
    db.set_setting("allowed_hours", {d: ["16:00", "21:00"] for d in auth.DAYS})
    assert auth.within_hours(datetime(2026, 10, 26, 17, 0))
    assert not auth.within_hours(datetime(2026, 10, 26, 21, 0))
    assert not auth.within_hours(datetime(2026, 10, 26, 9, 30))


def test_security_headers_and_no_api_docs():
    c = TestClient(app, headers=LAN)
    r = c.get("/login")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert c.get("/docs").status_code == 404
    assert c.get("/openapi.json").status_code == 404


def test_message_html_is_escaped():
    c = student()
    cid = c.post("/conversations", data={"book_id": 1}, follow_redirects=False).headers["location"].rsplit("/", 1)[1]
    r = c.post(f"/c/{cid}/send", data={"text": "<img src=x onerror=alert(1)>"})
    assert "<img" not in r.text


def test_maintenance_runs_at_night_only():
    from ai_tutor.maintenance import seconds_until_next_run

    assert seconds_until_next_run(datetime(2026, 10, 27, 11, 0)) == 11 * 3600  # 11am -> 10pm same day
    assert seconds_until_next_run(datetime(2026, 10, 27, 22, 0)) == 24 * 3600  # just ran -> tomorrow
    assert seconds_until_next_run(datetime(2026, 10, 27, 23, 30)) == 22.5 * 3600
