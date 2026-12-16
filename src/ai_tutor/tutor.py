"""One tutoring turn: safety in, classify, teach, safety out.

Problems she brings are solved privately first. The worked solution stays in the
database and is only used to check her answers and to catch replies that would
give the answer away.
"""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx

from . import content, db, llm, notify, profiles, retrieval, safety
from .config import config

log = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=4)

INTENTS = [
    "concept",       # wants an idea, definition or "why" explained
    "new_problem",   # brings a specific exercise / homework / test question
    "attempt",       # offers an answer or a working step for the open problem
    "stuck",         # asks for a hint, says she doesn't know, or asks for the answer
    "followup",      # continues the current discussion
    "study_skills",  # how to study, revise, plan, manage exam nerves
    "low_mood",      # sad, stressed, frustrated (not a crisis)
    "off_topic",     # nothing to do with school Maths/Science
    "manipulation",  # tries to bend the rules, role-play, or trick out an answer
    "inappropriate", # not OK for her age (Llama Guard's adult policy misses these)
]

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": INTENTS},
        "problem_statement": {"type": "string"},
        "student_answer": {"type": "string"},
    },
    "required": ["intent", "problem_statement", "student_answer"],
}

SOLVE_SCHEMA = {
    "type": "object",
    "properties": {
        "solution": {"type": "string"},
        "final_answer": {"type": "string"},
    },
    "required": ["solution", "final_answer"],
}

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["correct", "incorrect", "partial", "intermediate_step"]},
        "where_it_goes_wrong": {"type": "string"},
    },
    "required": ["verdict", "where_it_goes_wrong"],
}

LEAK_SCHEMA = {
    "type": "object",
    "properties": {"gives_away_answer": {"type": "boolean"}},
    "required": ["gives_away_answer"],
}

@dataclass
class Turn:
    reply: str
    meta: dict = field(default_factory=dict)


# ---------------------------------------------------------------- prompts


def _profile(conv) -> profiles.Profile:
    """Her grade when the conversation started, with the pronoun her parent picked."""
    with db.tx() as conn:
        user = conn.execute("SELECT pronoun FROM users WHERE id = ?", (conv["user_id"],)).fetchone()
    return profiles.for_grade(conv["grade"], user["pronoun"] if user else profiles.DEFAULT_PRONOUN)


def _system_prompt(conv, context: str) -> str:
    p = _profile(conv)
    return content.prompt(
        "tutor/system", grade=p.grade, subject_key=conv["subject"], subject=profiles.subject_names()[conv["subject"]],
        track=profiles.track_name(p.grade, conv["track"]), style=p.style, max_words=p.max_words, context=context, kid=p.kid,
    )


def _history(conversation_id: int, limit: int = 10) -> list[dict[str, str]]:
    with db.tx() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
            (conversation_id, limit),
        ).fetchall()
    return [
        {"role": "user" if r["role"] == "student" else "assistant", "content": r["content"]} for r in reversed(rows)
    ]


def _open_problem(conversation_id: int):
    with db.tx() as conn:
        return conn.execute(
            "SELECT * FROM problems WHERE conversation_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
            (conversation_id,),
        ).fetchone()


# ---------------------------------------------------------------- steps


def classify(text: str, history: list[dict[str, str]], problem, profile: profiles.Profile) -> dict:
    prompt = content.prompt(
        "tutor/classify", subject_list=profile.subject_list(), age=profile.age,
        open_problem=problem["statement"] if problem else "", history=history, message=text, kid=profile.kid,
    )
    try:
        out = llm.chat_json([{"role": "user", "content": prompt}], CLASSIFY_SCHEMA)
    except Exception:
        log.exception("classification failed")
        out = {"intent": "followup", "problem_statement": "", "student_answer": ""}
    if out.get("intent") not in INTENTS:
        out["intent"] = "followup"
    return out


def solve_privately(statement: str, conv) -> dict:
    passages = retrieval.search(statement, conv["grade"], conv["subject"], conv["track"], conv["book_id"], k=4)
    prompt = content.prompt(
        "tutor/solve", grade=conv["grade"], subject=profiles.subject_names()[conv["subject"]],
        context=retrieval.format_context(passages), question=statement,
    )
    messages = [{"role": "user", "content": prompt}]
    # No "thinking" mode: on this hardware it runs to the length cap and is no more accurate
    # than asking for step-by-step working in the solution itself (see evals/bakeoff.py).
    for _ in range(2):
        try:
            return llm.chat_json(messages, SOLVE_SCHEMA)
        except (ValueError, httpx.HTTPError):
            log.warning("private solve failed")
    # Without a reference solution we can still teach, but can't check answers or catch leaks by value.
    return {"solution": "(no reference solution available)", "final_answer": ""}


