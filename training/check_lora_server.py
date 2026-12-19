"""Phase 0 step 4: check that llama-server holds the expert adapters and switches them per request.

Start the server first (PowerShell example, adapters converted with convert_lora_to_gguf.py):
  C:\\AI\\llama.cpp\\b13098\\llama-server.exe -m C:\\AI\\models\\Nanbeige4.3-3B-Q4_K_M.gguf ^
      --lora deadline-lora.gguf --lora triage-lora.gguf --lora-init-without-apply ^
      --host 127.0.0.1 --port 8080 --ctx-size 8192 --jinja
Then:
  python training/check_lora_server.py --data training/data_experts/deadline/test.jsonl

What it checks, with stdlib only (urllib, loopback only):
  1. GET /lora-adapters lists the adapters (ids and paths).
  2. The same prompt, temperature 0, with every adapter off and then with each adapter on alone,
     sent as the per-request "lora" field. Different answers mean switching works.
Prints a verdict; exit code 1 if switching could not be shown.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


def _loopback(url: str) -> str:
    host = urlparse(url).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"Refusing a non-loopback server: {host}")
    return url.rstrip("/")


def _call(url: str, payload: dict[str, Any] | None = None, timeout: float = 120.0) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"},
                                 method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - loopback checked above
        return json.loads(resp.read().decode("utf-8"))


def ask(base: str, messages: list[dict[str, str]], lora: list[dict[str, float]] | None, max_tokens: int) -> str:
    body: dict[str, Any] = {"messages": messages, "temperature": 0, "max_tokens": max_tokens,
                            "chat_template_kwargs": {"enable_thinking": False}}
    if lora is not None:
        body["lora"] = lora
    out = _call(f"{base}/v1/chat/completions", body)
    return out["choices"][0]["message"].get("content") or ""


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Check per-request LoRA switching in llama-server")
    p.add_argument("--url", default="http://127.0.0.1:8080")
    p.add_argument("--data", required=True, help="a test.jsonl from training/data_experts/<expert>/")
    p.add_argument("--max-tokens", type=int, default=400)
    a = p.parse_args(argv)
    base = _loopback(a.url)

    try:
        adapters = _call(f"{base}/lora-adapters")
    except urllib.error.URLError as exc:
        print(f"[lora-check] server not reachable at {base}: {exc}")
        return 1
    print(f"[lora-check] adapters loaded: {json.dumps(adapters)}")
    if not adapters:
        print("[lora-check] no adapters: start llama-server with --lora <file> for each expert")
        return 1

    row = json.loads(Path(a.data).read_text(encoding="utf-8").splitlines()[0])
    prompt = row["messages"][:-1]
    off = [{"id": ad["id"], "scale": 0.0} for ad in adapters]
    answers = {"base": ask(base, prompt, off, a.max_tokens)}
    for ad in adapters:
        lora = [{"id": x["id"], "scale": 1.0 if x["id"] == ad["id"] else 0.0} for x in adapters]
        answers[f"adapter {ad['id']} ({Path(str(ad.get('path', ''))).name})"] = ask(base, prompt, lora, a.max_tokens)

    for name, text in answers.items():
        print(f"\n--- {name} ---\n{text[:600]}")
    distinct = len(set(answers.values()))
    ok = distinct > 1
    print(f"\n[lora-check] {distinct} distinct answers from {len(answers)} settings: "
          + ("per-request switching WORKS" if ok else "no difference: switching NOT shown "
             "(check the server build, or fall back to one merged GGUF per expert)"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
