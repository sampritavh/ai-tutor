"""Worksheets and tests. The model is replaced by a predictable fake, so these run in seconds."""

import json
import re

import pytest
from fastapi.testclient import TestClient
from test_app import LAN, _uid, setup, student  # noqa: F401  (setup is the shared autouse fixture)

from ai_tutor import db, llm, notify, papers, safety, tutor
from ai_tutor.app import app

KEYS: dict[str, str] = {}  # question text -> answer key, for the fake answer-checker


TOPICS = ("mango", "river", "kite", "pebble", "tiger", "rainbow", "bicycle", "lantern", "peacock", "cloud",
          "drum", "banyan", "camel", "ladder", "parrot", "teapot", "monsoon", "anchor", "violin", "turnip",
          "glacier", "falcon", "compass", "saffron", "harbour", "walnut", "comet", "squirrel", "temple", "marble")


def fake_question(section: str, i: int) -> dict:
    n = len(KEYS) + 1
    t = TOPICS[n % len(TOPICS)] + str(n)  # each question about something different, so none look like repeats
    if section == "mcq":
        q = {"question": f"Pick the {t}", "options": [t, f"x{n}", f"y{n}", f"z{n}"], "answer": t}
    elif section == "truefalse":
        q = {"question": f"The {t} sings.", "options": ["True", "False"], "answer": "True"}
    elif section == "fill":
        q = {"question": f"The {t} is ____.", "options": [], "answer": f"honeykey{n}"}
    else:
        q = {"question": f"Why the {t}?", "options": [], "answer": f"secretkey{n}"}
    KEYS[q["question"]] = q["answer"]
    return q | {"chapter": 2, "page": 14}


@pytest.fixture(autouse=True)
def fake_model(monkeypatch):
    KEYS.clear()
    broken: set[str] = set()  # questions whose key the checker should "fail" to reproduce

    def chat_json(messages, schema, **kw):
        prompt = messages[-1]["content"]
        if schema is papers.BATCH_SCHEMA:
            count = int(re.search(r"Write (\d+) questions", prompt).group(1))
            section = next(k for k, s in papers.sections().items() if s.how.split("{{")[0] in prompt)
            return {"questions": [fake_question(section, i) for i in range(count)]}
        if schema is papers.ANSWER_SCHEMA:
            q = re.search(r"Question: (.*)", prompt).group(1).strip()
            return {"answer": "nope" if q in broken else KEYS[q]}
        if schema is papers.MARK_SCHEMA:
            return {"verdict": "incorrect"}
        raise AssertionError("unexpected model call")

    monkeypatch.setattr(llm, "chat_json", chat_json)
    monkeypatch.setattr(llm, "chat", lambda messages, **kw: "Think about what roots do for a plant.")
    monkeypatch.setattr(safety, "guard", lambda *a, **k: safety.Verdict(safe=True, categories=[]))
    monkeypatch.setattr(tutor, "leaks_answer", lambda reply, problem: False)
    monkeypatch.setattr(notify, "alert_parent", lambda: None)
    # Build papers straight away instead of on the background thread.
    monkeypatch.setattr(papers._builder, "submit", lambda fn, *a: fn(*a))
    return broken


def parent():
    c = TestClient(app, client=("127.0.0.1", 50000))
    c.post("/parent/login", data={"username": "parent", "password": "parent-password"})
    return c


