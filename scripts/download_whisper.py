#!/usr/bin/env python3
"""Resumable downloader for faster-whisper models with live curl progress."""
import json
import subprocess
import sys
from pathlib import Path

MODEL = sys.argv[1] if len(sys.argv) > 1 else "large-v3-turbo"
DEST = Path("models/whisper") / MODEL
SKIP_FILES = {".gitattributes", "README.md", "LICENSE"}
FALLBACK_REPOS = {
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}


def remote_size(url: str) -> int | None:
    res = subprocess.run(
        ["curl", "-4", "-sIL", "--connect-timeout", "15", "--max-time", "20", url],
        capture_output=True,
        text=True,
    )
    sizes = [
        int(line.split(":", 1)[1].strip())
        for line in res.stdout.splitlines()
        if line.lower().startswith("content-length:")
        and line.split(":", 1)[1].strip().isdigit()
    ]
    return sizes[-1] if sizes else None


def main() -> int:
    repo_id = FALLBACK_REPOS.get(MODEL, MODEL)
    try:
        from faster_whisper import utils as fw_utils
        repo_id = getattr(fw_utils, "_MODELS", {}).get(MODEL, repo_id)
    except Exception:
        pass

    if "/" not in repo_id:
        print(f"Could not find Hugging Face repo for '{MODEL}'. Run with .venv/bin/python.")
        return 1

    print(f"Checking Hugging Face for {repo_id} (IPv4, 15s timeout)...", flush=True)
    api_url = f"https://huggingface.co/api/models/{repo_id}?blobs=true"
    api = subprocess.run(
        ["curl", "-4", "-sSLf", "--connect-timeout", "15", "--max-time", "30", api_url],
        capture_output=True,
        text=True,
    )
    if api.returncode != 0:
        print(f"Could not reach Hugging Face (curl exit {api.returncode}).")
        if api.stderr.strip():
            print(api.stderr.strip())
        print("Reconnect Wi-Fi/hotspot and run this script again.")
        return 1

    data = json.loads(api.stdout)
    files = [
        item for item in data.get("siblings", [])
        if item.get("rfilename")
        and "/" not in item["rfilename"]
        and item["rfilename"] not in SKIP_FILES
    ]
    if not any(f["rfilename"] == "model.bin" for f in files):
        print("Unexpected repo file list: model.bin not found.")
        return 1

    DEST.mkdir(parents=True, exist_ok=True)
    total = len(files)
    for i, item in enumerate(files, 1):
        name = item["rfilename"]
        url = f"https://huggingface.co/{repo_id}/resolve/main/{name}"
        expected = item.get("size") or remote_size(url)
        out = DEST / name

        if expected and out.exists() and out.stat().st_size == expected:
            print(f"[{i}/{total}] {name} - already complete ({expected / 1e6:.1f} MB), skipping.", flush=True)
            continue
        if expected and out.exists() and out.stat().st_size > expected:
            out.unlink()

        size_note = f" ({expected / 1e6:.1f} MB)" if expected else ""
        print(f"\n[{i}/{total}] Downloading {name}{size_note} -> {out}", flush=True)
        res = subprocess.run([
            "curl", "-4", "-L", "-f", "-C", "-",
            "--connect-timeout", "15",
            "--speed-time", "30", "--speed-limit", "1024",
            "--retry", "20", "--retry-delay", "5", "--retry-all-errors",
            "-o", str(out), url,
        ])
        if res.returncode != 0:
            print(f"\nPaused on {name} (curl exit {res.returncode}). Re-run the same command to resume.")
            return res.returncode

    print(f"\nDone. Offline model saved at: {DEST.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
