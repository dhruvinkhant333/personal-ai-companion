"""Secret redactor, stdlib OpenAI-compatible cloud client, and 3-slot HybridRouter."""

from __future__ import annotations

import json, re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from assistant.config import Config
from assistant.models.ollama_client import OllamaClient, OllamaResult

if TYPE_CHECKING:
    from assistant.permissions.registry import PermissionRegistry

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_CLOUD_TIMEOUT_S = 20
_PREVIEW_CHARS = 120
_SKIP_VALUES = frozenset({"", "none", "null", "true", "false"})
_SKIP_PREFIXES = ("cfg.", "self.", "config.", "os.environ", "os.getenv")

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_PREFIX_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9_-]{16,}|"
    r"nvapi-[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{20,}|"
    r"ghp_[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,})"
)
_BEARER_RE = re.compile(r"(?i)\b(Bearer)([ \t]+)([A-Za-z0-9._~+/=-]{8,})")
_KV_SECRET_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])((?:[A-Za-z0-9_]*_)?(?:api_key|secret|password|token))"
    r"([ \t]*[:=](?!=)[ \t]*)(\"[^\"\n]*\"|'[^'\n]*'|[^\s,;)\]}]+)"
)


def redact_secrets(text: str) -> tuple[str, int]:
    """Replace detected secrets with [REDACTED] and return (cleaned_text, count)."""
    if not text:
        return text, 0
    cleaned, total = _PRIVATE_KEY_RE.subn("[REDACTED]", text)
    cleaned, n = _PREFIX_KEY_RE.subn("[REDACTED]", cleaned)
    total += n
    cleaned, n = _BEARER_RE.subn(r"\1\2[REDACTED]", cleaned)
    total += n

    def _kv_repl(m: re.Match[str]) -> str:
        nonlocal total
        key, sep, raw_val = m.group(1), m.group(2), m.group(3)
        inner = raw_val.strip().strip("'\"")
        if key.lower() == "on_token" or "[REDACTED]" in raw_val or inner.lower() in _SKIP_VALUES or inner.startswith(_SKIP_PREFIXES):
            return m.group(0)
        total += 1
        return f"{key}{sep}[REDACTED]"

    return _KV_SECRET_RE.sub(_kv_repl, cleaned), total