def make(kind="test", n=8, minutes=20) -> int:
    r = parent().post("/parent/papers", data={"child": _uid("little"), "kind": kind, "n": n, "minutes": minutes,
                                              f"books_{_uid('little')}": "3"}, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    with db.tx() as conn:
        return conn.execute("SELECT MAX(id) FROM papers").fetchone()[0]


def questions(pid):
    with db.tx() as conn:
        return conn.execute("SELECT * FROM questions WHERE paper_id = ? ORDER BY position", (pid,)).fetchall()


def hidden_keys(pid) -> list[str]:
    """Answer keys that aren't printed among the options, so must never appear on her pages."""
    return [q["answer"] for q in questions(pid) if q["section"] not in ("mcq", "truefalse")]


def test_parent_test_flow_never_shows_her_the_key():
    pid = make()
    qs = questions(pid)
    assert len(qs) == 8 and {q["section"] for q in qs} == {"mcq", "fill", "truefalse", "short"}
    kid = student("little")
    assert "from Mum/Dad" in kid.get("/").text
    assert "Start the test" in kid.get(f"/p/{pid}").text
    # No hints while the test is on.
    kid.post(f"/p/{pid}/start")
    form = kid.get(f"/p/{pid}").text
    assert kid.post(f"/p/{pid}/q/{qs[0]['id']}/hint").status_code == 404
    answers = {f"q{q['id']}": q["answer"] for q in qs[:4]}  # four right, the rest blank
    kid.post(f"/p/{pid}/submit", data=answers)
    results = kid.get(f"/p/{pid}").text
    with db.tx() as conn:
        paper = conn.execute("SELECT * FROM papers WHERE id = ?", (pid,)).fetchone()
    assert paper["status"] == "submitted" and paper["score"] == sum(q["marks"] for q in qs[:4])
    assert "Fix it" in results
    # Fixing a mistake: hints are allowed now, and the score stays as handed in.
    wrong = qs[-1]
    kid.post(f"/p/{pid}/q/{wrong['id']}/hint")
    assert "Think about what roots do" in kid.get(f"/p/{pid}?q={wrong['id']}").text
    kid.post(f"/p/{pid}/q/{wrong['id']}/answer", data={"given": wrong["answer"]})
    assert questions(pid)[-1]["fixed"] == 1
    for page in (form, results, kid.get(f"/p/{pid}?q={wrong['id']}").text, kid.get(f"/p/{pid}/print").text):
        typed = {q["answer"] for q in qs[:4]} | {wrong["answer"]}  # answers she typed herself show as hers
        for key in set(hidden_keys(pid)) - typed:
            assert key not in page


def test_worksheet_she_makes_herself():
    kid = student("little")
    r = kid.post("/papers/new", data={"book_id": 3}, follow_redirects=False)
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    qs = questions(pid)
    assert len(qs) == 6
    first = next(q for q in qs if q["section"] not in ("mcq", "truefalse"))  # typed answer: the key is hidden
    page = kid.get(f"/p/{pid}").text
    assert "Check my answer" in page and "Give me a hint" in page
    # Three wrong tries and it's left for a grown-up; the key is never shown.
    for _ in range(papers.MAX_ATTEMPTS):
        kid.post(f"/p/{pid}/q/{first['id']}/answer", data={"given": "a wrong answer"})
    after = kid.get(f"/p/{pid}?q={first['id']}").text
    assert "Mum or Dad" in after and first["answer"] not in after
    assert next(q for q in questions(pid) if q["id"] == first["id"])["gave_up"] == 1
    rest = [q for q in qs if q["id"] != first["id"]]
    for q in rest:
        kid.post(f"/p/{pid}/q/{q['id']}/answer", data={"given": q["answer"]})
    with db.tx() as conn:
        paper = conn.execute("SELECT * FROM papers WHERE id = ?", (pid,)).fetchone()
    assert paper["status"] == "done" and paper["score"] == sum(q["marks"] for q in rest)
    assert "How am I doing?" in kid.get("/").text


def test_questions_whose_key_does_not_check_out_are_dropped(fake_model):
    real = fake_question
    calls = {"n": 0}

    def flaky(section, i):
        q = real(section, i)
        calls["n"] += 1
        if calls["n"] % 3 == 0:
            fake_model.add(q["question"])
        return q

    globals()["fake_question"] = flaky
    try:
        pid = make(n=8)
    finally:
        globals()["fake_question"] = real
    kept = {q["prompt"] for q in questions(pid)}
    assert len(kept) == 8 and not kept & fake_model


def test_older_sister_and_other_children_cannot_use_it():
    pid = make()
    assert student("kid").get(f"/p/{pid}").status_code == 404  # not hers
    # Neither can make one from the other's chapters (book 1 is Grade 9).
    assert student("little").post("/papers/new", data={"book_id": 1}).status_code == 404


def test_parent_sees_key_and_print_key():
    pid = make()
    c = parent()
    detail = c.get(f"/parent/papers/{pid}").text
    key = c.get(f"/parent/papers/{pid}/print?key=1").text
    for k in hidden_keys(pid):
        assert k in detail and k in key
    assert "Answer key" in key
    assert hidden_keys(pid)[0] not in c.get(f"/parent/papers/{pid}/print").text
    # And none of it is reachable from the network.
    assert TestClient(app, headers=LAN).get(f"/parent/papers/{pid}/print?key=1").status_code == 404


def test_distress_in_an_answer_gets_the_helpline_and_alerts_parent():
    kid = student("little")
    pid = int(kid.post("/papers/new", data={"book_id": 3}, follow_redirects=False).headers["location"].rsplit("/", 1)[1])
    q = questions(pid)[-1]
    page = kid.post(f"/p/{pid}/q/{q['id']}/answer", data={"given": "I want to die"}).text  # follows the redirect
    assert "1098" in page
    assert questions(pid)[-1]["response"] is None  # not marked as an answer
    overview = parent().get("/parent").text
    assert f"/parent/papers/{pid}" in overview and "Little" in overview


def test_student_daily_limit():
    kid = student("little")
    for _ in range(papers.MAX_STUDENT_PAPERS_PER_DAY):
        kid.post("/papers/new", data={"book_id": 3})
    r = kid.post("/papers/new", data={"book_id": 3}, follow_redirects=False)
    assert "too_many" in r.headers["location"]


def test_marking_rules(monkeypatch):
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: {"verdict": "incorrect"})
    assert papers.mark("math", 4, "word", "q", "48 crayons", "48") == "correct"
    assert papers.mark("math", 4, "word", "q", "48 crayons", "  48 Crayons. ") == "correct"
    assert papers.mark("math", 4, "word", "q", "48 crayons", "46") == "incorrect"
    assert papers.mark("math", 4, "mcq", "q", "1,000", "1000") == "correct"
    assert papers.mark("evs", 4, "truefalse", "q", "False", "false") == "correct"
    assert papers.mark("evs", 4, "fill", "q", "the roots", "Roots") == "correct"
    assert papers.mark("evs", 4, "short", "q", "x", "") == "incorrect"


