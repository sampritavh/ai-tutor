"""First-run setup in the browser, adding children later, and uploading textbook PDFs.

Setup only exists until the first parent account is made, and only on this computer: after that the page is gone
(404), so nobody on the network can claim the app.
"""

import re
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from . import auth, db, ingest, profiles
from .config import config
from .templating import templates

router = APIRouter()
USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{1,29}")
MAX_CHILDREN_AT_SETUP = 4
MAX_PDF_BYTES = 150 * 1024 * 1024


def needs_setup() -> bool:
    with db.tx() as conn:
        return conn.execute("SELECT COUNT(*) FROM users WHERE role = 'parent'").fetchone()[0] == 0


def _check_account(username: str, password: str, password2: str | None, taken: set[str]) -> str | None:
    if not USERNAME.fullmatch(username):
        return f"“{username}”: usernames are 2–30 lower-case letters or digits (no spaces)."
    if username in taken:
        return f"“{username}” is already used."
    if len(password) < 8:
        return f"The password for {username} needs at least 8 characters."
    if password2 is not None and password != password2:
        return f"The two passwords for {username} don't match."
    return None


def _existing_usernames() -> set[str]:
    with db.tx() as conn:
        return {r[0] for r in conn.execute("SELECT username FROM users")}


def _setup_page(request: Request, errors: list[str], form: dict, status: int = 200):
    return templates.TemplateResponse(
        request, "setup.html",
        {"errors": errors, "form": form, "rows": range(1, MAX_CHILDREN_AT_SETUP + 1), "pronouns": profiles.PRONOUNS},
        status_code=status,
    )


def _require_setup(request: Request) -> None:
    if not auth.is_local(request) or not needs_setup():
        raise HTTPException(404)


@router.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    _require_setup(request)
    return _setup_page(request, [], {"parent_username": "parent"})


@router.post("/setup")
async def setup(request: Request):
    _require_setup(request)
    form = dict(await request.form())
    errors: list[str] = []
    taken = _existing_usernames()
    parent = form.get("parent_username", "").strip().lower()
    if err := _check_account(parent, form.get("parent_password", ""), form.get("parent_password2", ""), taken):
        errors.append(err)
    taken.add(parent)
    children = []
    for i in range(1, MAX_CHILDREN_AT_SETUP + 1):
        name = form.get(f"child{i}_name", "").strip().lower()
        if not name:
            continue
        grade, pronoun = form.get(f"child{i}_grade", ""), form.get(f"child{i}_pronoun", "")
        if err := _check_account(name, form.get(f"child{i}_password", ""), None, taken):
            errors.append(err)
        if not (grade.isdigit() and 1 <= int(grade) <= 12) or pronoun not in profiles.PRONOUNS:
            errors.append(f"Pick a grade and how the tutor should refer to {name}.")
        taken.add(name)
        children.append((name, int(grade) if grade.isdigit() else 0, pronoun, form.get(f"child{i}_password", "")))
    if errors:
        keep = {k: v for k, v in form.items() if "password" not in k}  # never echo passwords back
        return _setup_page(request, errors, keep, status=400)

    auth.upsert_user(parent, "parent", form["parent_password"])
    for name, grade, pronoun, password in children:
        auth.upsert_user(name, "student", password, grade, pronoun)
    config.library_dir.mkdir(parents=True, exist_ok=True)
    user = auth.authenticate(parent, form["parent_password"])
    request.session.clear()
    request.session["uid"] = user["id"]
    return RedirectResponse("/parent/library?welcome=1", status_code=303)


@router.post("/parent/children")
async def add_child(request: Request, user=Depends(auth.require_parent)):
    form = await request.form()
    name = str(form.get("name", "")).strip().lower()
    grade, pronoun, password = str(form.get("grade", "")), str(form.get("pronoun", "")), str(form.get("password", ""))
    err = _check_account(name, password, None, _existing_usernames())
    if not err and (not grade.isdigit() or not 1 <= int(grade) <= 12 or pronoun not in profiles.PRONOUNS):
        err = "Pick a grade and how the tutor should refer to the child."
    if err:
        request.session["settings_error"] = err
        return RedirectResponse("/parent/settings#children", status_code=303)
    auth.upsert_user(name, "student", password, int(grade), pronoun)
    return RedirectResponse("/parent/settings?saved=3", status_code=303)


@router.post("/parent/children/password")
def reset_child_password(request: Request, uid: int = Form(...), password: str = Form(...), user=Depends(auth.require_parent)):
    with db.tx() as conn:
        child = conn.execute("SELECT * FROM users WHERE id = ? AND role = 'student'", (uid,)).fetchone()
    if not child:
        raise HTTPException(404)
    if len(password) < 8:
        request.session["settings_error"] = "Passwords need at least 8 characters."
        return RedirectResponse("/parent/settings#children", status_code=303)
    auth.upsert_user(child["username"], "student", password, child["grade"])
    return RedirectResponse("/parent/settings?saved=4", status_code=303)


def _safe_name(filename: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(filename or "chapter").stem).strip("._") or "chapter"
    return f"{stem[:80]}.pdf"


@router.post("/parent/library/upload")
async def upload(grade: int = Form(...), subject: str = Form(...), files: list[UploadFile] = File(...),
                 user=Depends(auth.require_parent)):
    """Save chapter PDFs into Class<grade>/<subject>/ and start a scan."""
    if not 1 <= grade <= 12 or subject not in profiles.subject_names():
        raise HTTPException(400)
    folder = config.library_dir / f"Class{grade}" / subject
    folder.mkdir(parents=True, exist_ok=True)
    saved = 0
    for f in files:
        data = await f.read(MAX_PDF_BYTES + 1)
        if not data.startswith(b"%PDF") or len(data) > MAX_PDF_BYTES:
            continue  # not a PDF, or far too big for a chapter
        (folder / _safe_name(f.filename)).write_bytes(data)
        saved += 1
    if saved:
        from .app import start_scan

        start_scan()
    return RedirectResponse(f"/parent/library?uploaded={saved}", status_code=303)
