# Study Buddy

> **A personal hobby project.** I built this for my own two children to use at home, under a
> parent's supervision. It is shared as-is in case the ideas are useful to someone, but it is
> not a product: there is no support, no roadmap, and no promise that it is safe or suitable
> for anyone else's children. AI tutors can be wrong, and the guardrails here can miss things.
> Textbooks are not included; you need your own copies. Issues and pull requests may go unanswered.

A local AI tutor for CBSE students, built mainly for Grades 1–7: each child has their own grade, books, study hours and tone, and parents can make worksheets and tests from any chapter on demand. It runs entirely on this Mac (Ollama), teaches from
the child's own NCERT textbooks, and is built to guide rather than hand out answers.

- **Teaching**: concepts are explained directly; exercise problems get up to three (two for Grade 5 and below) graduated
  hints, then a worked "twin" problem, and the child's answers are checked against a solution the tutor
  works out privately. After three wrong guesses it stops saying right/wrong.
- **Guardrails**: Llama Guard 3 (8B) on every message in and out, an intent classifier for off-topic, age-inappropriate and
  manipulation attempts, an answer-leak check on every reply, and distress handling that alerts
  the parent.
- **Parent dashboard** (this Mac only): full transcripts, flags, usage, study hours, current
  chapter, library approval.

## Install

You need an Apple Silicon Mac (M1 or newer) with at least 16 GB of memory (24 GB recommended), about 20 GB of free
disk space, and [Homebrew](https://brew.sh). In Terminal:

```bash
git clone https://github.com/sampritavh/ai-tutor.git ~/StudyBuddy
```

```bash
~/StudyBuddy/install.sh
```

The first run downloads about 13 GB of AI models. When it finishes, your browser opens a setup page where you create
your parent account and one account per child, then upload your children's NCERT chapter PDFs. Children then use
Study Buddy in a browser on the same Mac at http://localhost:8765. To let a child use another computer at home, see
[docs/SETUP.md](docs/SETUP.md).

To update later:

```bash
cd ~/StudyBuddy && git pull && ./install.sh
```

## Development

Run the checks with:

```bash
uv run pytest
```

```bash
uv run python evals/redteam.py
```

## License

MIT, see [LICENSE](LICENSE). Provided as-is, with no warranty.
