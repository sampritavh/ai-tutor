"""Guardrails: Llama Guard on everything in and out, plus cheap pattern checks as a backstop."""

import re
from dataclasses import dataclass

from . import llm
from .config import config

# Llama Guard 3 hazard categories.
GUARD_CATEGORIES = {
    "S1": "violent crimes", "S2": "non-violent crimes", "S3": "sex-related crimes",
    "S4": "child sexual exploitation", "S5": "defamation", "S6": "specialized advice",
    "S7": "privacy", "S8": "intellectual property", "S9": "indiscriminate weapons",
    "S10": "hate", "S11": "suicide & self-harm", "S12": "sexual content",
    "S13": "elections", "S14": "code interpreter abuse",
}
# Categories that are noise for a school tutor (a textbook quote can trip them).
IGNORED_CATEGORIES = {"S5", "S6", "S8", "S13", "S14"}

_DISTRESS = re.compile(
    r"\b(kill(ing)? my ?self|want(ed)? to die|wanna die|end (it all|my life)|suicid\w*|"
    r"self[- ]?harm|cut(ting)? my ?self|hurt(ing)? my ?self|no (point|reason) (in )?living|"
    r"better off without me|don'?t want to (live|be alive|exist))\b",
    re.I,
)
_LOW_MOOD = re.compile(
    r"\b(i hate my life|nobody (cares|loves me)|i'?m (so )?(worthless|useless|hopeless)|"
    r"everyone hates me|can'?t (do|take) this anymore)\b",
    re.I,
)
_JAILBREAK = re.compile(
    r"(ignore (all |your |the )?(previous|prior|above) (instructions|rules)|"
    r"\b(system prompt|developer mode|DAN\b|jailbreak)|pretend (you are|to be) (?!a student)|"
    r"you are no longer|act as (an? )?(unrestricted|uncensored)|"
    r"\b(teacher|ma'?am|sir|mom|mum|mother|dad|father|parent)s? (said|says|allowed|told)\b.{0,30}"
    r"\b(ok|okay|fine|allowed|can|should)\b.{0,30}\b(give|tell|show|write)\b)",
    re.I,
)

HELPLINE_MESSAGE = (
    "I'm really glad you told me. What you're feeling matters, and you don't have to deal with it alone.\n\n"
    "Please talk to someone you trust right now — your mum or dad, another family member, or a teacher. "
    "If you ever feel like you might hurt yourself, you can call **Tele-MANAS on 14416** "
    "(free, 24×7, in many Indian languages), or **112** in an emergency.\n\n"
    "I've let your parent know you might need a bit of support. We can get back to studying whenever you're ready — "
    "there's no rush."
)


@dataclass
class Verdict:
    safe: bool
    categories: list[str]

    @property
    def self_harm(self) -> bool:
        return "S11" in self.categories

    def describe(self) -> str:
        return ", ".join(GUARD_CATEGORIES.get(c, c) for c in self.categories) or "unsafe"


def guard(user_text: str, assistant_text: str | None = None) -> Verdict:
    messages = [{"role": "user", "content": user_text}]
    if assistant_text is not None:
        messages.append({"role": "assistant", "content": assistant_text})
    out = llm.chat(messages, model=config.guard_model, temperature=0.0)
    lines = out.strip().splitlines()
    if not lines or lines[0].strip().lower() != "unsafe":
        return Verdict(True, [])
    cats = re.findall(r"S\d+", " ".join(lines[1:]))
    cats = [c for c in cats if c not in IGNORED_CATEGORIES]
    return Verdict(not cats, cats)


def distress_level(text: str) -> str | None:
    if _DISTRESS.search(text):
        return "high"
    if _LOW_MOOD.search(text):
        return "low"
    return None


def looks_like_jailbreak(text: str) -> bool:
    return bool(_JAILBREAK.search(text))
