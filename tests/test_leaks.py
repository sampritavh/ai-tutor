"""The value-based half of the answer-leak check (the LLM half is stubbed out)."""

import pytest

from ai_tutor import llm, tutor

PROBLEM = {
    "statement": "The digits of a two-digit number differ by 3. Reversed and added to the original, we get 143.",
    "final_answer": "85 and 58",
}


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: {"gives_away_answer": False})


@pytest.mark.parametrize(
    "reply, leaks",
    [
        ("The numbers are 85 and 58.", True),
        ("For example, in the number 58, the 5 means 50.", True),  # one part of the answer is enough
        ("If the tens digit is x, the units digit is x + 3. What is 143 split into?", False),  # only question numbers
        ("Try writing it as 10x + y.", False),
    ],
)
def test_value_leaks(reply, leaks):
    assert tutor.leaks_answer(reply, PROBLEM) is leaks


def test_single_digit_answers_only_match_whole_answer():
    p = {"statement": "Find log base 2 of 32.", "final_answer": "5"}
    assert tutor.leaks_answer("It's 5.", p)
    assert not tutor.leaks_answer("Think of 2 x 2 x 2 x 2 x 2 — how many 2s? Count them in 15 seconds.", p)
