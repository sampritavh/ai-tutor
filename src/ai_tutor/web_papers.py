"""Worksheet and test pages: hers (practice, tests, fixing mistakes) and the parent's (create, review, print)."""

import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import auth, db, papers, profiles
from .templating import templates

router = APIRouter()


def _paper(pid: int, user_id: int | None = None):
    with db.tx() as conn:
        paper = conn.execute("SELECT * FROM papers WHERE id = ?", (pid,)).fetchone()
    if not paper or (user_id is not None and paper["user_id"] != user_id):
        raise HTTPException(404)
    return paper


def _questions(pid: int):
    with db.tx() as conn:
        return conn.execute("SELECT * FROM questions WHERE paper_id = ? ORDER BY position", (pid,)).fetchall()


def _student_view(q) -> dict:
    """Everything about a question she may see. The answer key is deliberately left out."""
    return {
        "id": q["id"], "position": q["position"], "section": q["section"], "prompt": q["prompt"],
        "options": json.loads(q["options"]), "marks": q["marks"], "page": q["page"], "response": q["response"],
        "verdict": q["verdict"], "attempts": q["attempts"], "hints": json.loads(q["hints"]),
        "fixed": q["fixed"], "gave_up": q["gave_up"],
        "finished": q["verdict"] == "correct" or bool(q["fixed"]) or bool(q["gave_up"]),
    }


def _sections(qs) -> list[dict]:
    out: list[dict] = []
    for q in qs:
        if not out or out[-1]["key"] != q["section"]:
            out.append({"key": q["section"], "title": papers.sections()[q["section"]].title, "questions": []})
        out[-1]["questions"].append(q)
    return out


def _can_practise(paper) -> bool:
    """Hints and retries: always on a worksheet; on a test only once it has been handed in."""
    return paper["kind"] == "worksheet" or paper["status"] in ("submitted", "done")


def _require_worksheets(user):
    if not profiles.for_grade(user["grade"]).worksheets:
        raise HTTPException(404)  # worksheets are switched off for her grade band (content/grades.yaml)


def _require_hours(user):
    if not auth.within_hours(user["id"]):
        raise HTTPException(303, headers={"Location": "/"})


# ------------------------------------------------------------------ hers


@router.post("/papers/new")
def new_worksheet(book_id: int = Form(...), user=Depends(auth.require_student)):
    _require_worksheets(user)
    _require_hours(user)
    if papers.student_papers_today(user["id"]) >= papers.MAX_STUDENT_PAPERS_PER_DAY:
        raise HTTPException(303, headers={"Location": "/?too_many=1"})
    try:
        pid = papers.create(user["id"], "worksheet", [book_id], 6, "student")
    except ValueError:
        raise HTTPException(404)
    return RedirectResponse(f"/p/{pid}", status_code=303)


@router.get("/p/{pid}", response_class=HTMLResponse)
def paper_page(request: Request, pid: int, q: int | None = None, user=Depends(auth.require_student)):
    _require_hours(user)
    paper = _paper(pid, user["id"])
    qs = [_student_view(x) for x in _questions(pid)]
    flash = request.session.pop("flash", None)
    ctx = {"paper": paper, "questions": qs, "flash": flash, "max_hints": profiles.for_grade(paper["grade"]).max_hints,
           "max_attempts": papers.MAX_ATTEMPTS}

    if paper["status"] in ("generating", "failed"):
        return templates.TemplateResponse(request, "papers/preparing.html", ctx)

    if not paper["marked"]:  # questions only: one page of questions, then her answers; help comes from the chat
        if paper["status"] in ("submitted", "done"):
            return templates.TemplateResponse(request, "papers/open_done.html", ctx | {"sections": _sections(qs)})
        if paper["kind"] == "test" and paper["status"] == "ready":
            return templates.TemplateResponse(request, "papers/test_intro.html", ctx)
        return templates.TemplateResponse(request, "papers/open_form.html", ctx | {"sections": _sections(qs)})

    if paper["kind"] == "test" and paper["status"] == "ready":
        return templates.TemplateResponse(request, "papers/test_intro.html", ctx)
    if paper["kind"] == "test" and paper["status"] == "in_progress":
        return templates.TemplateResponse(request, "papers/test_form.html", ctx | {"sections": _sections(qs)})

    # A single question: a worksheet, or fixing a test mistake.
    if q is not None or paper["kind"] == "worksheet":
        current = next((x for x in qs if x["id"] == q), None) if q is not None else None
        if current is None and paper["kind"] == "worksheet":
            current = next((x for x in qs if not x["finished"]), None)
        if current is not None and (paper["kind"] == "worksheet" or current["verdict"] != "correct"):
            return templates.TemplateResponse(request, "papers/question.html", ctx | {"q": current})
    return templates.TemplateResponse(request, "papers/results.html", ctx)