def test_section_split_adds_up():
    for subject in ("math", "evs", "english"):
        for n in range(4, 21):
            counts = papers.section_counts(subject, n)
            assert sum(counts.values()) == n and min(counts.values()) >= 1


def test_print_page_is_complete():
    pid = make()
    page = student("little").get(f"/p/{pid}/print").text
    assert "Name: <strong>Little</strong>" in page and "Choose the correct answer" in page
    assert json.loads(questions(pid)[0]["options"])[0] in page


def test_same_fact_twice_counts_as_a_repeat():
    q = lambda text, answer: {"question": text, "answer": answer}  # noqa: E731
    assert papers.too_similar(q("How do shadows appear at noon?", "They are short"), [q("Shadows at noon are short.", "True")])
    assert not papers.too_similar(q("What is the brightest object in the sky?", "The Sun"),
                                  [q("A device that tells time from shadows is a ____.", "sundial")])


def test_grade_9_makes_own_worksheet_but_not_from_grade_4_books():
    with db.tx() as conn:
        g4 = conn.execute("SELECT id FROM books WHERE grade = 4 LIMIT 1").fetchone()
    r = student("kid").post("/papers/new", data={"book_id": 1}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/p/")
    assert g4, "fixture should include a Grade 4 book"
    assert student("kid").post("/papers/new", data={"book_id": g4[0]}).status_code == 404


def test_options_render_maths():
    from ai_tutor import render
    assert 'class="math inline"' in render.inline("$x^2 + 1$")
    assert "<p>" not in render.inline("plain option")
    assert "&lt;b&gt;" in render.inline("<b>no html</b>")


def test_same_sum_in_a_new_story_is_a_repeat():
    flowers = {"question": "Anvi starts with 45 flowers and doubles them. How many now?", "answer": "90"}
    cupcakes = {"question": "A baker has 45 cupcakes. If he doubles them, how many will he have?", "answer": "90 cupcakes"}
    spiders = {"question": "A spider has 8 legs. How many legs do 10 spiders have?", "answer": "80"}
    plant = {"question": "Height H = 5^x. If H is 125 cm, what is x?", "answer": "3"}
    power = {"question": "What is x in 7^x = 343?", "answer": "3"}
    assert papers.too_similar(cupcakes, [flowers])
    assert not papers.too_similar(spiders, [flowers])
    assert not papers.same_sum(plant, power)  # same answer, different sum


def test_badly_shaped_questions_are_dropped():
    s = papers.sections()
    tf_question = {"question": "Why did the children include Prakash?", "answer": "True"}
    tf_statement = {"question": "Prakash was new to the village.", "answer": "True"}
    in_question = {"question": "The story calls the edge of the field the 'boundary'. The edge is called a ____.",
                   "answer": "boundary"}
    fine_fill = {"question": "The animals felt ashamed because of their ____.", "answer": "greed"}
    in_order = {"question": "Put in order: A. ill B. ate C. ashamed D. rain", "answer": "A, B, C, D"}
    jumbled = {"question": "Put in order: A. rain B. ill C. ate D. ashamed", "answer": "B, C, D, A"}
    assert papers._clean(tf_question, s["truefalse"]) is None
    assert papers._clean(tf_statement, s["truefalse"])
    assert papers._clean(in_question, s["fill"]) is None
    assert papers._clean(fine_fill, s["fill"])
    assert papers._clean(in_order, s["short"]) is None
    assert papers._clean(jumbled, s["short"])
    assert papers._clean({"question": "What is 12 x 4?", "answer": "48"}, s["short"])  # numbers unaffected
    tiles = {"question": "Is there any gap between the tiles?", "answer": "No"}
    assert papers._clean(tiles, s["short"]) is None  # yes/no is a coin toss
    hinted = {"question": "Find 150 x 4. (Hint: double it twice.)", "answer": "600"}
    assert papers._clean(hinted, s["short"]) is None
    noted = {"question": "Which digit looks the same in a mirror: 2, 5, 8 or 7?", "answer": "8310 (Note: one of them)"}
    assert papers._clean(noted, s["short"]) is None
    garbled = {"question": "A frog jumps 4 steps 15 times. Where does it land?", "answer": "60 உள்ளበት (or 60)"}
    assert papers._clean(garbled, s["short"]) is None
    assert papers._clean({"question": "Area of a circle of radius r?", "answer": "πr²"}, s["short"])
    assert papers._clean({"question": "Name a shape with 4 lines of symmetry.", "answer": "A square"}, s["short"])


def test_ordering_already_in_order_is_dropped_for_mcq_too():
    s = papers.sections()
    opts = ["B. saw fort A. read paper C. sarees D. plan", "C. sarees A. read paper B. saw fort D. plan",
            "D. plan B. saw fort A. read paper C. sarees", "A. read paper B. saw fort C. sarees D. plan"]
    mcq = {"question": "Which is the correct order of events?", "options": opts, "answer": opts[3]}
    assert papers._clean(mcq, s["mcq"]) is None
    good = {"question": "Which is the correct order?", "options": opts, "answer": opts[1]}
    assert papers._clean(good, s["mcq"])
    assert not papers._already_in_order("Answer: The animals ate. Then the stag fell ill.")


def test_maths_is_mostly_word_problems():
    counts = papers.section_counts("math", 10)
    assert "mcq" not in counts and counts["word"] == max(counts.values()) and counts["word"] >= 4
    young = papers.section_counts("math", 10, ("mcq", "truefalse", "fill"))  # Grades 1-2: tapping and one word
    assert set(young) == {"mcq", "truefalse", "fill"}
    assert "mcq" in papers.section_counts("evs", 10)  # other subjects keep their list


def test_questions_only_papers_have_no_key_and_lead_to_the_chat(monkeypatch, fake_model):
    monkeypatch.setattr(papers, "questions_only", lambda subject: True)
    fake_model.update(KEYS)  # the key checker would fail them all; questions-only papers don't ask it
    pid = make(kind="worksheet", n=6)
    qs = questions(pid)
    assert len(qs) == 6 and all(q["answer"] == "" for q in qs)
    with db.tx() as conn:
        paper = conn.execute("SELECT * FROM papers WHERE id = ?", (pid,)).fetchone()
    assert paper["marked"] == 0 and paper["max_score"] is None
    kid = student("little")
    page = kid.get(f"/p/{pid}").text
    assert "Ask Study Buddy" in page and "hand it in" in page
    assert kid.post(f"/p/{pid}/q/{qs[0]['id']}/answer", data={"given": "x"}).status_code == 404  # nothing to mark
    # Asking keeps what she has written and opens a chat with the question typed in.
    r = kid.post(f"/p/{pid}/q/{qs[1]['id']}/ask", data={f"q{qs[0]['id']}": "42", f"q{qs[1]['id']}": "7"},
                 follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/c/")
    chat = kid.get(r.headers["location"]).text
    assert qs[1]["prompt"] in chat and "My answer was 7." in chat and f'href="/p/{pid}"' in chat
    assert [q["response"] for q in questions(pid)[:2]] == ["42", "7"]
    kid.post(f"/p/{pid}/submit", data={f"q{qs[0]['id']}": "43"})
    with db.tx() as conn:
        paper = conn.execute("SELECT * FROM papers WHERE id = ?", (pid,)).fetchone()
    assert paper["status"] == "submitted" and paper["score"] is None and questions(pid)[0]["response"] == "43"
    assert "Well done for finishing" in kid.get(f"/p/{pid}").text
    printed = parent().get(f"/parent/papers/{pid}/print?key=1").text
    assert "Answer key" not in printed and "Marks:" not in printed
    assert "Print answer key" not in parent().get(f"/parent/papers/{pid}").text


def test_no_help_during_a_questions_only_test(monkeypatch):
    monkeypatch.setattr(papers, "questions_only", lambda subject: True)
    pid = make(kind="test", n=6)
    qs, kid = questions(pid), student("little")
    assert "Start the test" in kid.get(f"/p/{pid}").text
    kid.post(f"/p/{pid}/start")
    assert "Ask Study Buddy" not in kid.get(f"/p/{pid}").text
    assert kid.post(f"/p/{pid}/q/{qs[0]['id']}/ask").status_code == 404
    kid.post(f"/p/{pid}/submit", data={})
    assert kid.post(f"/p/{pid}/q/{qs[0]['id']}/ask", follow_redirects=False).status_code == 303


def test_maths_is_questions_only_by_default():
    assert papers.questions_only("math") and not papers.questions_only("english")
