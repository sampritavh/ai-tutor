"""How the tutor adapts to each child's grade. The values live in content/grades.yaml and curriculum.yaml."""

from dataclasses import dataclass

from . import content


def subject_names() -> dict[str, str]:
    return content.data("curriculum")["subjects"]


def short_subject(subject: str) -> str:
    """'EVS (Environmental Studies)' -> 'EVS'."""
    return subject_names()[subject].split(" (")[0]


@dataclass(frozen=True)
class Profile:
    grade: int
    age: int
    young: bool  # cheerful, simpler wording on her pages
    worksheets: bool  # worksheets and tests are offered
    subjects: tuple[str, ...]
    max_hints: int  # hints before a worked twin problem
    max_words: int
    style: str
    helpline: str
    hint_ladder: tuple[str, ...]

    def subject_list(self) -> str:
        names = [short_subject(s) for s in self.subjects]
        return ", ".join(names[:-1]) + " or " + names[-1] if len(names) > 1 else names[0]


def for_grade(grade: int) -> Profile:
    bands = content.data("grades")["bands"]
    band = next((b for b in bands if grade <= b["up_to_grade"]), bands[-1])
    age = grade + 5
    return Profile(
        grade=grade,
        age=age,
        young=bool(band.get("young", False)),
        worksheets=bool(band.get("worksheets", False)),
        subjects=tuple(band["subjects"]),
        max_hints=band["max_hints"],
        max_words=band["max_words"],
        style=content.render(band["style"], age=age, grade=grade),
        helpline=content.text(f"helplines.{band['helpline']}"),
        hint_ladder=tuple(band["hint_ladder"]),
    )


def track_name(grade: int, track: str) -> str:
    tracks = content.data("curriculum")["tracks"]
    return content.render(tracks.get(track, tracks["standard"]), grade=grade)
