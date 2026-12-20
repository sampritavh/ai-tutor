"""Wording and teaching data, kept outside the code.

Everything the tutor says or asks the model lives under `content/` (prompts as Jinja templates, everything else
as YAML). A family can override any file by putting its own copy at the same path under
`~/.ai-tutor/content/`: a template replaces the default one; a YAML file is merged key by key over it.

The engine stays in charge of safety. Llama Guard, the answer-leak checks, distress alerts and parent-only pages
run whatever these files say.
"""

import json
from functools import cache
from pathlib import Path

import yaml
from jinja2 import ChoiceLoader, Environment, FileSystemLoader, StrictUndefined

from .config import config

YAML_FILES = ("grades", "curriculum", "messages", "pronouns")


def _dirs() -> list[Path]:
    """Override folder first, then the shipped defaults."""
    return [d for d in (config.data_dir / "content", config.content_dir) if d.is_dir()]


def _bullets(items) -> str:
    return "\n".join(f"- {i}" for i in items)


def _transcript(history) -> str:
    return "\n".join(f"{m['role']}: {m['content'][:400]}" for m in history)


@cache
def _env() -> Environment:
    env = Environment(
        loader=ChoiceLoader([FileSystemLoader(d / "prompts") for d in _dirs()]),
        undefined=StrictUndefined,  # a misspelt variable is an error, not a silent blank
        autoescape=False,
        keep_trailing_newline=False,
    )
    env.filters.update(json=json.dumps, bullets=_bullets, transcript=_transcript)
    return env


def prompt(name: str, **values) -> str:
    """Render prompts/<name>.j2."""
    return _env().get_template(f"{name}.j2").render(**values)


def _merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        return {k: _merge(base[k], v) if k in base else v for k, v in over.items()} | {
            k: v for k, v in base.items() if k not in over}
    return over


@cache
def data(name: str) -> dict:
    """A YAML file from content/, with the family's override merged over the default."""
    merged: dict = {}
    for d in reversed(_dirs()):
        path = d / f"{name}.yaml"
        if path.exists():
            merged = _merge(merged, yaml.safe_load(path.read_text()) or {})
    if not merged:
        raise FileNotFoundError(f"content/{name}.yaml is missing")
    return merged


def render(template: str, **values) -> str:
    """Fill in a short template string taken from one of the YAML files."""
    return _env().from_string(template).render(**values)


def text(key: str, **values):
    """A fixed message from messages.yaml by dotted key, e.g. text("tutor.unsafe_reply", subject="Maths").
    A list comes back as a list of rendered strings."""
    node = data("messages")
    for part in key.split("."):
        node = node[part]
    if isinstance(node, list):
        return [render(n, **values) for n in node]
    return render(node, **values)


def check() -> None:
    """Load every YAML file and parse every template, so a broken edit stops the app at start-up."""
    for name in YAML_FILES:
        data(name)
    env = _env()
    names = env.list_templates(extensions=["j2"])
    if not names:
        raise FileNotFoundError(f"no prompt templates found in {[str(d) for d in _dirs()]}")
    for name in names:
        try:
            env.get_template(name)
        except Exception as e:
            raise ValueError(f"content/prompts/{name}: {e}") from e
    bands = data("grades")["bands"]
    for band in bands:
        if len(band["hint_ladder"]) != band["max_hints"]:
            raise ValueError(f"grades.yaml: band {band['name']!r} needs exactly max_hints hint_ladder steps")
    subjects = set(data("curriculum")["subjects"])
    for row in data("curriculum")["grade_subjects"]:
        if unknown := set(row["subjects"]) - subjects:
            raise ValueError(f"curriculum.yaml: grades {row['grades']} use unknown subjects {sorted(unknown)}")
    known = set(data("curriculum")["sections"])
    for band in bands:
        if unknown := set(band.get("worksheet_sections") or []) - known:
            raise ValueError(f"grades.yaml: band {band['name']!r} uses unknown sections {sorted(unknown)}")
    for pronoun in ("she", "he", "they"):
        if pronoun not in data("pronouns"):
            raise ValueError(f"pronouns.yaml: missing {pronoun!r}")
    if unknown := set(data("curriculum").get("questions_only") or []) - subjects:
        raise ValueError(f"curriculum.yaml: questions_only has unknown subjects {sorted(unknown)}")
    for subject, keys in data("curriculum")["subject_sections"].items():
        if unknown := set(keys) - known:
            raise ValueError(f"curriculum.yaml: {subject} uses unknown sections {sorted(unknown)}")
        if isinstance(keys, dict) and not all(isinstance(w, int) and w > 0 for w in keys.values()):
            raise ValueError(f"curriculum.yaml: {subject}'s section weights must be whole numbers above 0")


def reload() -> None:
    """Forget cached files (after editing content while the app runs, or in tests)."""
    _env.cache_clear()
    data.cache_clear()
