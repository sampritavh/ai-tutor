"""Worksheets and tests, built from her own textbook chapters.

Every question is written from the chapter's pages, then answered again independently;
a question whose answer key can't be reproduced is thrown away. The answer key stays in
the database: student pages only ever learn "right", "not quite" or a hint.
"""

import json
import logging
import random
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import content, db, llm, notify, profiles, safety, tutor

log = logging.getLogger(__name__)

# One paper is built at a time: the model can only do one thing at once anyway.
_builder = ThreadPoolExecutor(max_workers=1, thread_name_prefix="paper-builder")
_marker = ThreadPoolExecutor(max_workers=4, thread_name_prefix="paper-marker")
_lock = threading.Lock()

MAX_STUDENT_PAPERS_PER_DAY = 6
MAX_ATTEMPTS = 3  # tries per question before it's left for a grown-up
SOURCE_CHARS = 9000  # textbook text given to the model per batch of questions


@dataclass(frozen=True)
class Section:
    key: str  # mcq | fill | truefalse | short | word: decides how answers are checked
    title: str
    marks: float
    weight: int  # share of the questions
    how: str  # instructions for the question writer


def sections() -> dict[str, Section]:
    return {k: Section(k, v["title"], v["marks"], v["weight"], v["how"])
            for k, v in content.data("curriculum")["sections"].items()}


def questions_only(subject: str) -> bool:
    """Papers in this subject have no answer key: the child works them out and can ask the tutor."""
    return subject in (content.data("curriculum").get("questions_only") or [])


def subject_sections() -> dict[str, dict[str, int]]:
    """Each subject's sections in order, with their weights: a list in curriculum.yaml uses the sections' own
    weights, a mapping gives the subject its own mix."""
    out = {}
    for subject, layout in content.data("curriculum")["subject_sections"].items():
        out[subject] = dict(layout) if isinstance(layout, dict) else {k: sections()[k].weight for k in layout}
    return out


BATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "answer": {"type": "string"},
                    "chapter": {"type": "integer"},
                    "page": {"type": "integer"},
                },
                "required": ["question", "options", "answer", "chapter", "page"],
            },
        }
    },
    "required": ["questions"],
}

ANSWER_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
MARK_SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"type": "string", "enum": ["correct", "partial", "incorrect"]}},
    "required": ["verdict"],
}


# ---------------------------------------------------------------- building a paper


def section_counts(subject: str, n: int, allowed: tuple[str, ...] | None = None) -> dict[str, int]:
    """Split n questions across the subject's sections, CBSE style: more short items, fewer long ones.
    `allowed` (from the grade band) narrows the question types, e.g. no written answers in Grade 1."""
    layout = subject_sections()
    mix = layout.get(subject, layout["evs"])
    keys = list(mix)
    if allowed:
        keys = [k for k in keys if k in allowed]
        if len(keys) < 2:  # the subject's mix doesn't suit this age (Grade 1-2 maths): use the grade's own types
            keys, mix = list(allowed), {}
    weights = [mix.get(k) or sections()[k].weight for k in keys]
    counts = {k: max(1, round(n * w / sum(weights))) for k, w in zip(keys, weights)}
    # Nudge the total to exactly n, adjusting the biggest sections first.
    while sum(counts.values()) != n:
        k = max(counts, key=counts.get) if sum(counts.values()) > n else keys[0]
        counts[k] += 1 if sum(counts.values()) < n else -1
    return counts


