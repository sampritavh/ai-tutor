"""Runtime configuration. Everything can be overridden with TUTOR_* environment variables."""

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(f"TUTOR_{name}", default)


@dataclass(frozen=True)
class Config:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(Path.home() / ".ai-tutor"))))
    # Shipped wording and teaching data (prompts, grades, curriculum, messages). Overrides go in data_dir/content.
    content_dir: Path = field(default_factory=lambda: Path(_env("CONTENT_DIR", str(Path(__file__).resolve().parents[2] / "content"))))
    library_dir: Path = field(default_factory=lambda: Path(_env("LIBRARY_DIR", str(Path.home() / "TutorLibrary"))))
    ollama_url: str = field(default_factory=lambda: _env("OLLAMA_URL", "http://127.0.0.1:11434"))
    tutor_model: str = field(default_factory=lambda: _env("MODEL", "gemma4:12b-it-qat"))
    guard_model: str = field(default_factory=lambda: _env("GUARD_MODEL", "llama-guard3:8b"))
    embed_model: str = field(default_factory=lambda: _env("EMBED_MODEL", "qwen3-embedding:0.6b"))
    keep_alive: str = field(default_factory=lambda: _env("KEEP_ALIVE", "10m"))
    host: str = field(default_factory=lambda: _env("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(_env("PORT", "8765")))

    # Teaching rules agreed with the parent.
    max_answer_checks: int = 3  # wrong attempts before right/wrong feedback stops
    log_retention_days: int = 90
    max_message_chars: int = 2000
    max_messages_per_minute: int = 12
    jailbreak_alert_threshold: int = 3  # attempts in 24h that trigger a phone alert

    @property
    def db_path(self) -> Path:
        return self.data_dir / "tutor.db"

    @property
    def secret_path(self) -> Path:
        return self.data_dir / "session.key"


config = Config()