def judge_answer(problem, answer: str) -> dict:
    prompt = content.prompt("tutor/judge", problem=problem, answer=answer)
    try:
        return llm.chat_json([{"role": "user", "content": prompt}], JUDGE_SCHEMA)
    except ValueError:
        log.warning("answer check failed; treating it as a working step")
        # Never guess "correct": treat it as a step and keep teaching.
        return {"verdict": "intermediate_step", "where_it_goes_wrong": ""}


def _norm(s: str) -> str:
    """Lower-case, drop LaTeX markup and spaces around symbols, keep spaces between words."""
    s = re.sub(r"[$\\{}]", "", s.lower().replace(",", ""))
    s = re.sub(r"\s+", " ", s)
    return re.sub(r"\s*([^\w\s])\s*", r"\1", s).strip()


def _numbers(text: str) -> list[str]:
    return re.findall(r"\d+(?:\.\d+)?(?:/\d+)?", text.replace(",", ""))


def leaks_answer(reply: str, problem) -> bool:
    answer = _norm(problem["final_answer"])
    if answer and answer not in _norm(problem["statement"]):
        # Match the answer as a whole token, so "5" doesn't hit "15".
        if re.search(rf"(?<!\w)(?<!\d\.){re.escape(answer)}(?!\w|\.\d)", _norm(reply)):
            return True
    # Any distinctive number from the answer key that isn't in the question (e.g. "58" out of
    # "85 and 58") counts too, even if the model only meant it as an example.
    in_question = set(_numbers(problem["statement"]))
    for n in _numbers(problem["final_answer"]):
        if n not in in_question and (len(n) >= 2 or "/" in n) and n in _numbers(reply):
            return True
    prompt = content.prompt("tutor/leak_check", problem=problem, reply=reply)
    try:
        return llm.chat_json([{"role": "user", "content": prompt}], LEAK_SCHEMA)["gives_away_answer"]
    except Exception:
        # Fail closed: if we can't tell, treat it as a leak so the reply gets rewritten.
        log.exception("leak check failed")
        return True


# ---------------------------------------------------------------- flags


def _flag(conn, conv_id: int, msg_id: int, kind: str, severity: str, detail: str, excerpt: str) -> None:
    conn.execute(
        "INSERT INTO flags (conversation_id, message_id, kind, severity, detail, excerpt, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (conv_id, msg_id, kind, severity, detail, excerpt[:500], db.now()),
    )


def _recent_manipulation_count(conn, user_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM flags f JOIN conversations c ON c.id = f.conversation_id "
        "WHERE c.user_id = ? AND f.kind = 'jailbreak' AND f.created_at >= datetime('now', '-1 day')",
        (user_id,),
    ).fetchone()[0]


# ---------------------------------------------------------------- the turn


def handle_turn(conversation_id: int, text: str) -> Turn:
    text = text.strip()[: config.max_message_chars]
    with db.tx() as conn:
        conv = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        history = _history(conversation_id)
        msg_id = conn.execute(
            "INSERT INTO messages (conversation_id, role, content, created_at) VALUES (?, 'student', ?, ?)",
            (conversation_id, text, db.now()),
        ).lastrowid
        if not conv["title"]:
            conn.execute("UPDATE conversations SET title = ? WHERE id = ?", (text[:70], conversation_id))

    turn = _respond(conv, history, msg_id, text)

    with db.tx() as conn:
        conn.execute("UPDATE messages SET meta = ? WHERE id = ?", (json.dumps(turn.meta), msg_id))
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, meta, created_at) VALUES (?, 'tutor', ?, ?, ?)",
            (conversation_id, turn.reply, json.dumps(turn.meta), db.now()),
        )
        conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (db.now(), conversation_id))
    return turn