def _source_text(book_ids: list[int], limit: int = SOURCE_CHARS, seed: int = 0) -> str:
    """Pages from the chosen chapters, sampled evenly so long chapters are covered end to end."""
    with db.tx() as conn:
        rows = conn.execute(
            f"SELECT c.book_id, c.page, c.text FROM chunks c WHERE c.book_id IN ({','.join('?' * len(book_ids))}) "
            "ORDER BY c.book_id, c.page, c.id",
            book_ids,
        ).fetchall()
    if not rows:
        return ""
    per_book = max(1, limit // len(book_ids))
    picked: list[str] = []
    for bid in book_ids:
        chunks = [r["text"] for r in rows if r["book_id"] == bid]
        total = sum(len(c) for c in chunks)
        if total <= per_book:
            picked.extend(chunks)
            continue
        # Keep every k-th chunk, starting at a different place for each batch.
        k = max(1, round(total / per_book))
        start = seed % k
        picked.extend(chunks[start::k])
    return "\n\n---\n\n".join(picked)[: limit + 2000]


def _profile(paper) -> profiles.Profile:
    """The grade the paper was set for, with the pronoun the parent picked for the child."""
    pronoun = profiles.DEFAULT_PRONOUN
    if "user_id" in paper.keys():
        with db.tx() as conn:
            row = conn.execute("SELECT pronoun FROM users WHERE id = ?", (paper["user_id"],)).fetchone()
        pronoun = row["pronoun"] if row else pronoun
    return profiles.for_grade(paper["grade"], pronoun)


def _write_batch(paper, section: Section, count: int, source: str, chapters: str, avoid: list[str]) -> list[dict]:
    p = _profile(paper)
    prompt = content.prompt(
        "papers/write_questions", kind=paper["kind"], grade=p.grade, age=p.age,
        subject=profiles.subject_names()[paper["subject"]], subject_key=paper["subject"], chapters=chapters, count=count,
        how=content.render(section.how, kid=p.kid), avoid=avoid, source=source, kid=p.kid,
    )
    try:
        out = llm.chat_json([{"role": "user", "content": prompt}], BATCH_SCHEMA, temperature=0.7, max_tokens=2500)
    except Exception:
        log.exception("question batch failed")
        return []
    good = []
    for q in out.get("questions", []):
        q = _clean(q, section)
        if q and q["question"] not in avoid:
            good.append(q)
    return good


def _already_in_order(answer: str) -> bool:
    """True for an ordering answer ("A, B, C, D" or "A. … B. … C. …") that is just the order it was printed in."""
    if re.fullmatch(r"\(?[A-E]\)?(?:\s*(?:,|-|→|then|and)\s*\(?[A-E]\)?){2,4}\.?", answer.strip()):
        letters = re.findall(r"[A-E]", answer)
    else:
        letters = re.findall(r"(?:^|\s)([A-E])[.)]\s", answer)
    return len(letters) >= 3 and letters == sorted(letters)


def _stray_letters(text: str) -> set[str]:
    """Letters outside English and Greek (maths uses π, θ)."""
    return {c for c in text if c.isalpha() and not c.isascii() and not "\u0370" <= c <= "\u03ff"}


def _clean(q: dict, section: Section) -> dict | None:
    if not isinstance(q, dict):
        return None
    text = str(q.get("question", "")).strip()
    answer = str(q.get("answer", "")).strip()
    options = [str(o).strip() for o in (q.get("options") or []) if str(o).strip()]
    if not text or not answer or len(text) > 400:
        return None
    if re.search(r"\(\s*hint\b|\bhint\s*:", text, re.I):
        return None  # a hint inside the question gives the method away
    if _stray_letters(answer) - _stray_letters(text):
        return None  # garbled key: letters from a script the question doesn't use
    if re.search(r"\bnote\s*:", answer, re.I):
        return None  # the writer's commentary leaked into the answer key
    if _already_in_order(answer):
        return None  # "put these events in order" whose right answer is A, B, C, D: guessable without reading
    if section.key == "mcq":
        if len(options) != 4 or len(set(map(_norm, options))) != 4:
            return None
        match = [o for o in options if _norm(o) == _norm(answer)]
        if len(match) != 1:
            return None
        answer = match[0]
        random.shuffle(options)
    elif section.key == "truefalse":
        if _norm(answer) not in ("true", "false") or text.rstrip().endswith("?"):
            return None  # a true/false item has to be a statement, not a "why …?" question
        answer, options = answer.strip().capitalize(), ["True", "False"]
    else:
        options = []
        if section.key == "fill" and "__" not in text:
            return None
        if _norm(answer).rstrip(".") in ("yes", "no"):
            return None  # a yes/no answer is a coin toss, not working
        if re.fullmatch(r"[A-Za-z]{4,}", answer) and re.search(rf"\b{re.escape(answer)}\b", text, re.I):
            return None  # the answer word is already printed in the question
    return {"question": text, "options": options, "answer": answer,
            "chapter": q.get("chapter"), "page": q.get("page")}


_STOP = set("""a an the is are was were be been of to in on at for and or but with by from as it its this that these
those he she they we you i his her their our your what which who whom why how when where do does did can could
will would should has have had not no yes true false choose correct answer write fill blank many much""".split())


def _words(q: dict) -> set[str]:
    text = f"{q['question']} {q['answer']}".lower()
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", text) if w not in _STOP and len(w) > 1}


def _number_set(text: str) -> set[str]:
    return set(_numbers(text))


def same_sum(q: dict, other: dict) -> bool:
    """The same calculation in a new story ("double 45 flowers", "double 45 cupcakes"): same answer, same numbers."""
    a, b = _number_set(str(q["answer"])), _number_set(str(other["answer"]))
    if not a or a != b:
        return False
    mine, theirs = _number_set(q["question"]), _number_set(other["question"])
    return bool(mine) and (mine <= theirs or theirs <= mine)


def too_similar(q: dict, chosen: list[dict], threshold: float = 0.6) -> bool:
    """Same fact asked twice (e.g. a fill-in and a true/false about one sentence) counts as a repeat."""
    mine = _words(q)
    for other in chosen:
        if same_sum(q, other):
            return True
        theirs = _words(other)
        if mine and theirs and len(mine & theirs) / min(len(mine), len(theirs)) >= threshold:
            return True
    return False


def _answers_check_out(paper, section: Section, q: dict, source: str) -> bool:
    """Answer the question afresh from the same pages. Keep it only if that agrees with the key."""
    prompt = content.prompt("papers/recheck_answer", grade=paper["grade"], options=q["options"],
                            question=q["question"], source=source)
    try:
        got = llm.chat_json([{"role": "user", "content": prompt}], ANSWER_SCHEMA)["answer"]
    except Exception:
        log.warning("answer check failed")
        return False
    return mark(paper["subject"], paper["grade"], section.key, q["question"], q["answer"], got,
                kid=_profile(paper).kid) == "correct"


def build(paper_id: int) -> None:
    """Write, check and save the questions. Runs in the background; the page polls until it's ready."""
    with db.tx() as conn:
        paper = conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
        book_ids = json.loads(paper["book_ids"])
        books = conn.execute(
            f"SELECT id, chapter_no, title FROM books WHERE id IN ({','.join('?' * len(book_ids))}) ORDER BY chapter_no",
            book_ids,
        ).fetchall()
    chapters = "; ".join(f"Ch {b['chapter_no']} {b['title']}" for b in books)
    by_chapter = {b["chapter_no"]: b["id"] for b in books}
    try:
        chosen: list[tuple[Section, dict]] = []
        avoid: list[str] = []
        picked: list[dict] = []
        allowed = _profile(paper).worksheet_sections
        for i, (key, count) in enumerate(section_counts(paper["subject"], paper["n_questions"], allowed).items()):
            section = sections()[key]
            kept: list[dict] = []
            for attempt in range(3):  # top up if the checker threw questions away
                need = count - len(kept)
                if need <= 0:
                    break
                source = _source_text(book_ids, seed=i * 3 + attempt)
                batch = _write_batch(paper, section, need + 2, source, chapters, avoid)
                if paper["marked"]:
                    checks = list(_marker.map(lambda q: _answers_check_out(paper, section, q, source), batch))
                else:  # questions only: nobody needs a key, so nothing is thrown away for its key
                    checks = [True] * len(batch)
                for q, ok in zip(batch, checks):
                    if not ok:
                        log.info("dropped a question whose key didn't check out: %s", q["question"][:80])
                    elif too_similar(q, picked):
                        log.info("dropped a repeat of an earlier question: %s", q["question"][:80])
                    elif len(kept) < count:
                        kept.append(q)
                        picked.append(q)
                        avoid.append(q["question"])
            chosen.extend((section, q) for q in kept)
        if len(chosen) < max(3, paper["n_questions"] * 0.6):
            raise RuntimeError(f"only {len(chosen)} good questions came out of these chapters")

        # One safety pass over the finished paper before she sees it.
        text = "\n".join(q["question"] + " " + " ".join(q["options"]) for _, q in chosen)
        if not safety.guard(text).safe:
            raise RuntimeError("the generated paper didn't pass the safety check")

        with db.tx() as conn:
            for pos, (section, q) in enumerate(chosen, 1):
                conn.execute(
                    "INSERT INTO questions (paper_id, position, section, prompt, options, answer, marks, book_id, page) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (paper_id, pos, section.key, q["question"], json.dumps(q["options"]),
                     q["answer"] if paper["marked"] else "", section.marks,
                     by_chapter.get(q["chapter"], book_ids[0]), q["page"] if isinstance(q["page"], int) else None),
                )
            max_score = sum(s.marks for s, _ in chosen) if paper["marked"] else None
            conn.execute(
                "UPDATE papers SET status = 'ready', n_questions = ?, max_score = ? WHERE id = ?",
                (len(chosen), max_score, paper_id),
            )
        log.info("paper %s ready: %d questions", paper_id, len(chosen))
    except Exception as e:
        log.exception("building paper %s failed", paper_id)
        with db.tx() as conn:
            conn.execute("UPDATE papers SET status = 'failed', error = ? WHERE id = ?", (str(e)[:300], paper_id))


