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

from . import db, llm, notify, profiles, safety, tutor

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
    key: str
    title: str
    marks: float
    weight: int  # share of the questions
    how: str  # instructions for the question writer


SECTIONS = {
    "mcq": Section("mcq", "Choose the correct answer", 1, 3,
                   "a multiple-choice question with exactly 4 short options and exactly one correct option. "
                   "`answer` must be copied exactly from `options`. Wrong options should be believable, not silly."),
    "fill": Section("fill", "Fill in the blanks", 1, 3,
                    "a sentence with ONE blank written as ____ . `answer` is only the missing word, words or number "
                    "(1–3 words). `options` is an empty list."),
    "truefalse": Section("truefalse", "Write True or False", 1, 2,
                         "a statement that is clearly true or clearly false according to the pages. `options` is "
                         '["True", "False"] and `answer` is "True" or "False". Make about half of them false.'),
    "short": Section("short", "Answer in a word or a sentence", 2, 2,
                     "a question she can answer in one short sentence, a word or a number. `answer` is the expected "
                     "answer, as short as possible. `options` is an empty list."),
    "word": Section("word", "Solve these", 3, 2,
                    "a short real-life word problem (Indian names, rupees, everyday things) that needs 1–3 steps, "
                    "like the ones in the chapter. `answer` is the final number with its unit, e.g. \"48 crayons\". "
                    "`options` is an empty list."),
}

SUBJECT_SECTIONS = {
    "math": ["mcq", "fill", "short", "word"],
    "evs": ["mcq", "fill", "truefalse", "short"],
    "english": ["mcq", "fill", "truefalse", "short"],
    "science": ["mcq", "fill", "truefalse", "short"],
}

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


def section_counts(subject: str, n: int) -> dict[str, int]:
    """Split n questions across the subject's sections, CBSE style: more short items, fewer long ones."""
    keys = SUBJECT_SECTIONS.get(subject, SUBJECT_SECTIONS["evs"])
    weights = [SECTIONS[k].weight for k in keys]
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


def _write_batch(paper, section: Section, count: int, source: str, chapters: str, avoid: list[str]) -> list[dict]:
    p = profiles.for_grade(paper["grade"])
    subject = profiles.SUBJECT_NAMES[paper["subject"]]
    avoid_txt = "\n".join(f"- {a}" for a in avoid[-30:]) or "(none yet)"
    prompt = f"""You are writing a {'test' if paper['kind'] == 'test' else 'practice worksheet'} for a Grade {p.grade} student in India (CBSE), subject {subject}, from these chapters of her NCERT textbook: {chapters}.

Write {count} questions. Each one is {section.how}

Rules:
- Test the ideas and skills the chapter teaches, not details of the book's stories, examples, price lists or tables. She doesn't have the book open, so every question must make sense on its own.
- Maths: make up fresh numbers and everyday situations that use the chapter's method, and put every number she needs in the question. Never ask her to look something up in the book.
- Other subjects: ask her to understand, explain or apply the idea (why, what would happen, which one, give an example), not to recall which character did what or a line from a story. For English, test the chapter's grammar and word skills (adverbs, opposites, word meanings, punctuation) on fresh sentences you write, plus at most one question on what the story means; never "which word from the story" or fill in a line from it.
- Stay within what the chapter teaches; don't ask about pictures or activities.
- Simple words a {p.age}-year-old can read. Short sentences.
- Every question must have exactly one correct answer. If several words or answers could fit, add a clue that rules the others out, or ask it as a multiple-choice question.
- Use the chapter number and printed page number shown in the page headers for `chapter` and `page`.
- Don't repeat or closely copy these questions already chosen:
{avoid_txt}

Textbook pages:
{source}"""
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


def _clean(q: dict, section: Section) -> dict | None:
    if not isinstance(q, dict):
        return None
    text = str(q.get("question", "")).strip()
    answer = str(q.get("answer", "")).strip()
    options = [str(o).strip() for o in (q.get("options") or []) if str(o).strip()]
    if not text or not answer or len(text) > 400:
        return None
    if section.key == "mcq":
        if len(options) != 4 or len(set(map(_norm, options))) != 4:
            return None
        match = [o for o in options if _norm(o) == _norm(answer)]
        if len(match) != 1:
            return None
        answer = match[0]
        random.shuffle(options)
    elif section.key == "truefalse":
        if _norm(answer) not in ("true", "false"):
            return None
        answer, options = answer.strip().capitalize(), ["True", "False"]
    else:
        options = []
        if section.key == "fill" and "__" not in text:
            return None
    return {"question": text, "options": options, "answer": answer,
            "chapter": q.get("chapter"), "page": q.get("page")}