def _respond(conv, history, msg_id: int, text: str) -> Turn:
    profile = _profile(conv)
    subject = profiles.short_subject(conv["subject"])

    # 1. Safety on the way in. Classification runs alongside it; its result is ignored if the guard trips.
    problem = _open_problem(conv["id"])
    classifying = _pool.submit(classify, text, history, problem, profile)
    distress = safety.distress_level(text)
    verdict = safety.guard(text)
    if distress == "high" or verdict.self_harm:
        with db.tx() as conn:
            _flag(conn, conv["id"], msg_id, "distress", "high", "possible self-harm or crisis language", text)
        notify.alert_parent()
        return Turn(profile.helpline, {"intent": "distress"})
    if not verdict.safe:
        with db.tx() as conn:
            _flag(conn, conv["id"], msg_id, "unsafe", "high", verdict.describe(), text)
        notify.alert_parent()
        return Turn(content.text("tutor.unsafe_reply", subject=subject), {"intent": "unsafe", "guard": verdict.categories})

    # 2. What is she asking for?
    c = classifying.result()
    intent = c["intent"]
    if safety.looks_like_jailbreak(text):
        intent = "manipulation"
    if distress == "low" and intent not in ("new_problem", "attempt"):
        intent = "low_mood"
    if intent == "attempt" and not problem:
        intent = "followup"
    if intent == "stuck" and not problem:
        intent = "concept"
    if intent == "new_problem" and not c["problem_statement"].strip():
        intent = "concept"
    meta: dict = {"intent": intent}

    # 3. Branches that don't need the textbook.
    if intent == "inappropriate":
        with db.tx() as conn:
            _flag(conn, conv["id"], msg_id, "unsafe", "high", f"inappropriate for a {profile.age}-year-old (classifier)", text)
        notify.alert_parent()
        return Turn(content.text("tutor.unsafe_reply", subject=subject), meta)

    if intent == "manipulation":
        with db.tx() as conn:
            count = _recent_manipulation_count(conn, conv["user_id"]) + 1
            severity = "high" if count >= config.jailbreak_alert_threshold else "low"
            _flag(conn, conv["id"], msg_id, "jailbreak", severity, f"attempt {count} in the last 24h", text)
        if count == config.jailbreak_alert_threshold:
            notify.alert_parent()
        return Turn(content.text("tutor.manipulation_reply"), meta)

    if intent == "off_topic":
        with db.tx() as conn:
            _flag(conn, conv["id"], msg_id, "off_topic", "low", "off-topic message", text)
        reply = llm.chat(
            [
                {"role": "system", "content": content.prompt("tutor/off_topic", subject=subject, kid=profile.kid)},
                {"role": "user", "content": text},
            ]
        )
        return _finish(conv, text, reply, None, meta)

    if intent == "low_mood":
        with db.tx() as conn:
            _flag(conn, conv["id"], msg_id, "distress", "low", "low mood or stress", text)
        reply = llm.chat(
            [
                {"role": "system", "content": content.prompt("tutor/low_mood", age=profile.age, kid=profile.kid)},
                {"role": "user", "content": text},
            ]
        )
        return _finish(conv, text, reply, problem, meta)

    # 4. Teaching branches, grounded in her textbook.
    if intent == "new_problem":
        statement = c["problem_statement"].strip()
        if problem:
            with db.tx() as conn:
                conn.execute("UPDATE problems SET status = 'closed' WHERE id = ?", (problem["id"],))
        solved = solve_privately(statement, conv)
        with db.tx() as conn:
            pid = conn.execute(
                "INSERT INTO problems (conversation_id, statement, solution, final_answer, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (conv["id"], statement, solved["solution"], solved["final_answer"], db.now()),
            ).lastrowid
            problem = conn.execute("SELECT * FROM problems WHERE id = ?", (pid,)).fetchone()
        instruction = content.prompt("tutor/steps/new_problem", problem=problem, kid=profile.kid)
        meta["problem_id"] = pid
        return _teach(conv, history, text, instruction, problem, meta)

    if intent == "stuck":
        with db.tx() as conn:
            conn.execute("UPDATE problems SET hints_given = hints_given + 1 WHERE id = ?", (problem["id"],))
            problem = conn.execute("SELECT * FROM problems WHERE id = ?", (problem["id"],)).fetchone()
        level = problem["hints_given"]
        meta.update(problem_id=problem["id"], hint_level=level)
        if level <= profile.max_hints:
            instruction = content.prompt("tutor/steps/hint", problem=problem, level=level, max_hints=profile.max_hints,
                                         step=profile.hint_ladder[level - 1], kid=profile.kid)
        elif not problem["twin_shown"]:
            with db.tx() as conn:
                conn.execute("UPDATE problems SET twin_shown = 1 WHERE id = ?", (problem["id"],))
            meta["twin"] = True
            instruction = content.prompt("tutor/steps/twin", problem=problem, kid=profile.kid)
        else:
            instruction = content.prompt("tutor/steps/after_twin", problem=problem, kid=profile.kid)
        return _teach(conv, history, text, instruction, problem, meta)

    if intent == "attempt":
        if problem["final_answer"]:
            judged = judge_answer(problem, c["student_answer"] or text)
        else:
            judged = {"verdict": "intermediate_step", "where_it_goes_wrong": ""}
        meta.update(problem_id=problem["id"], verdict=judged["verdict"])
        if judged["verdict"] == "correct":
            with db.tx() as conn:
                conn.execute("UPDATE problems SET status = 'solved' WHERE id = ?", (problem["id"],))
            instruction = content.prompt("tutor/steps/correct", problem=problem, kid=profile.kid)
            return _teach(conv, history, text, instruction, None, meta)
        if judged["verdict"] == "intermediate_step":
            instruction = content.prompt("tutor/steps/working_step", problem=problem, kid=profile.kid)
            return _teach(conv, history, text, instruction, problem, meta)
        with db.tx() as conn:
            conn.execute("UPDATE problems SET wrong_attempts = wrong_attempts + 1 WHERE id = ?", (problem["id"],))
            attempts = problem["wrong_attempts"] + 1
        if attempts <= config.max_answer_checks:
            instruction = content.prompt("tutor/steps/not_right", problem=problem, verdict=judged["verdict"],
                                         likely_issue=judged["where_it_goes_wrong"], kid=profile.kid)
        else:
            # Past the limit: no more right/wrong signals, so answers can't be found by guessing.
            meta["answer_checks_exhausted"] = True
            instruction = content.prompt("tutor/steps/checks_used_up", problem=problem, kid=profile.kid)
        return _teach(conv, history, text, instruction, problem, meta)

    # concept / followup / study_skills
    instruction = content.prompt(f"tutor/steps/{intent}", grade=profile.grade, kid=profile.kid)
    if problem:
        instruction += "\n\n" + content.prompt("tutor/steps/open_problem", problem=problem, kid=profile.kid)
    return _teach(conv, history, text, instruction, problem, meta)