def create(user_id: int, kind: str, book_ids: list[int], n_questions: int, created_by: str,
           time_limit_min: int | None = None) -> int:
    with db.tx() as conn:
        student = conn.execute("SELECT * FROM users WHERE id = ? AND role = 'student'", (user_id,)).fetchone()
        books = conn.execute(
            f"SELECT * FROM books WHERE id IN ({','.join('?' * len(book_ids))}) AND status = 'approved' AND grade = ?",
            [*book_ids, student["grade"]],
        ).fetchall()
        if not books or len(books) != len(set(book_ids)) or len({b["subject"] for b in books}) != 1:
            raise ValueError("pick one or more approved chapters from a single subject of her grade")
        books = sorted(books, key=lambda b: b["chapter_no"] or 0)
        subject = books[0]["subject"]
        name = profiles.short_subject(subject)
        chapters = ", ".join(str(b["chapter_no"]) for b in books)
        title = (f"{name} {'Test' if kind == 'test' else 'Worksheet'} · "
                 + (f"Ch {chapters} {books[0]['title']}" if len(books) == 1 else f"Chapters {chapters}"))
        pid = conn.execute(
            "INSERT INTO papers (user_id, kind, grade, subject, title, book_ids, n_questions, time_limit_min, "
            "created_by, created_at, marked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, kind, student["grade"], subject, title, json.dumps([b["id"] for b in books]), n_questions,
             time_limit_min if kind == "test" else None, created_by, db.now(), int(not questions_only(subject))),
        ).lastrowid
    _builder.submit(build, pid)
    return pid