@router.post("/p/{pid}/start")
def start_test(pid: int, user=Depends(auth.require_student)):
    _require_hours(user)
    paper = _paper(pid, user["id"])
    if paper["kind"] == "test" and paper["status"] == "ready":
        with db.tx() as conn:
            conn.execute("UPDATE papers SET status = 'in_progress', started_at = ? WHERE id = ?", (db.now(), pid))
    return RedirectResponse(f"/p/{pid}", status_code=303)


@router.post("/p/{pid}/submit")
async def submit_test(request: Request, pid: int, user=Depends(auth.require_student)):
    paper = _paper(pid, user["id"])  # no hours check: a test started in time can always be handed in
    open_paper = not paper["marked"] and (paper["status"] == "in_progress" or
                                          (paper["kind"] == "worksheet" and paper["status"] == "ready"))
    if not open_paper and (paper["kind"] != "test" or paper["status"] != "in_progress"):
        return RedirectResponse(f"/p/{pid}", status_code=303)
    form = await request.form()
    responses = {q["id"]: str(form.get(f"q{q['id']}", "")) for q in _questions(pid)}
    if open_paper:
        papers.save_answers(paper, responses, hand_in=True)
    else:
        papers.submit_test(paper, responses)
    return RedirectResponse(f"/p/{pid}", status_code=303)


def _practice_question(pid: int, qid: int, user):
    _require_hours(user)
    paper = _paper(pid, user["id"])
    if not paper["marked"] or not _can_practise(paper):  # nothing to check answers against
        raise HTTPException(404)
    q = next((x for x in _questions(pid) if x["id"] == qid), None)
    if q is None:
        raise HTTPException(404)
    return paper, q


@router.post("/p/{pid}/q/{qid}/answer")
def answer(request: Request, pid: int, qid: int, given: str = Form(""), user=Depends(auth.require_student)):
    paper, q = _practice_question(pid, qid, user)
    if not _student_view(q)["finished"] and given.strip():
        fb = papers.answer_question(paper, q, given)
        request.session["flash"] = {"qid": qid, "verdict": fb.verdict, "message": fb.message, "done": fb.done}
        if paper["kind"] == "worksheet":
            papers.finish_worksheet_if_done(pid)
    return RedirectResponse(f"/p/{pid}?q={qid}", status_code=303)


@router.post("/p/{pid}/q/{qid}/hint")
def get_hint(pid: int, qid: int, user=Depends(auth.require_student)):
    paper, q = _practice_question(pid, qid, user)
    if not _student_view(q)["finished"]:
        papers.hint(paper, q)
    return RedirectResponse(f"/p/{pid}?q={qid}", status_code=303)


@router.post("/p/{pid}/q/{qid}/ask")
async def ask_tutor(request: Request, pid: int, qid: int, user=Depends(auth.require_student)):
    """Open a chat about one question of a questions-only paper, with the question typed in for her."""
    _require_hours(user)
    paper = _paper(pid, user["id"])
    if paper["marked"] or paper["status"] in ("generating", "failed"):
        raise HTTPException(404)
    if paper["kind"] == "test" and paper["status"] not in ("submitted", "done"):
        raise HTTPException(404)  # no help during a test
    q = next((x for x in _questions(pid) if x["id"] == qid), None)
    if q is None:
        raise HTTPException(404)
    if paper["status"] in ("ready", "in_progress"):  # keep what she has written so far
        form = await request.form()
        papers.save_answers(paper, {x["id"]: str(form.get(f"q{x['id']}", "")) for x in _questions(pid)})
        q = next(x for x in _questions(pid) if x["id"] == qid)
    book_id = q["book_id"] or json.loads(paper["book_ids"])[0]
    with db.tx() as conn:
        book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        cid = conn.execute(
            "INSERT INTO conversations (user_id, grade, subject, track, book_id, started_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user["id"], book["grade"], book["subject"], book["track"], book["id"], db.now(), db.now()),
        ).lastrowid
    mine = f" My answer was {q['response']}." if q["response"] else ""
    request.session["chat_start"] = {
        "cid": cid, "back": f"/p/{pid}",
        "text": f"Can you help me with this question from my {paper['kind']}?\n\n{q['prompt']}\n\n{mine.strip()}".strip(),
    }
    return RedirectResponse(f"/c/{cid}", status_code=303)