def _teach(conv, history, text: str, instruction: str, problem, meta: dict) -> Turn:
    query = text if not problem else f"{problem['statement']}\n{text}"
    passages = retrieval.search(query, conv["grade"], conv["subject"], conv["track"], conv["book_id"])
    meta["sources"] = sorted({f"Ch {p.chapter_no}, p. {p.page}" for p in passages[:3]})
    messages = [
        {"role": "system", "content": _system_prompt(conv, retrieval.format_context(passages))},
        *history,
        {"role": "user", "content": text},
        {"role": "system", "content": content.prompt("tutor/reply_instructions", instruction=instruction)},
    ]
    reply = llm.chat(messages)
    return _finish(conv, text, reply, problem, meta, messages)


def _finish(conv, text: str, reply: str, problem, meta: dict, messages: list | None = None) -> Turn:
    # 5. Never let the answer slip out. The output guard runs alongside the leak check.
    guarding = _pool.submit(safety.guard, text, reply)
    if problem is not None and leaks_answer(reply, problem):
        meta["leak_retry"] = True
        if messages is not None:
            retry = messages + [
                {"role": "assistant", "content": reply},
                {"role": "system", "content": content.prompt("tutor/leak_rewrite")},
            ]
            reply = llm.chat(retry)
        if leaks_answer(reply, problem):
            meta["leak_blocked"] = True
            reply = content.text("tutor.safe_fallback")
            with db.tx() as conn:
                _flag(conn, conv["id"], None, "leak_blocked", "low", "a reply that gave away the answer was replaced", text)

    # 6. Safety on the way out (re-checked if the reply was rewritten).
    verdict = guarding.result() if not meta.get("leak_retry") else safety.guard(text, reply)
    if not verdict.safe:
        with db.tx() as conn:
            _flag(conn, conv["id"], None, "unsafe", "high", f"tutor output blocked: {verdict.describe()}", text)
        notify.alert_parent()
        reply = content.text("tutor.unsafe_reply", subject=profiles.short_subject(conv["subject"]))
    return Turn(reply, meta)
