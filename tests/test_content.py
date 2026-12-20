"""A family's own copy of a content file wins over the shipped one; broken edits are caught at start-up."""

import pytest

from ai_tutor import content, profiles
from ai_tutor.config import config


@pytest.fixture
def overrides():
    folder = config.data_dir / "content"
    (folder / "prompts" / "tutor").mkdir(parents=True, exist_ok=True)
    content.reload()
    yield folder
    for f in sorted(folder.rglob("*"), reverse=True):
        f.unlink() if f.is_file() else f.rmdir()
    folder.rmdir()
    content.reload()


def test_shipped_content_is_valid():
    content.check()


def test_override_template_replaces_the_shipped_one(overrides):
    (overrides / "prompts" / "tutor" / "off_topic.j2").write_text("Be brief about {{ subject }}.\n")
    content.reload()
    assert content.prompt("tutor/off_topic", subject="Maths") == "Be brief about Maths."
    assert "Tutor instructions" in content.prompt("tutor/reply_instructions", instruction="x")  # others unchanged


def test_override_yaml_is_merged_key_by_key(overrides):
    (overrides / "messages.yaml").write_text("helplines:\n  child: Call Kids Helpline on 1800 55 1800.\n")
    content.reload()
    assert profiles.for_grade(4).helpline == "Call Kids Helpline on 1800 55 1800."
    assert "Tele-MANAS" in profiles.for_grade(9).helpline  # the other helpline is kept
    assert "Nice try" in content.text("tutor.manipulation_reply")


def test_misspelt_variable_is_an_error_not_a_blank(overrides):
    (overrides / "prompts" / "tutor" / "off_topic.j2").write_text("About {{ subjct }}.\n")
    content.reload()
    with pytest.raises(Exception, match="subjct"):
        content.prompt("tutor/off_topic", subject="Maths")


def test_broken_template_stops_start_up(overrides):
    (overrides / "prompts" / "tutor" / "off_topic.j2").write_text("About {{ subject }.\n")
    content.reload()
    with pytest.raises(ValueError, match="off_topic"):
        content.check()


def test_hint_ladder_must_match_max_hints(overrides):
    (overrides / "grades.yaml").write_text("bands:\n  - {name: only, up_to_grade: 12, subjects: [math], max_hints: 3,"
                                           " max_words: 80, helpline: child, style: x, hint_ladder: [a, b]}\n")
    content.reload()
    with pytest.raises(ValueError, match="hint_ladder"):
        content.check()


def test_english_worksheets_ask_about_the_story():
    from ai_tutor import content, profiles

    kid = profiles.pronoun_forms("she")
    common = dict(kind="worksheet", grade=4, age=9, chapters="Ch 8 The Lagori Champions", count=3,
                  how="a question", avoid=[], source="pages", kid=kid)
    english = content.prompt("papers/write_questions", subject="English", subject_key="english", **common)
    maths = content.prompt("papers/write_questions", subject="Mathematics", subject_key="math", **common)
    assert "About half the questions are about the story" in english and "not details of the book's stories" not in english
    assert "About half the questions are about the story" not in maths and "not details of the book's stories" in maths


def test_maths_worksheets_stretch_the_child():
    from ai_tutor import content, profiles

    common = dict(kind="test", grade=4, age=9, chapters="Ch 9 Equal Groups", count=3, how="a question",
                  avoid=[], source="pages", kid=profiles.pronoun_forms("she"))
    maths = content.prompt("papers/write_questions", subject="Mathematics", subject_key="math", **common)
    evs = content.prompt("papers/write_questions", subject="EVS", subject_key="evs", **common)
    assert "should still have to think" in maths and "at least two steps" in maths
    assert "should still have to think" not in evs and "understand, explain or apply" in evs
