#!/usr/bin/env python3
"""Minimal Ollama benchmark harness (stdlib only, Python 3.15+ compatible)."""
from __future__ import annotations

import argparse, datetime as dt, json, re, subprocess, time
import urllib.error, urllib.request
from pathlib import Path

DEFAULT_ENDPOINT = "http://127.0.0.1:11434"
DEFAULT_MODELS = ["qwen3.5:4b", "qwen2.5-coder:3b"]
DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "benchmarks" / "latest.json"
PROMPTS = [
    ("en_explain", "Explain what a CPU cache is in two concise sentences."),
    ("hi_explain", "RAM क्या करती है? केवल दो सरल हिंदी वाक्यों में समझाएँ।"),
    ("py_bug", "Explain this Python bug in 2-3 lines: `def add(x, xs=[]): xs.append(x); return xs`"),
    ("json_tool", 'Return ONLY valid JSON with no markdown: {"tool":"read_file","args":{"path":"notes.txt"}}'),
    ("greeting", "Say hello in five words or fewer."),
]


def _run_cmd(cmd: list[str], timeout: int = 10) -> str | None:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return res.stdout.strip() if res.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def probe_ollama_ps(model: str | None = None) -> tuple[str | None, str]:
    out = _run_cmd(["ollama", "ps"])
    if not out:
        return None, "n/a"
    for line in out.splitlines()[1:]:
        parts = line.split()
        if parts and (not model or parts[0] == model):
            if m := re.search(r"\d+%(?:/\d+%)?\s+(?:CPU/GPU|GPU|CPU)", line):
                return out, m.group(0)
    return out, "n/a"


def probe_gpu() -> dict[str, str | None]:
    out = _run_cmd(["nvidia-smi", "--query-gpu=pstate,clocks.mem,memory.used", "--format=csv,noheader"])
    if not out:
        return {"raw": None, "pstate": "n/a", "mem_mhz": "n/a", "vram": "n/a"}
    line = out.splitlines()[0]
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 3:
        return {"raw": line, "pstate": "n/a", "mem_mhz": "n/a", "vram": "n/a"}
    mem_mhz = re.sub(r"\s*MHz$", "", parts[1], flags=re.IGNORECASE) or "n/a"
    return {"raw": line, "pstate": parts[0] or "n/a", "mem_mhz": mem_mhz, "vram": parts[2] or "n/a"}


def fetch_tags(endpoint: str, timeout: int = 10) -> tuple[set[str] | None, str | None]:
    try:
        with urllib.request.urlopen(f"{endpoint.rstrip('/')}/api/tags", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return {m["name"] for m in data.get("models", []) if "name" in m}, None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return None, str(exc)


def _stream_chat(endpoint: str, payload: dict, timeout: int = 120) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(f"{endpoint.rstrip('/')}/api/chat", data=body, headers={"Content-Type": "application/json"})
    t0, first_tok, content, thinking, final = time.perf_counter(), None, [], [], {}
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            if not (line := raw.decode("utf-8").strip()):
                continue
            chunk = json.loads(line)
            msg = chunk.get("message") or {}
            c_txt, t_txt = msg.get("content", ""), msg.get("thinking", "")
            if first_tok is None and (c_txt or t_txt):
                first_tok = time.perf_counter() - t0
            content.append(c_txt)
            thinking.append(t_txt)
            if chunk.get("done"):
                final = chunk
    total_s = round(time.perf_counter() - t0, 3)
    eval_n, eval_ns, load_ns = final.get("eval_count", 0), final.get("eval_duration", 0), final.get("load_duration")
    return {
        "response": "".join(content), "thinking": "".join(thinking),
        "first_token_s": round(first_tok, 3) if first_tok is not None else None,
        "total_s": total_s, "eval_count": eval_n,
        "load_s": round(load_ns / 1e9, 3) if isinstance(load_ns, (int, float)) else None,
        "tok_per_s": round(eval_n / (eval_ns / 1e9), 2) if eval_n and eval_ns else None,
    }


def run_prompt(endpoint: str, model: str, prompt: str, use_think: bool = True, timeout: int = 120) -> tuple[dict, bool]:
    payload: dict = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "options": {"num_predict": 128, "num_ctx": 4096},
    }
    if use_think:
        payload["think"] = False
    try:
        return _stream_chat(endpoint, payload, timeout=timeout), use_think
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        if use_think and exc.code == 400 and "think" in err_body.lower():
            payload.pop("think", None)
            return _stream_chat(endpoint, payload, timeout=timeout), False
        raise urllib.error.HTTPError(exc.url, exc.code, err_body or exc.reason, exc.hdrs, None) from None