@router.get("/p/{pid}/print", response_class=HTMLResponse)
def print_mine(request: Request, pid: int, user=Depends(auth.require_student)):
    paper = _paper(pid, user["id"])
    if paper["status"] in ("generating", "failed"):
        raise HTTPException(404)
    qs = [_student_view(x) for x in _questions(pid)]
    return templates.TemplateResponse(
        request, "papers/print.html", {"paper": paper, "sections": _sections(qs), "key": False, "name": user["username"]}
    )


# ------------------------------------------------------------------ parent


@router.get("/parent/papers", response_class=HTMLResponse)
def parent_papers(request: Request, error: str = "", user=Depends(auth.require_parent)):
    from .app import _shelves, _students

    with db.tx() as conn:
        children = [
            {"id": s["id"], "name": s["username"], "grade": s["grade"], "shelves": _shelves(conn, s["grade"])}
            for s in _students(conn)
            if profiles.for_grade(s["grade"]).worksheets
        ]
        rows = conn.execute(
            "SELECT p.*, u.username FROM papers p JOIN users u ON u.id = p.user_id ORDER BY p.id DESC LIMIT 100"
        ).fetchall()
        progress = {c["id"]: papers.chapter_progress(c["id"]) for c in children}
    return templates.TemplateResponse(
        request, "parent/papers.html", {"children": children, "papers": rows, "progress": progress, "error": error}
    )


@router.post("/parent/papers")
async def parent_create(request: Request, user=Depends(auth.require_parent)):
    form = await request.form()
    try:
        child = int(form.get("child", 0))
        kind = form.get("kind")
        if kind not in ("worksheet", "test"):
            raise ValueError
        n = max(4, min(20, int(form.get("n", 10))))
        limit = int(form.get("minutes") or 0) or None
        book_ids = [int(b) for b in form.getlist(f"books_{child}")]
        if not book_ids:
            raise ValueError
        papers.create(child, kind, book_ids, n, "parent", limit)
    except (ValueError, TypeError):
        return RedirectResponse("/parent/papers?error=Pick+a+child+and+one+or+more+chapters+from+one+subject",
                                status_code=303)
    return RedirectResponse("/parent/papers", status_code=303)


@router.get("/parent/papers/{pid}", response_class=HTMLResponse)
def parent_paper(request: Request, pid: int, user=Depends(auth.require_parent)):
    paper = _paper(pid)
    with db.tx() as conn:
        child = conn.execute("SELECT username, grade FROM users WHERE id = ?", (paper["user_id"],)).fetchone()
        flags = conn.execute("SELECT * FROM flags WHERE paper_id = ? ORDER BY id", (pid,)).fetchall()
    qs = _questions(pid)
    return templates.TemplateResponse(
        request, "parent/paper.html", {"paper": paper, "child": child, "questions": qs, "flags": flags}
    )


@router.get("/parent/papers/{pid}/print", response_class=HTMLResponse)
def parent_print(request: Request, pid: int, key: int = 0, user=Depends(auth.require_parent)):
    paper = _paper(pid)
    with db.tx() as conn:
        child = conn.execute("SELECT username FROM users WHERE id = ?", (paper["user_id"],)).fetchone()
    qs = [dict(_student_view(q), answer=q["answer"]) for q in _questions(pid)]
    return templates.TemplateResponse(
        request, "papers/print.html", {"paper": paper, "sections": _sections(qs), "key": bool(key) and bool(paper["marked"]), "name": child["username"]}
    )


@router.post("/parent/papers/{pid}/delete")
def parent_delete(pid: int, user=Depends(auth.require_parent)):
    _paper(pid)
    with db.tx() as conn:
        conn.execute("DELETE FROM papers WHERE id = ?", (pid,))
    return RedirectResponse("/parent/papers", status_code=303)
