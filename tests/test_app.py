"""Web-layer tests. No model calls: the tutor turn is stubbed."""

from datetime import datetime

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
        for t in ("flags", "questions", "papers", "messages", "problems", "conversations", "chunks", "books", "users",
                  "settings"):
            conn.execute(f"DELETE FROM {t}")
        conn.execute(
            "INSERT INTO books (id, path, sha256, subject, track, chapter_no, title, status, ingested_at) "
            "VALUES (1, 'x', 'x', 'math', 'standard', 4, 'Exploring Algebraic Identities', 'approved', '')"
        )
        conn.execute(
            "INSERT INTO books (id, path, sha256, subject, track, chapter_no, title, status, ingested_at) "
            "VALUES (2, 'y', 'y', 'math', 'standard', 5, 'Pending Chapter', 'pending', '')"
        )
        conn.execute(
            "INSERT INTO books (id, path, sha256, grade, subject, track, chapter_no, title, status, ingested_at) "
            "VALUES (3, 'z', 'z', 4, 'evs', 'standard', 2, 'Grade Four Plants', 'approved', '')"
        )
    auth.upsert_user("kid", "student", "kid-password", grade=9)
    auth.upsert_user("sib", "student", "sib-password", grade=9)
    auth.upsert_user("little", "student", "little-password", grade=4)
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


def _uid(name):
    with db.tx() as conn:
        return conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()[0]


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
    uid = _uid("kid")
    assert auth.within_hours(uid, datetime(2026, 10, 26, 17, 0))
    assert not auth.within_hours(uid, datetime(2026, 10, 26, 21, 0))
    assert not auth.within_hours(uid, datetime(2026, 10, 26, 9, 30))


def test_each_child_sees_only_her_grade():
    big, little = student("kid"), student("little")
    assert "Grade Four Plants" not in big.get("/").text
    home = little.get("/")
    assert "Grade Four Plants" in home.text and "Exploring Algebraic Identities" not in home.text
    assert "EVS" in home.text
    # Nor can she open the other grade's chapter by guessing its id.
    assert little.post("/conversations", data={"book_id": 1}).status_code == 404
    assert big.post("/conversations", data={"book_id": 3}).status_code == 404
    r = little.post("/conversations", data={"book_id": 3}, follow_redirects=False)
    cid = int(r.headers["location"].rsplit("/", 1)[1])
    with db.tx() as conn:
        assert conn.execute("SELECT grade, subject FROM conversations WHERE id = ?", (cid,)).fetchone()[:] == (4, "evs")


def test_study_hours_are_per_child():
    db.set_setting(f"allowed_hours:{_uid('little')}", {d: None for d in auth.DAYS})
    assert "resting" in student("little").get("/").text
    assert "resting" not in student("kid").get("/").text  # sister still uses the household hours


def test_parent_settings_saves_each_child_separately():
    c = TestClient(app, client=("127.0.0.1", 50000))
    c.post("/parent/login", data={"username": "parent", "password": "parent-password"})
    page = c.get("/parent/settings").text
    assert "Little · Grade 4" in page and "Kid · Grade 9" in page
    kid, little = _uid("kid"), _uid("little")
    form = {f"s{kid}_mon_on": "on", f"s{kid}_mon_start": "16:00", f"s{kid}_mon_end": "21:00",
            f"s{little}_mon_on": "on", f"s{little}_mon_start": "16:00", f"s{little}_mon_end": "19:30",
            f"s{little}_current_evs:standard": "3"}
    assert c.post("/parent/settings", data=form, follow_redirects=False).status_code == 303
    assert auth.study_hours(little)["mon"] == ["16:00", "19:30"]
    assert auth.study_hours(kid)["mon"] == ["16:00", "21:00"]
    assert auth.study_hours(little)["tue"] is None
    assert db.student_setting(little, "current_chapters") == {"evs:standard": 3}


def test_student_accounts_need_a_grade():
    with pytest.raises(ValueError):
        auth.upsert_user("nograde", "student", "whatever-pw")


def test_old_database_is_migrated_to_grade_9(tmp_path, monkeypatch):
    import sqlite3

    old = sqlite3.connect(tmp_path / "tutor.db")
    old.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, role TEXT NOT NULL, "
        "pw_hash TEXT NOT NULL, created_at TEXT NOT NULL);"
        "INSERT INTO users VALUES (1, 'kid', 'student', 'x', ''), (2, 'mum', 'parent', 'x', '');"
        "CREATE TABLE books (id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, sha256 TEXT NOT NULL, "
        "subject TEXT NOT NULL, track TEXT NOT NULL, chapter_no INTEGER, title TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'pending', ingested_at TEXT NOT NULL);"
        "INSERT INTO books VALUES (1, 'p', 's', 'math', 'standard', 1, 't', 'approved', '');"
    )
    old.close()
    monkeypatch.setattr(db, "config", type("C", (), {"data_dir": tmp_path, "db_path": tmp_path / "tutor.db"})())
    db.init()
    db.init()  # running twice is harmless
    with db.tx() as conn:
        assert [tuple(r) for r in conn.execute("SELECT username, grade FROM users ORDER BY id")] == [("kid", 9), ("mum", None)]
        assert conn.execute("SELECT grade FROM books").fetchone()[0] == 9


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


def test_parent_sets_grade_and_pronoun():
    c = TestClient(app, client=("127.0.0.1", 50000))
    c.post("/parent/login", data={"username": "parent", "password": "parent-password"})
    little = _uid("little")
    assert "refers to Little as" in c.get("/parent/settings").text
    c.post("/parent/settings", data={f"s{little}_grade": "5", f"s{little}_pronoun": "he"})
    with db.tx() as conn:
        row = conn.execute("SELECT grade, pronoun FROM users WHERE id = ?", (little,)).fetchone()
    assert (row["grade"], row["pronoun"]) == (5, "he")
    c.post("/parent/settings", data={f"s{little}_grade": "99", f"s{little}_pronoun": "it"})  # ignored
    with db.tx() as conn:
        assert conn.execute("SELECT grade FROM users WHERE id = ?", (little,)).fetchone()[0] == 5


def test_new_students_default_to_they_and_password_reset_keeps_pronoun():
    auth.upsert_user("newkid", "student", "newkid-pw", grade=2)
    auth.upsert_user("pickedkid", "student", "pickedkid-pw", grade=6, pronoun="she")
    auth.upsert_user("pickedkid", "student", "another-pw", grade=6)
    with db.tx() as conn:
        rows = dict(conn.execute("SELECT username, pronoun FROM users WHERE username IN ('newkid', 'pickedkid')").fetchall())
    assert rows == {"newkid": "they", "pickedkid": "she"}


def test_worksheets_by_grade():
    from ai_tutor import profiles
    assert [profiles.for_grade(g).worksheets for g in (1, 2, 4, 6, 7, 8, 9)] == [True] * 5 + [False] * 2
    assert profiles.for_grade(1).worksheet_sections == ("mcq", "truefalse", "fill")
    assert profiles.subjects_for(7) == ("math", "science", "social_science", "english")
    assert profiles.subjects_for(9) == ("math", "science")
