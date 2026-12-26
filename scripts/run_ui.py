"""Launch the Personal AI Companion local 3D robot desktop UI."""

from __future__ import annotations

import argparse, shutil, subprocess, sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.ui.server import create_server  # noqa: E402


def _open_window(url: str) -> None:
    if shutil.which("brave-browser"):
        subprocess.Popen(["brave-browser", f"--app={url}"], shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", url], shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run local 3D robot dashboard.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser window.")
    parser.add_argument("--port", type=int, default=None, help="Override loopback port (default: 8765 or COMPANION_UI_PORT).")
    args = parser.parse_args()
    server = create_server(port=args.port)
    if server.bridge.thinking_fillers:
        server.bridge.warm_fillers()
    host, port = server.server_address[:2]
    url = f"http://{host}:{port}"
    print(f"Personal AI Companion UI running at {url} (Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        _open_window(url)
    try: server.serve_forever()
    except KeyboardInterrupt: print("\nStopped.")
    finally: server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