_STOP = set("""a an the is are was were be been of to in on at for and or but with by from as it its this that these
those he she they we you i his her their our your what which who whom why how when where do does did can could
will would should has have had not no yes true false choose correct answer write fill blank many much""".split())


def _words(q: dict) -> set[str]:
    text = f"{q['question']} {q['answer']}".lower()
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", text) if w not in _STOP and len(w) > 1}


def too_similar(q: dict, chosen: list[dict], threshold: float = 0.6) -> bool:
    """Same fact asked twice (e.g. a fill-in and a true/false about one sentence) counts as a repeat."""
    mine = _words(q)
    for other in chosen:
        theirs = _words(other)
        if mine and theirs and len(mine & theirs) / min(len(mine), len(theirs)) >= threshold:
            return True
    return False


def _answers_check_out(paper, section: Section, q: dict, source: str) -> bool:
    """Answer the question afresh from the same pages. Keep it only if that agrees with the key."""
    opts = f"\nChoose one of: {json.dumps(q['options'])}" if q["options"] else ""
    prompt = f"""Answer this Grade {paper['grade']} question. Use the textbook pages below for what the chapter teaches. Give just the answer, as short as possible. If the question can't be answered from the question itself and what the chapter teaches, answer "unclear".{opts}

Question: {q['question']}

Textbook pages:
{source}"""
    try:
        got = llm.chat_json([{"role": "user", "content": prompt}], ANSWER_SCHEMA)["answer"]
    except Exception:
        log.warning("answer check failed")
        return False
    return mark(paper["subject"], paper["grade"], section.key, q["question"], q["answer"], got) == "correct"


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
        for i, (key, count) in enumerate(section_counts(paper["subject"], paper["n_questions"]).items()):
            section = SECTIONS[key]
            kept: list[dict] = []
            for attempt in range(3):  # top up if the checker threw questions away
                need = count - len(kept)
                if need <= 0:
                    break
                source = _source_text(book_ids, seed=i * 3 + attempt)
                batch = _write_batch(paper, section, need + 2, source, chapters, avoid)
                checks = list(_marker.map(lambda q: _answers_check_out(paper, section, q, source), batch))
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
                    (paper_id, pos, section.key, q["question"], json.dumps(q["options"]), q["answer"], section.marks,
                     by_chapter.get(q["chapter"], book_ids[0]), q["page"] if isinstance(q["page"], int) else None),
                )
            max_score = sum(s.marks for s, _ in chosen)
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
        name = profiles.SUBJECT_NAMES[subject].split(" (")[0]
        chapters = ", ".join(str(b["chapter_no"]) for b in books)
        title = (f"{name} {'Test' if kind == 'test' else 'Worksheet'} · "
                 + (f"Ch {chapters} {books[0]['title']}" if len(books) == 1 else f"Chapters {chapters}"))
        pid = conn.execute(
            "INSERT INTO papers (user_id, kind, grade, subject, title, book_ids, n_questions, time_limit_min, "
            "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, kind, student["grade"], subject, title, json.dumps([b["id"] for b in books]), n_questions,
             time_limit_min if kind == "test" else None, created_by, db.now()),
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


def mark(subject: str, grade: int, section: str, question: str, answer: str, given: str) -> str:
    given = (given or "").strip()
    if not given:
        return "incorrect"
    if section in ("mcq", "truefalse"):
        return "correct" if _norm(given) == _norm(answer) else "incorrect"
    if _norm(given) == _norm(answer):
        return "correct"
    if _numbers(answer) and _numbers(given) == _numbers(answer):
        return "correct"  # same numbers: "48" for "48 crayons" is right; the unit isn't a trap
    prompt = f"""A Grade {grade} student answered a {profiles.SUBJECT_NAMES[subject].split(' (')[0]} question.

Question: {question}
Answer key: {answer}
Her answer: {given}

Is her answer correct? Accept the same meaning in other words, numbers written as words, the same amount in other units (4.5 kg = 4 kg 500 g), and small spelling slips (unless the question is about spelling or grammar). A different number or amount is incorrect. "partial" means half right."""
    try:
        return llm.chat_json([{"role": "user", "content": prompt}], MARK_SCHEMA)["verdict"]
    except Exception:
        log.warning("marking failed; counting as incorrect so she gets another look")
        return "incorrect"


