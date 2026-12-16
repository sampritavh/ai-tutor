"""How the tutor adapts to each child: grade band (content/grades.yaml), subjects for the grade
(content/curriculum.yaml) and the pronoun the parent picked (content/pronouns.yaml)."""

from dataclasses import dataclass
from types import SimpleNamespace

from . import content

PRONOUNS = ("she", "he", "they")
DEFAULT_PRONOUN = "they"


def subject_names() -> dict[str, str]:
    return content.data("curriculum")["subjects"]


def short_subject(subject: str) -> str:
    """'EVS (Environmental Studies)' -> 'EVS'."""
    return subject_names()[subject].split(" (")[0]


def _in_range(grade: int, spec) -> bool:
    """A grade spec is a number (4) or a range ("3-5")."""
    lo, _, hi = str(spec).partition("-")
    return int(lo) <= grade <= int(hi or lo)


def subjects_for(grade: int) -> tuple[str, ...]:
    for row in content.data("curriculum")["grade_subjects"]:
        if _in_range(grade, row["grades"]):
            return tuple(row["subjects"])
    return ()


def pronoun_forms(pronoun: str) -> SimpleNamespace:
    """{{ kid.they }}, {{ kid.They }}, {{ kid.them }}, … for templates."""
    forms = content.data("pronouns").get(pronoun) or content.data("pronouns")[DEFAULT_PRONOUN]
    return SimpleNamespace(**forms, **{k[0].upper() + k[1:]: v[:1].upper() + v[1:] for k, v in forms.items() if v})


@dataclass(frozen=True)
class Profile:
    grade: int
    age: int
    pronoun: str
    kid: SimpleNamespace  # pronoun forms for templates
    young: bool  # cheerful, simpler wording on the child's pages
    worksheets: bool  # worksheets and tests are offered
    worksheet_sections: tuple[str, ...] | None  # limits the question types, e.g. no written answers for Grade 1
    subjects: tuple[str, ...]
    max_hints: int  # hints before a worked twin problem
    max_words: int
    style: str
    helpline: str
    hint_ladder: tuple[str, ...]

    def subject_list(self) -> str:
        names = [short_subject(s) for s in self.subjects]
        if not names:
            return "subjects"
        return ", ".join(names[:-1]) + " or " + names[-1] if len(names) > 1 else names[0]


def band(grade: int) -> dict:
    bands = content.data("grades")["bands"]
    return next((b for b in bands if grade <= b["up_to_grade"]), bands[-1])


def for_grade(grade: int, pronoun: str = DEFAULT_PRONOUN) -> Profile:
    b = band(grade)
    age = grade + 5
    kid = pronoun_forms(pronoun)
    return Profile(
        grade=grade,
        age=age,
        pronoun=pronoun if pronoun in PRONOUNS else DEFAULT_PRONOUN,
        kid=kid,
        young=bool(b.get("young", False)),
        worksheets=bool(b.get("worksheets", False)),
        worksheet_sections=tuple(b["worksheet_sections"]) if b.get("worksheet_sections") else None,
        subjects=subjects_for(grade),
        max_hints=b["max_hints"],
        max_words=b["max_words"],
        style=content.render(b["style"], age=age, grade=grade, kid=kid),
        helpline=content.text(f"helplines.{b['helpline']}"),
        hint_ladder=tuple(content.render(step, kid=kid) for step in b["hint_ladder"]),
    )


def for_user(user) -> Profile:
    """The profile for a student row from the users table."""
    return for_grade(user["grade"], user["pronoun"])


def for_user_id(user_id: int) -> Profile:
    from . import db

    with db.tx() as conn:
        return for_user(conn.execute("SELECT grade, pronoun FROM users WHERE id = ?", (user_id,)).fetchone())


def track_name(grade: int, track: str) -> str:
    tracks = content.data("curriculum")["tracks"]
    return content.render(tracks.get(track, tracks["standard"]), grade=grade)
