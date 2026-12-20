# Study Buddy content

Everything Study Buddy says, and everything it asks the AI model to do, lives in this folder. The code under
`src/` only decides *when* each piece is used. Safety checks (Llama Guard, the answer-leak check, distress alerts,
parent-only pages) are in the code and run whatever these files say.

| File | What it holds |
|---|---|
| `grades.yaml` | Grade bands: tone, number of hints, reply length, subjects, which helpline, whether worksheets are offered |
| `curriculum.yaml` | Subject names, textbook series, worksheet question types and their marks |
| `messages.yaml` | Fixed messages the child sees: helplines, worksheet feedback, the reply to rule-bending |
| `prompts/tutor/` | Instructions to the model for a tutoring chat; `steps/` has one file per situation (a hint, a wrong answer, …) |
| `prompts/papers/` | Instructions for writing, checking and marking worksheet questions, and for worksheet hints. `write_questions.j2` has the rules every subject shares; `subjects/<subject>.j2` adds each subject's own (`default.j2` for the rest) |

## Changing something for your family

Don't edit these files in place (an update would overwrite your change). Copy the file you want to change to the
same path under `~/.ai-tutor/content/` and edit the copy:

```bash
mkdir -p ~/.ai-tutor/content
cp content/messages.yaml ~/.ai-tutor/content/
```

- A **template** (`.j2`) in your folder replaces the shipped one.
- A **YAML file** in your folder is merged key by key over the shipped one, so it only needs the keys you change.
  A list (like `bands` or `praise`) replaces the whole list.

Then check your edit and restart Study Buddy:

```bash
uv run ai-tutor check-content
```

```bash
launchctl kickstart -k gui/$(id -u)/com.studybuddy.app
```

## Writing templates

Templates use [Jinja](https://jinja.palletsprojects.com/templates/): `{{ name }}` is filled in, and
`{% if … %}…{% endif %}` includes text only sometimes. Each template can only use the values the code passes to it;
the shipped file shows which ones. A misspelt name stops with an error instead of leaving a blank.

## After changing wording

The AI's behaviour depends on this wording. After a change, re-run the safety and worksheet checks:

```bash
uv run python evals/redteam.py
```

```bash
uv run python evals/papers_eval.py
```

If you change a shipped file in this folder (rather than an override), the recorded prompts in `tests/golden/`
will differ. Check the difference is what you meant, then refresh them:

```bash
UPDATE_GOLDEN=1 uv run pytest tests/test_prompt_golden.py
```
