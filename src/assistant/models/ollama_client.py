"""Minimal stdlib-only Ollama loopback client."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CLIENT_ERRORS = (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError)


@dataclass
class OllamaResult:
    """Result returned by OllamaClient.chat() and OllamaClient.chat_stream()."""

    ok: bool
    content: str = ""
    error: str | None = None
    model: str = ""


def _extract_content(data: Any) -> str:
    if not isinstance(data, dict):
        raise ValueError("Invalid Ollama response payload: expected object.")
    message = data.get("message", {})
    if not isinstance(message, dict):
        raise ValueError("Invalid Ollama response payload: bad message field.")
    content = message.get("content", "")
    if not isinstance(content, str):
        raise ValueError("Invalid Ollama response payload: bad content field.")
    return content


class OllamaClient:
    """Local-only client targeting a loopback Ollama HTTP endpoint."""

    def __init__(
        self,
        endpoint: str = "http://127.0.0.1:11434",
        model: str = "qwen3.5:4b",
        num_ctx: int = 4096,
        num_predict: int = 512,
        timeout_s: int = 120,
        temperature: float | None = None,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.num_predict = num_predict
        self.timeout_s = timeout_s
        self.temperature = temperature

    def _is_loopback(self) -> bool:
        parsed = urlparse(self.endpoint)
        host = (parsed.hostname or "").lower()
        return parsed.scheme in {"http", "https"} and host in _LOOPBACK_HOSTS

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        model: str,
        *,
        stream: bool,
        think: bool,
        response_format: dict[str, Any] | str | None = None,
        temperature: float | None = None,
        num_predict: int | None = None,
        repeat_penalty: float | None = None,
    ) -> dict[str, Any]:
        max_toks = int(num_predict) if num_predict is not None else (1024 if think else min(self.num_predict, 512))
        if temperature is not None:
            temp = float(temperature)
        else:
            temp = 0.6 if think else (0.35 if self.temperature is None else self.temperature)
        opts: dict[str, Any] = {"num_ctx": self.num_ctx, "num_predict": max_toks, "temperature": temp}
        if repeat_penalty is not None and float(repeat_penalty) > 0:
            opts["repeat_penalty"] = float(repeat_penalty)
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream,
            "think": bool(think),
            "options": opts,
        }
        if response_format is not None:
            payload["format"] = response_format
        return payload

    def _build_request(self, payload: dict[str, Any]) -> Request:
        body = json.dumps(payload).encode("utf-8")
        return Request(
            f"{self.endpoint}/api/chat",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

    def _should_retry_think(self, exc: HTTPError, payload: dict[str, Any]) -> bool:
        if exc.code != 400 or "think" not in payload:
            return False
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except OSError:
            pass
        return "think" in err_body.lower()

    def _post_chat(self, payload: dict[str, Any], timeout_s: float | None = None) -> str:
        t = self.timeout_s if timeout_s is None else float(timeout_s)
        with urlopen(self._build_request(payload), timeout=t) as resp:
            return _extract_content(json.loads(resp.read().decode("utf-8")))

    def _stream_chat(
        self,
        payload: dict[str, Any],
        on_token: Callable[[str], None] | None,
        on_thinking: Callable[[], None] | None = None,
    ) -> str:
        chunks: list[str] = []
        notified_think = False
        with urlopen(self._build_request(payload), timeout=self.timeout_s) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8").strip()
                if not line:
                    continue
                chunk = json.loads(line)
                msg = chunk.get("message") if isinstance(chunk, dict) else None
                if (
                    on_thinking is not None
                    and not notified_think
                    and not chunks
                    and isinstance(msg, dict)
                    and msg.get("thinking")
                ):
                    notified_think = True
                    on_thinking()
                token = _extract_content(chunk)
                if token:
                    chunks.append(token)
                    if on_token is not None:
                        on_token(token)
                if chunk.get("done"):
                    break
        return "".join(chunks)

    def _execute(
        self, payload: dict[str, Any], model: str, call: Callable[[dict[str, Any]], str]
    ) -> OllamaResult:
        if not self._is_loopback():
            return OllamaResult(
                ok=False, error="Only loopback Ollama endpoints are allowed.", model=model
            )
        try:
            try:
                content = call(payload)
            except HTTPError as exc:
                if not self._should_retry_think(exc, payload):
                    raise
                retry = {k: v for k, v in payload.items() if k != "think"}
                content = call(retry)
            return OllamaResult(ok=True, content=content, model=model)
        except _CLIENT_ERRORS as exc:
            return OllamaResult(ok=False, error=f"Ollama offline or error: {exc}", model=model)

    def chat(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        think: bool = False,
        format: dict[str, Any] | str | None = None,
        response_format: dict[str, Any] | str | None = None,
        temperature: float | None = None,
        num_predict: int | None = None,
        timeout_s: float | None = None,
    ) -> OllamaResult:
        """Send a non-streaming chat request to the local Ollama endpoint."""
        m = model or self.model
        fmt = format if format is not None else response_format
        payload = self._build_payload(
            messages, m, stream=False, think=think,
            response_format=fmt, temperature=temperature, num_predict=num_predict,
        )
        return self._execute(payload, m, lambda p: self._post_chat(p, timeout_s=timeout_s))

    def chat_stream(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        think: bool = False,
        on_token: Callable[[str], None] | None = None,
        on_thinking: Callable[[], None] | None = None,
        format: dict[str, Any] | str | None = None,
        response_format: dict[str, Any] | str | None = None,
        repeat_penalty: float | None = None,
    ) -> OllamaResult:
        """Stream NDJSON chat tokens from the local Ollama endpoint."""
        m = model or self.model
        fmt = format if format is not None else response_format
        payload = self._build_payload(
            messages, m, stream=True, think=think, response_format=fmt, repeat_penalty=repeat_penalty
        )
        return self._execute(
            payload, m, lambda p: self._stream_chat(p, on_token, on_thinking)
        )