def _avg(vals: list[float | None], digits: int) -> float | None:
    clean = [v for v in vals if v is not None]
    return round(sum(clean) / len(clean), digits) if clean else None

def _is_json(text: str) -> bool:
    try:
        return isinstance(json.loads(text.strip()), (dict, list, str, int, float, bool, type(None)))
    except json.JSONDecodeError:
        return False

def bench_model(endpoint: str, model: str, available: set[str] | None, tags_err: str | None) -> dict:
    if available is None:
        return {"model": model, "status": "unreachable", "error": tags_err, "prompts": []}
    if model not in available:
        return {"model": model, "status": "missing", "error": "not in /api/tags", "prompts": []}
    runs, error, use_think, total_n = [], None, True, len(PROMPTS)
    gpu = {"raw": None, "pstate": "n/a", "mem_mhz": "n/a", "vram": "n/a"}
    for idx, (label, text) in enumerate(PROMPTS, 1):
        try:
            res, use_think = run_prompt(endpoint, model, text, use_think=use_think, timeout=120)
            res["label"] = label
            if label == "json_tool":
                res["json_ok"] = _is_json(res["response"])
            runs.append(res)
            tps = "n/a" if res["tok_per_s"] is None else f"{res['tok_per_s']:.1f}"
            print(f"[{idx}/{total_n}] {model} | {res['total_s']:.1f}s | {tps} tok/s | eval={res['eval_count']}", flush=True)
            if idx == 1:
                gpu = probe_gpu()
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            error = str(exc)
            print(f"[{idx}/{total_n}] {model} | ERROR: {error}", flush=True)
            break
    ps_raw, proc = probe_ollama_ps(model)
    return {"model": model, "status": "ok" if len(runs) == total_n else "error", "error": error,
            "cold_load_s": runs[0]["load_s"] if runs else None, "avg_tok_s": _avg([p["tok_per_s"] for p in runs], 2),
            "avg_first_tok_s": _avg([p["first_token_s"] for p in runs], 3),
            "total_s": round(sum(p["total_s"] for p in runs), 3) if runs else None,
            "think_flag_accepted": use_think, "processor": proc, "pstate": gpu["pstate"],
            "mem_mhz": gpu["mem_mhz"], "vram": gpu["vram"], "gpu_raw": gpu["raw"], "ollama_ps": ps_raw, "prompts": runs}


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark local Ollama models.")
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS, help="Models (space/comma-separated).")
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    ap.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    ap.add_argument("--dry-run", action="store_true", help="Print plan without running probes or requests.")
    args = ap.parse_args()
    models = [m.strip() for item in args.models for m in item.split(",") if m.strip()]
    if args.dry_run:
        print(f"endpoint: {args.endpoint}\nmodels: {', '.join(models)}\noutput: {args.output}\nprompts: {', '.join(k for k, _ in PROMPTS)}")
        return 0
    available, tags_err = fetch_tags(args.endpoint)
    results = [bench_model(args.endpoint, m, available, tags_err) for m in models]
    ps_raw, _ = probe_ollama_ps()
    sys_gpu = probe_gpu()
    payload = {"timestamp": dt.datetime.now(dt.timezone.utc).isoformat(), "endpoint": args.endpoint, "system_probes": {"ollama_ps": ps_raw, "vram": sys_gpu["vram"], "pstate": sys_gpu["pstate"], "mem_mhz": sys_gpu["mem_mhz"]}, "models": results}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("| Model | Load(s) | Tok/s | TTFT(s) | Total(s) | Proc | PState | Mem MHz | VRAM |\n|---|---:|---:|---:|---:|---|---|---:|---|")
    for r in results[:6]:
        if r["status"] != "ok":
            print(f"| {r['model']} | {r['status']} | - | - | - | - | - | - | - |")
            continue
        fmt = ["n/a" if r[k] is None else str(r[k]) for k in ("cold_load_s", "avg_tok_s", "avg_first_tok_s", "total_s")]
        print(f"| {r['model']} | {' | '.join(fmt)} | {r['processor']} | {r['pstate']} | {r['mem_mhz']} | {r['vram']} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
