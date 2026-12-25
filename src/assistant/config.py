"""Runtime configuration for Personal AI Companion."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HINGLISH_PROMPT = (
    "Casual Hinglish conversation mixing English and Hindi words like "
    "kya, hai, bhai, yaar, samajh, padhai, kar raha hu."
)


@dataclass(frozen=True)
class Config:
    """Immutable local-first assistant configuration."""

    workspace_root: Path = field(
        default_factory=lambda: Path(__file__).resolve().parents[2]
    )
    model: str = "qwen3.5:4b"
    endpoint: str = "http://127.0.0.1:11434"
    num_ctx: int = 4096
    num_predict: int = 512
    timeout_s: int = 120
    whisper_model: str = ""
    whisper_beam_size: int = 1
    whisper_initial_prompt: str = DEFAULT_HINGLISH_PROMPT
    en_voice_model: str = "en_US-lessac-medium.onnx"
    hi_voice_model: str = "hi_IN-priyamvada-medium.onnx"
    knowledge_roots: tuple[Path, ...] = ()
    cloud_url: str = ""
    cloud_api_key: str = ""
    cloud_model: str = ""

    def __post_init__(self) -> None:
        if not self.whisper_model:
            env_model = os.environ.get("COMPANION_WHISPER_MODEL", "").strip()
            local_turbo = self.workspace_root / "models" / "whisper" / "large-v3-turbo"
            if env_model:
                resolved = env_model
            elif (local_turbo / "model.bin").is_file():
                resolved = str(local_turbo)
            else:
                resolved = "small"
            object.__setattr__(self, "whisper_model", resolved)
        if not self.knowledge_roots:
            raw_roots = os.environ.get("COMPANION_KNOWLEDGE_ROOTS", "").strip()
            if raw_roots:
                roots = tuple(
                    dict.fromkeys(
                        Path(p.strip()).expanduser().resolve(strict=False)
                        for p in raw_roots.split(",")
                        if p.strip()
                    )
                )
            else:
                roots = (self.workspace_root.resolve(strict=False),)
            object.__setattr__(self, "knowledge_roots", roots)
        for attr, env_name in (
            ("cloud_url", "COMPANION_CLOUD_URL"),
            ("cloud_api_key", "COMPANION_CLOUD_API_KEY"),
            ("cloud_model", "COMPANION_CLOUD_MODEL"),
        ):
            if not getattr(self, attr):
                object.__setattr__(self, attr, os.environ.get(env_name, "").strip())

    @property
    def allowed_root(self) -> Path:
        return self.workspace_root

    @property
    def data_dir(self) -> Path:
        return self.workspace_root / "data"

    @property
    def audit_log(self) -> Path:
        return self.data_dir / "audit.jsonl"

    @property
    def context_pack(self) -> Path:
        return self.data_dir / "context_pack.md"

    @property
    def memory_db_path(self) -> Path:
        return self.data_dir / "memory.db"

    @property
    def knowledge_db_path(self) -> Path:
        return self.data_dir / "knowledge.db"

    @property
    def voice_models_dir(self) -> Path:
        return self.workspace_root / "models" / "voice"


def load_config(workspace_root: Path | None = None) -> Config:
    """Return a Config anchored to workspace_root (or repository root)."""
    if workspace_root is None:
        return Config()
    return Config(workspace_root=Path(workspace_root).resolve())
