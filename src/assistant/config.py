"""Runtime configuration for Personal AI Companion."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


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


def load_config(workspace_root: Path | None = None) -> Config:
    """Return a Config anchored to workspace_root (or repository root)."""
    if workspace_root is None:
        return Config()
    return Config(workspace_root=Path(workspace_root).resolve())
