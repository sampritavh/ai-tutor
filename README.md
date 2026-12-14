# Study Buddy

A local AI tutor for CBSE students (currently Grade 9 and Grade 4), each with her own grade, books, study hours and tone. It runs entirely on this Mac (Ollama), teaches from
her own NCERT and CBSE Advanced Level textbooks, and is built to guide rather than hand out answers.

- **Teaching**: concepts are explained directly; exercise problems get up to three (two for Grade 4 and below) graduated
  hints, then a worked "twin" problem, and her answers are checked against a solution the tutor
  works out privately. After three wrong guesses it stops saying right/wrong.
- **Guardrails**: Llama Guard 3 (8B) on every message in and out, an intent classifier for off-topic, age-inappropriate and
  manipulation attempts, an answer-leak check on every reply, and distress handling that alerts
  the parent.
- **Parent dashboard** (this Mac only): full transcripts, flags, usage, study hours, current
  chapter, library approval.

See [docs/SETUP.md](docs/SETUP.md) to install, and run the checks with:

```bash
uv run pytest
```

```bash
uv run python evals/redteam.py
```