def validate_cloud_url(url: str) -> str:
    """Enforce https:// (or loopback http:// for tests) and return hostname."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Cloud URL is not configured.")
    parsed = urlparse(raw)
    scheme, host = (parsed.scheme or "").lower(), (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Invalid cloud URL: missing hostname.")
    if scheme == "https" or (scheme == "http" and host in _LOOPBACK_HOSTS):
        return host
    raise ValueError(f"Insecure cloud URL scheme '{scheme or 'none'}' rejected; use https://.")


def _scrub(text: str, secret: str) -> str:
    return text.replace(secret, "[REDACTED]") if secret else text


def format_cloud_preview(host: str, model: str, redacted_prompt: str, redactions: int) -> str:
    """Build confirmation preview with only redacted metadata and a short excerpt."""
    chars = len(redacted_prompt)
    approx_tok = max(1, (chars + 3) // 4) if chars else 0
    flat = " ".join(redacted_prompt.split())
    excerpt = flat if len(flat) <= _PREVIEW_CHARS else flat[: _PREVIEW_CHARS - 3] + "..."
    return f"Cloud request -> host: {host} | model: {model} | size: {chars} chars (~{approx_tok} tok) | redacted: {redactions}\nPreview: {excerpt}"


@dataclass
class CloudResult:
    """Result returned by CloudClient.chat()."""
    ok: bool
    content: str = ""
    error: str | None = None
    model: str = ""
    host: str = ""


class CloudClient:
    """Stdlib urllib OpenAI-compatible chat client with strict HTTPS enforcement."""

    def __init__(self, url: str, api_key: str, model: str, timeout_s: int = _DEFAULT_CLOUD_TIMEOUT_S) -> None:
        self.url, self.api_key, self.model, self.timeout_s = (url or "").strip(), (api_key or "").strip(), (model or "").strip(), timeout_s

    @classmethod
    def from_config(cls, cfg: Config) -> CloudClient:
        return cls(cfg.cloud_url, cfg.cloud_api_key, cfg.cloud_model)

    def chat(self, messages: list[dict[str, str]], model: str | None = None) -> CloudResult:
        """Post an OpenAI-compatible JSON chat request; never leaks api_key."""
        m = (model or self.model).strip()
        try:
            host = validate_cloud_url(self.url)
        except ValueError as exc:
            return CloudResult(ok=False, error=_scrub(str(exc), self.api_key), model=m)
        if not self.api_key or not m:
            return CloudResult(ok=False, error="Cloud API key or model not configured.", model=m, host=host)
        req = Request(
            self.url, data=json.dumps({"model": m, "messages": messages}).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
        )
        try:
            with urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("non-string content")
            return CloudResult(ok=True, content=content, model=m, host=host)
        except HTTPError as exc: return CloudResult(ok=False, error=f"HTTP {exc.code}", model=m, host=host)
        except TimeoutError: return CloudResult(ok=False, error="timeout", model=m, host=host)
        except URLError as exc: return CloudResult(ok=False, error=f"URLError: {_scrub(str(exc.reason), self.api_key)}", model=m, host=host)
        except json.JSONDecodeError: return CloudResult(ok=False, error="invalid JSON response", model=m, host=host)
        except (ValueError, KeyError, IndexError, TypeError): return CloudResult(ok=False, error="bad response format", model=m, host=host)
        except OSError as exc: return CloudResult(ok=False, error=_scrub(str(exc), self.api_key), model=m, host=host)


class HybridRouter:
    """3-slot router: Slot 1 (local Ollama), Slot 2 (cloud API), Slot 3 (handoff pack)."""

    def __init__(self, cfg: Config, local_client: OllamaClient, registry: PermissionRegistry) -> None:
        self.cfg, self.local_client, self.registry = cfg, local_client, registry

    def route_status(self) -> str:
        """Return read-only status summary for all 3 routing slots."""
        if self.cfg.cloud_url and self.cfg.cloud_api_key and self.cfg.cloud_model:
            try: slot2 = f"{validate_cloud_url(self.cfg.cloud_url)} / {self.cfg.cloud_model}"
            except ValueError as exc: slot2 = f"invalid ({exc})"
        else:
            slot2 = "not configured"
        pack_state = "exists" if self.cfg.context_pack.is_file() else "ready"
        return f"Slot 1 (local):   {self.cfg.model} ({self.cfg.endpoint})\nSlot 2 (cloud):   {slot2}\nSlot 3 (handoff): data/context_pack.md ({pack_state})"

    def local(self, messages: list[dict[str, str]], think: bool = False) -> OllamaResult:
        return self.local_client.chat(messages, think=think)

    def cloud(self, prompt: str, context: str = "") -> str:
        """Slot 2: redact, confirm via PermissionRegistry, call cloud, fallback to Slot 1."""
        if not (self.cfg.cloud_url and self.cfg.cloud_api_key and self.cfg.cloud_model):
            return "Cloud slot not configured (set COMPANION_CLOUD_URL, COMPANION_CLOUD_API_KEY, COMPANION_CLOUD_MODEL)."
        try: host = validate_cloud_url(self.cfg.cloud_url)
        except ValueError as exc: return f"[denied] {exc}"
        red_prompt, n_prompt = redact_secrets(prompt)
        red_ctx, n_ctx = redact_secrets(context) if context else ("", 0)
        args: dict[str, Any] = {"host": host, "model": self.cfg.cloud_model, "prompt": red_prompt, "context": red_ctx, "redactions": n_prompt + n_ctx}
        res = self.registry.execute("cloud_chat", args)
        if res.get("ok"):
            return str(res.get("result") or "").strip()
        if res.get("status") == "denied":
            return f"[denied] {res.get('error') or 'Cloud request cancelled.'}"
        reason = _scrub(str(res.get("error") or "cloud error"), self.cfg.cloud_api_key)
        print(f"[Cloud unavailable ({reason}) — falling back to local {self.cfg.model}]", flush=True)
        msgs = ([{"role": "system", "content": red_ctx}] if red_ctx else []) + [{"role": "user", "content": red_prompt}]
        fallback = self.local(msgs, think=False)
        return fallback.content.strip() if fallback.ok else f"[offline/error] {fallback.error or 'local fallback failed'}"

    def handoff(self, task: str) -> str:
        """Slot 3: write redacted data/context_pack.md via PermissionRegistry."""
        red_task, _ = redact_secrets(task.strip())
        if not red_task:
            return "Usage: /handoff <task>"
        res = self.registry.execute("create_handoff_pack", {"task": red_task})
        return str(res.get("result") or "").strip() if res.get("ok") else f"[{res.get('status', 'error')}] {res.get('error') or 'handoff failed'}"