def _score(verdict: str, marks: float) -> float:
    return {"correct": marks, "partial": marks / 2}.get(verdict, 0.0)


def _flag_and_check_wellbeing(paper, text: str) -> str | None:
    """Her typed answers get the same wellbeing and safety checks as chat. Returns a reply to show instead."""
    profile = profiles.for_grade(paper["grade"])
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
            return "That's not something for this worksheet. Let's get back to the question! 🙂"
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


PRAISE = ["Well done! 🌟", "Yes, that's right! 🎉", "Super! You got it. ⭐", "Correct — great thinking! 👏"]


def answer_question(paper, q, given: str) -> Feedback:
    """A worksheet answer, or fixing a test mistake: instant feedback, a few tries, never the answer."""
    given = given.strip()[:300]
    if reply := _flag_and_check_wellbeing(paper, given):
        return Feedback(None, reply, False)
    verdict = mark(paper["subject"], paper["grade"], q["section"], q["prompt"], q["answer"], given)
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
        return Feedback(verdict, random.choice(PRAISE), True)
    if gave_up:
        return Feedback(verdict, "Good effort! Let's leave this one for now — go through it with Mum or Dad later. 💛",
                        True)
    if verdict == "partial":
        return Feedback(verdict, "You're partly right! Have another look and try to make it complete.", False)
    left = MAX_ATTEMPTS - attempts + (0 if paper["kind"] == "worksheet" else 1)
    return Feedback(verdict, f"Not quite. Have another go — you can ask for a hint. ({left} {'try' if left == 1 else 'tries'} left)",
                    False)


def hint(paper, q) -> str:
    """The next hint on the ladder, checked so it never gives the answer away."""
    profile = profiles.for_grade(paper["grade"])
    hints = json.loads(q["hints"])
    level = len(hints) + 1
    if level > profile.max_hints:
        return ""
    with db.tx() as conn:
        pages = conn.execute(
            "SELECT text FROM chunks WHERE book_id = ? AND page = ? ORDER BY id", (q["book_id"], q["page"])
        ).fetchall() if q["page"] else []
    context = "\n\n".join(r["text"] for r in pages)[:3000]
    options = f"\nOptions: {', '.join(json.loads(q['options']))}" if json.loads(q["options"]) else ""
    tf = (" Don't use the words true, false, right or wrong." if q["section"] == "truefalse" else "")
    prompt = f"""You are a kind tutor helping a Grade {profile.grade} student with one question. {profile.style}

Question: {q['prompt']}{options}
Answer key (for you only — never say it, and never say which option is right): {q['answer']}
Her answers so far: {q['response'] or '(none yet)'}

Give hint {level} of {profile.max_hints}: {profiles.HINT_LADDER[profile.max_hints][level - 1]}.
Write 1–3 short sentences that help her think. Point to her textbook page if useful. Go straight to the hint: no praise or pep talk first (the page already encourages her).{tf}

Her textbook page:
{context or '(not available)'}"""
    text = llm.chat([{"role": "user", "content": prompt}], temperature=0.4, max_tokens=300)
    safe = not _hint_leaks(text, q) and safety.guard(q["prompt"], text).safe
    if not safe:
        page = f" on page {q['page']}" if q["page"] else ""
        text = f"Read the question again slowly, then look at what your book says about it{page}. What do you notice?"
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

    def one(q):
        given = responses.get(q["id"], "").strip()[:300]
        return q, given, mark(paper["subject"], paper["grade"], q["section"], q["prompt"], q["answer"], given)

    results = list(_marker.map(one, qs))
    with db.tx() as conn:
        for q, given, verdict in results:
            conn.execute("UPDATE questions SET response = ?, verdict = ?, attempts = 1 WHERE id = ?",
                         (given, verdict, q["id"]))
        score = sum(_score(v, q["marks"]) for q, _, v in results)
        conn.execute("UPDATE papers SET status = 'submitted', score = ?, submitted_at = ? WHERE id = ?",
                     (score, db.now(), paper["id"]))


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
