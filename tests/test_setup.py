"""First-run setup in the browser, adding children later, and uploading chapter PDFs."""

import pytest
from fastapi.testclient import TestClient

from ai_tutor import db, web_setup
from ai_tutor.app import app

LOCAL = ("127.0.0.1", 50000)


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """An empty install: no accounts, an empty library folder."""
    cfg = type("C", (), {"data_dir": tmp_path, "db_path": tmp_path / "tutor.db", "library_dir": tmp_path / "Library"})()
    monkeypatch.setattr(db, "config", cfg)
    monkeypatch.setattr(web_setup, "config", cfg)
    db.init()
    return cfg


def users():
    with db.tx() as conn:
        return {r["username"]: dict(r) for r in conn.execute("SELECT username, role, grade, pronoun FROM users")}


FORM = {"parent_username": "amma", "parent_password": "parent-pw-123", "parent_password2": "parent-pw-123",
        "child1_name": "asha", "child1_grade": "3", "child1_pronoun": "she", "child1_password": "asha-pw-123",
        "child2_name": "ravi", "child2_grade": "6", "child2_pronoun": "he", "child2_password": "ravi-pw-123"}


def test_fresh_install_goes_to_setup_and_creates_accounts(fresh):
    c = TestClient(app, client=LOCAL)
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/setup"
    assert "Your parent account" in c.get("/setup").text
    r = c.post("/setup", data=FORM, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/parent/library")
    assert users() == {"amma": {"username": "amma", "role": "parent", "grade": None, "pronoun": "they"},
                       "asha": {"username": "asha", "role": "student", "grade": 3, "pronoun": "she"},
                       "ravi": {"username": "ravi", "role": "student", "grade": 6, "pronoun": "he"}}
    assert "Next: textbooks" in c.get(r.headers["location"]).text  # signed in as the parent already
    assert fresh.library_dir.is_dir()
    # Setup is gone for good once a parent exists.
    assert c.get("/setup").status_code == 404
    assert c.post("/setup", data=FORM | {"parent_username": "intruder"}).status_code == 404


def test_setup_only_on_this_computer(fresh):
    lan = TestClient(app, client=LOCAL, headers={"X-Forwarded-For": "192.168.1.20"})
    assert lan.get("/setup").status_code == 404
    assert lan.post("/setup", data=FORM).status_code == 404
    assert lan.get("/login").status_code == 503  # not set up yet
    assert users() == {}


def test_setup_mistakes_are_shown_and_nothing_is_created(fresh):
    c = TestClient(app, client=LOCAL)
    bad = FORM | {"parent_password2": "different-pw", "child1_name": "Asha Rao", "child2_grade": ""}
    r = c.post("/setup", data=bad)
    assert r.status_code == 400
    assert "match" in r.text and "usernames are 2–30" in r.text and "Pick a grade" in r.text
    assert "parent-pw-123" not in r.text  # passwords are never echoed back
    assert users() == {}
    no_pronoun = FORM | {"child2_pronoun": ""}
    assert "Pick a grade and how the tutor should refer to ravi" in c.post("/setup", data=no_pronoun).text
    assert users() == {}
    page = c.get("/setup").text
    assert '<select name="child1_pronoun"><option value="">—</option>' in page  # the parent has to choose
    dup = FORM | {"child2_name": "asha"}
    assert "already used" in c.post("/setup", data=dup).text


def _parent(fresh):
    c = TestClient(app, client=LOCAL)
    c.post("/setup", data=FORM)
    return c


def test_add_child_and_change_password(fresh):
    from ai_tutor import auth

    c = _parent(fresh)
    r = c.post("/parent/children", data={"name": "meera", "grade": "1", "pronoun": "they", "password": "meera-pw-1"},
               follow_redirects=False)
    assert r.headers["location"] == "/parent/settings?saved=3"
    assert users()["meera"]["grade"] == 1
    r = c.post("/parent/children", data={"name": "asha", "grade": "2", "pronoun": "she", "password": "another-pw"})
    assert "already used" in r.text  # shown once, on the page it redirects to
    assert "already used" not in c.get("/parent/settings").text
    assert users()["asha"]["grade"] == 3  # unchanged

    asha = auth.authenticate("asha", "asha-pw-123")
    assert "at least 8" in c.post("/parent/children/password", data={"uid": asha["id"], "password": "short"}).text
    c.post("/parent/children/password", data={"uid": asha["id"], "password": "new-asha-pw"})
    assert auth.authenticate("asha", "new-asha-pw") and users()["asha"]["pronoun"] == "she"
    # Not a way to change the parent's own password.
    parent = auth.authenticate("amma", "parent-pw-123")
    assert c.post("/parent/children/password", data={"uid": parent["id"], "password": "hijacked-pw"}).status_code == 404


def test_upload_saves_pdfs_into_grade_and_subject_folder(fresh, monkeypatch):
    from ai_tutor import app as app_module

    scans = []
    monkeypatch.setattr(app_module, "start_scan", lambda: scans.append(1))
    c = _parent(fresh)
    files = [("files", ("demm101.pdf", b"%PDF-1.7 fake", "application/pdf")),
             ("files", ("../../evil name.pdf", b"%PDF-1.7 fake", "application/pdf")),
             ("files", ("notes.pdf", b"not a pdf at all", "application/pdf"))]
    r = c.post("/parent/library/upload", data={"grade": "3", "subject": "evs"}, files=files, follow_redirects=False)
    assert r.headers["location"] == "/parent/library?uploaded=2"
    folder = fresh.library_dir / "Class3" / "evs"
    assert sorted(p.name for p in folder.iterdir()) == ["demm101.pdf", "evil_name.pdf"]
    assert scans == [1]
    assert c.post("/parent/library/upload", data={"grade": "3", "subject": "../x"}, files=files[:1]).status_code == 400
    student = TestClient(app, client=LOCAL)
    student.post("/login", data={"username": "asha", "password": "asha-pw-123"})
    assert student.post("/parent/library/upload", data={"grade": "3", "subject": "evs"}, files=files[:1],
                        follow_redirects=False).status_code in (303, 401, 403, 404)
