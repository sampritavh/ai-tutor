"""How the tutor adapts to each child's grade: subjects, tone, hint ladder, helpline wording."""

from dataclasses import dataclass

SUBJECT_NAMES = {
    "math": "Mathematics",
    "science": "Science",
    "evs": "EVS (Environmental Studies)",
    "english": "English",
}

_TEEN_HELPLINE = (
    "I'm really glad you told me. What you're feeling matters, and you don't have to deal with it alone.\n\n"
    "Please talk to someone you trust right now — your mum or dad, another family member, or a teacher. "
    "If you ever feel like you might hurt yourself, you can call **Tele-MANAS on 14416** "
    "(free, 24×7, in many Indian languages), or **112** in an emergency.\n\n"
    "I've let your parent know you might need a bit of support. We can get back to studying whenever you're ready — "
    "there's no rush."
)

_CHILD_HELPLINE = (
    "Thank you for telling me. That sounds really hard, and it's not your fault.\n\n"
    "Please go and tell your mum or dad, or another grown-up you trust, **right now**. "
    "If you ever feel unsafe, you or a grown-up can call **Childline on 1098** (free, any time) "
    "or **112** in an emergency.\n\n"
    "I've let your parent know too. We can do some learning again later, whenever you feel ready. 💛"
)


@dataclass(frozen=True)
class Profile:
    grade: int
    age: int
    subjects: tuple[str, ...]
    max_hints: int  # hints before a worked twin problem
    max_words: int
    style: str
    helpline: str

    @property
    def young(self) -> bool:
        return self.grade <= 5

    def subject_list(self) -> str:
        names = [SUBJECT_NAMES[s].split(" (")[0] for s in self.subjects]
        return ", ".join(names[:-1]) + " or " + names[-1] if len(names) > 1 else names[0]


def for_grade(grade: int) -> Profile:
    if grade <= 5:
        return Profile(
            grade=grade,
            age=grade + 5,
            subjects=("math", "evs", "english"),
            max_hints=2,
            max_words=80,
            style=(
                f"She is about {grade + 5} years old. Use short sentences and everyday words she already knows. "
                "Use examples from daily life: food, games, family, animals, shopping. Be cheerful and praise her effort "
                "and thinking, not just right answers. At most one emoji per reply. Write maths with simple symbols."
            ),
            helpline=_CHILD_HELPLINE,
        )
    return Profile(
        grade=grade,
        age=grade + 5,
        subjects=("math", "science"),
        max_hints=3,
        max_words=150,
        style="Write in simple English. Use LaTeX in $...$ for maths.",
        helpline=_TEEN_HELPLINE,
    )


HINT_LADDER = {
    3: [
        "a gentle nudge: point to the relevant idea or formula",
        "a clearer hint: name the method and the first step",
        "a strong hint: walk her up to the step she's stuck on, but stop before the result",
    ],
    2: [
        "a gentle nudge: remind her of the idea, with a tiny everyday example",
        "a strong hint: walk her up to the step she's stuck on, but stop before the result",
    ],
}


def track_name(grade: int, track: str) -> str:
    return f"CBSE Advanced Level, Grade {grade}" if track == "advanced" else f"NCERT Grade {grade}"