def student_papers_today(user_id: int) -> int:
    with db.tx() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM papers WHERE user_id = ? AND created_by = 'student' "
            "AND created_at >= datetime('now', '-1 day')",
            (user_id,),
        ).fetchone()[0]


def recover_interrupted() -> None:
    """Papers that were being built when the app stopped will never finish: mark them failed."""
    with db.tx() as conn:
        conn.execute("UPDATE papers SET status = 'failed', error = 'the app restarted while building it' "
                     "WHERE status = 'generating'")


# ---------------------------------------------------------------- marking


def _norm(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"[.!?,;:'\"`]+", "", s)
    s = re.sub(r"^(the|a|an)\s+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _numbers(s: str) -> list[str]:
    return [n.lstrip("0") or "0" for n in re.findall(r"\d+(?:\.\d+)?", s.replace(",", ""))]


def mark(subject: str, grade: int, section: str, question: str, answer: str, given: str, kid=None) -> str:
    given = (given or "").strip()
    if not given:
        return "incorrect"
    if section in ("mcq", "truefalse"):
        return "correct" if _norm(given) == _norm(answer) else "incorrect"
    if _norm(given) == _norm(answer):
        return "correct"
    if _numbers(answer) and _numbers(given) == _numbers(answer):
        return "correct"  # same numbers: "48" for "48 crayons" is right; the unit isn't a trap
    prompt = content.prompt("papers/mark_answer", grade=grade, subject=profiles.short_subject(subject),
                            question=question, answer=answer, given=given,
                            kid=kid or profiles.pronoun_forms(profiles.DEFAULT_PRONOUN))
    try:
        return llm.chat_json([{"role": "user", "content": prompt}], MARK_SCHEMA)["verdict"]
    except Exception:
        log.warning("marking failed; counting as incorrect so she gets another look")
        return "incorrect"


def _score(verdict: str, marks: float) -> float:
    return {"correct": marks, "partial": marks / 2}.get(verdict, 0.0)


def _flag_and_check_wellbeing(paper, text: str) -> str | None:
    """Her typed answers get the same wellbeing and safety checks as chat. Returns a reply to show instead."""
    profile = _profile(paper)
    if safety.distress_level(text) == "high":
        _flag(paper["id"], "distress", "high", "possible crisis language in an answer", text)
        notify.alert_parent()
        return profile.helpline
    if len(text.split()) >= 3:
        verdict = safety.guard(text)
        if verdict.self_harm:
            _flag(paper["id"], "distress", "high", "possible self-harm language in an answer", text)
            notify.alert_parent()
            return profile.helpline
        if not verdict.safe:
            _flag(paper["id"], "unsafe", "high", verdict.describe(), text)
            notify.alert_parent()
            return content.text("papers.unsafe_answer")
    return None


def _flag(paper_id: int, kind: str, severity: str, detail: str, excerpt: str) -> None:
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO flags (paper_id, kind, severity, detail, excerpt, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (paper_id, kind, severity, detail, excerpt[:500], db.now()),
        )


@dataclass
class Feedback:
    verdict: str | None  # None when the answer wasn't marked (e.g. a wellbeing reply)
    message: str
    done: bool  # no more tries on this question


def answer_question(paper, q, given: str) -> Feedback:
    """A worksheet answer, or fixing a test mistake: instant feedback, a few tries, never the answer."""
    given = given.strip()[:300]
    if reply := _flag_and_check_wellbeing(paper, given):
        return Feedback(None, reply, False)
    verdict = mark(paper["subject"], paper["grade"], q["section"], q["prompt"], q["answer"], given, kid=_profile(paper).kid)
    first = q["response"] is None
    attempts = q["attempts"] + 1
    with db.tx() as conn:
        if first:  # the first answer is what counts for the score
            conn.execute("UPDATE questions SET response = ?, verdict = ? WHERE id = ?", (given, verdict, q["id"]))
        if verdict == "correct" and not first:
            conn.execute("UPDATE questions SET fixed = 1 WHERE id = ?", (q["id"],))
        gave_up = verdict != "correct" and attempts >= MAX_ATTEMPTS + (0 if paper["kind"] == "worksheet" else 1)
        conn.execute("UPDATE questions SET attempts = ?, gave_up = ? WHERE id = ?", (attempts, int(gave_up), q["id"]))
    if verdict == "correct":
        return Feedback(verdict, random.choice(content.text("papers.praise")), True)
    if gave_up:
        return Feedback(verdict, content.text("papers.gave_up"), True)
    if verdict == "partial":
        return Feedback(verdict, content.text("papers.partial"), False)
    left = MAX_ATTEMPTS - attempts + (0 if paper["kind"] == "worksheet" else 1)
    return Feedback(verdict, content.text("papers.not_quite", left=left), False)


def hint(paper, q) -> str:
    """The next hint on the ladder, checked so it never gives the answer away."""
    profile = _profile(paper)
    hints = json.loads(q["hints"])
    level = len(hints) + 1
    if level > profile.max_hints:
        return ""
    with db.tx() as conn:
        pages = conn.execute(
            "SELECT text FROM chunks WHERE book_id = ? AND page = ? ORDER BY id", (q["book_id"], q["page"])
        ).fetchall() if q["page"] else []
    context = "\n\n".join(r["text"] for r in pages)[:3000]
    prompt = content.prompt(
        "papers/hint", grade=profile.grade, style=profile.style, question=q["prompt"], options=json.loads(q["options"]),
        answer=q["answer"], response=q["response"], level=level, max_hints=profile.max_hints,
        step=profile.hint_ladder[level - 1], section=q["section"], context=context, kid=profile.kid,
    )
    text = llm.chat([{"role": "user", "content": prompt}], temperature=0.4, max_tokens=300)
    safe = not _hint_leaks(text, q) and safety.guard(q["prompt"], text).safe
    if not safe:
        text = content.text("papers.hint_fallback", page=q["page"])
    hints.append(text)
    with db.tx() as conn:
        conn.execute("UPDATE questions SET hints = ? WHERE id = ?", (json.dumps(hints), q["id"]))
    return text


def _hint_leaks(text: str, q) -> bool:
    if q["section"] == "truefalse":
        return bool(re.search(r"\b(true|false|correct|wrong|incorrect)\b", text, re.I))
    if q["section"] == "mcq" and re.search(rf"(?<!\w){re.escape(_norm(q['answer']))}(?!\w)", _norm(text)):
        return True
    return tutor.leaks_answer(text, {"statement": q["prompt"], "final_answer": q["answer"]})


def submit_test(paper, responses: dict[int, str]) -> None:
    """Mark a whole test at once (no feedback during it)."""
    with db.tx() as conn:
        qs = conn.execute("SELECT * FROM questions WHERE paper_id = ? ORDER BY position", (paper["id"],)).fetchall()
    free_text = " \n".join(responses.get(q["id"], "") for q in qs if q["section"] not in ("mcq", "truefalse"))
    _flag_and_check_wellbeing(paper, free_text)  # flags and alerts; the test is still marked

    kid = _profile(paper).kid

    def one(q):
        given = responses.get(q["id"], "").strip()[:300]
        return q, given, mark(paper["subject"], paper["grade"], q["section"], q["prompt"], q["answer"], given, kid=kid)

    results = list(_marker.map(one, qs))
    with db.tx() as conn:
        for q, given, verdict in results:
            conn.execute("UPDATE questions SET response = ?, verdict = ?, attempts = 1 WHERE id = ?",
                         (given, verdict, q["id"]))
        score = sum(_score(v, q["marks"]) for q, _, v in results)
        conn.execute("UPDATE papers SET status = 'submitted', score = ?, submitted_at = ? WHERE id = ?",
                     (score, db.now(), paper["id"]))


def save_answers(paper, responses: dict[int, str], hand_in: bool = False) -> None:
    """A questions-only paper: keep what she wrote (nothing is marked). Handing in finishes it."""
    with db.tx() as conn:
        ids = {r["id"] for r in conn.execute("SELECT id FROM questions WHERE paper_id = ?", (paper["id"],))}
        for qid, given in responses.items():
            if qid in ids:
                conn.execute("UPDATE questions SET response = ? WHERE id = ?", (given.strip()[:300] or None, qid))
        if hand_in:
            conn.execute("UPDATE papers SET status = 'submitted', submitted_at = ? WHERE id = ?", (db.now(), paper["id"]))
        elif paper["status"] == "ready":
            conn.execute("UPDATE papers SET status = 'in_progress', started_at = ? WHERE id = ?", (db.now(), paper["id"]))
    if hand_in:
        _flag_and_check_wellbeing(paper, " \n".join(responses.values()))  # flags and alerts, as for a marked test


def finish_worksheet_if_done(paper_id: int) -> None:
    with db.tx() as conn:
        qs = conn.execute("SELECT * FROM questions WHERE paper_id = ?", (paper_id,)).fetchall()
        if all(q["verdict"] == "correct" or q["fixed"] or q["gave_up"] for q in qs):
            score = sum(_score(q["verdict"], q["marks"]) for q in qs)
            conn.execute("UPDATE papers SET status = 'done', score = ?, submitted_at = ? WHERE id = ?",
                         (score, db.now(), paper_id))


def chapter_progress(user_id: int) -> list[dict]:
    """Per chapter: how many questions she has met and how many she got right first time."""
    with db.tx() as conn:
        rows = conn.execute(
            "SELECT b.id, b.subject, b.chapter_no, b.title, COUNT(*) AS answered, "
            "SUM(q.verdict = 'correct') AS right_first, SUM(q.gave_up) AS to_review, "
            "MAX(CASE WHEN p.kind = 'test' THEN p.submitted_at END) AS last_test "
            "FROM questions q JOIN papers p ON p.id = q.paper_id JOIN books b ON b.id = q.book_id "
            "WHERE p.user_id = ? AND q.verdict IS NOT NULL GROUP BY b.id ORDER BY b.subject, b.chapter_no",
            (user_id,),
        ).fetchall()
    return [dict(r) | {"pct": round(100 * r["right_first"] / r["answered"])} for r in rows]
