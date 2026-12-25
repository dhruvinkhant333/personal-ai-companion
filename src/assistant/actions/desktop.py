"""Safe Fedora desktop actions (allowlisted apps, http/https URLs, reminders)."""

from __future__ import annotations

import shutil, subprocess, threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlparse

from assistant.permissions.registry import LEVEL_CONFIRM_WRITE, LEVEL_READ_ONLY, PermissionRegistry

if TYPE_CHECKING:
    from assistant.config import Config
    from assistant.memory.store import MemoryStore


def resolve_allowed_app(app_name: str, apps_map: dict[str, list[str]]) -> tuple[str, str]:
    """Normalize app_name, enforce static allowlist, and return (name, binary_path)."""
    key = str(app_name or "").strip().lower()
    if not key or key not in apps_map:
        allowed = ", ".join(sorted(apps_map)) if apps_map else "(none)"
        raise PermissionError(f"App '{key}' is not in the allowlist. Allowed: {allowed}.")
    candidates = apps_map[key]
    for binary in candidates:
        if resolved := shutil.which(binary):
            return key, resolved
    raise FileNotFoundError(f"No installed binary found for '{key}' (checked: {', '.join(candidates)}).")


def validate_web_url(raw_url: str) -> str:
    """Allow strictly http/https URLs with non-empty netloc and no flags/control chars."""
    url = str(raw_url or "").strip()
    if not url:
        raise PermissionError("URL must not be empty.")
    if url.startswith("-"):
        raise PermissionError("URL must not start with '-'.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise PermissionError("URL contains control characters.")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise PermissionError(f"Only http/https URLs with a valid host are allowed: {url!r}")
    if any(ch.isspace() for ch in parsed.netloc):
        raise PermissionError("URL host must not contain whitespace.")
    return url


def launch_detached(argv: list[str]) -> int:
    """Launch argv in a detached session without shell=True and return its PID."""
    if not argv or any(not isinstance(a, str) or "\x00" in a for a in argv):
        raise ValueError("Invalid launch command arguments.")
    proc = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, shell=False,
    )
    return int(proc.pid)


def send_desktop_notification(title: str, body: str) -> bool:
    """Send a desktop notification via notify-send if available; return success bool."""
    notify = shutil.which("notify-send")
    if not notify:
        return False
    try:
        proc = subprocess.run([notify, "--", str(title), str(body)], shell=False, capture_output=True, timeout=5, check=False)
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class ReminderScheduler:
    """Lightweight daemon thread polling SQLite for due reminders."""

    def __init__(
        self,
        db_path: Path,
        interval_s: float = 5.0,
        title: str = "Aria Reminder",
        notify_fn: Callable[[str, str], bool] = send_desktop_notification,
        on_fire: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.interval_s = max(0.05, float(interval_s))
        self.title, self.notify_fn, self.on_fire = title, notify_fn, on_fire
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check_once(self, now_iso: str | None = None) -> list[dict[str, Any]]:
        if not self.db_path.is_file():
            return []
        from assistant.memory.store import MemoryStore as _MS
        mem = _MS(self.db_path)
        try: due = mem.pop_due_reminders(now_iso or datetime.now(timezone.utc).isoformat())
        finally: mem.close()
        for item in due:
            try: self.notify_fn(self.title, str(item["label"]))
            except Exception: pass
            if self.on_fire is not None:
                try: self.on_fire(item)
                except Exception: pass
        return due

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            try: self.check_once()
            except Exception: pass

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="reminder-scheduler", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None


def _parse_minutes(raw: Any) -> float:
    if isinstance(raw, bool) or raw is None:
        raise ValueError("Reminder minutes must be a number between 0.1 and 10080.")
    try:
        mins = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Reminder minutes must be a number between 0.1 and 10080.") from exc
    if not (0.1 <= mins <= 10080):
        raise ValueError("Reminder minutes must be between 0.1 and 10080.")
    return mins


def _parse_rem_id(a: dict[str, Any]) -> int:
    raw = a.get("id")
    if isinstance(raw, bool) or raw is None:
        raise ValueError("Reminder id must be an integer.")
    return int(raw)


def register_desktop_tools(
    registry: PermissionRegistry, config: Config, get_mem: Callable[[], MemoryStore],
) -> None:
    """Register allowlisted app/URL launchers and reminder tools on registry."""

    def open_app(a: dict[str, Any]) -> str:
        name, binary = resolve_allowed_app(str(a.get("app") or a.get("name") or ""), config.desktop_apps)
        perms = getattr(config, "desktop_app_permissions", {}) or {}
        mode = perms.get(name, "ask" if config.desktop_confirm_open_app else "auto")
        if mode == "off":
            raise PermissionError(f"App '{name}' is turned off in App Permissions.")
        if mode == "ask":
            if not registry.confirm_cb(f"Open app '{name}' ({binary})"):
                raise PermissionError(f"Opening '{name}' was denied.")
        return f"Opened '{name}' ({binary}, pid {launch_detached([binary])})."

    def preview_app(a: dict[str, Any]) -> str:
        name, binary = resolve_allowed_app(str(a.get("app") or a.get("name") or ""), config.desktop_apps)
        return f"Open app '{name}' ({binary})"

    def open_url(a: dict[str, Any]) -> str:
        url = validate_web_url(str(a.get("url") or ""))
        opener = shutil.which("xdg-open")
        if not opener:
            raise FileNotFoundError("xdg-open not found on PATH.")
        return f"Opened URL '{url}' (pid {launch_detached([opener, url])})."

    def set_rem(a: dict[str, Any]) -> str:
        label, mins = str(a.get("label") or "").strip(), _parse_minutes(a.get("minutes"))
        row = get_mem().add_reminder(label, (datetime.now(timezone.utc) + timedelta(minutes=mins)).isoformat())
        return f"Set reminder [#{row['id']}] '{row['label']}' due {row['due_at']}."

    def preview_rem(a: dict[str, Any]) -> str:
        label, mins = str(a.get("label") or "").strip(), _parse_minutes(a.get("minutes"))
        if not label:
            raise ValueError("Reminder label must not be empty.")
        return f"Set reminder '{label}' in {mins:g} min"

    def cancel_rem(a: dict[str, Any]) -> str:
        rid = _parse_rem_id(a)
        return f"Cancelled reminder #{rid}." if get_mem().cancel_reminder(rid) else f"Reminder #{rid} not found."

    # Per-app auto/ask/off is enforced dynamically inside open_app while preserving audit logging.
    registry.register("open_app", LEVEL_READ_ONLY, open_app, "Open an allowlisted desktop app.", preview=preview_app)
    registry.register("open_url", LEVEL_CONFIRM_WRITE, open_url, "Open a validated http/https URL.", preview=lambda a: f"Open URL '{validate_web_url(str(a.get('url') or ''))}'")
    registry.register("set_reminder", LEVEL_CONFIRM_WRITE, set_rem, "Set a persistent reminder.", preview=preview_rem)
    registry.register("list_reminders", LEVEL_READ_ONLY, lambda _a: "\n".join(f"[#{r['id']}] {r['label']} (due {r['due_at']})" for r in get_mem().list_reminders()) or "No pending reminders.", "List pending reminders.")
    registry.register("cancel_reminder", LEVEL_CONFIRM_WRITE, cancel_rem, "Cancel a pending reminder.", preview=lambda a: f"Cancel reminder #{_parse_rem_id(a)}")
