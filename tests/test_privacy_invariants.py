"""Phase 3 static privacy-invariant CI gate: AST import scan + .gitignore protection."""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRETARY_DIR = ROOT / "secretary"

FORBIDDEN_CLOUD_SDKS = frozenset({"openai", "anthropic", "google", "requests"})
NETWORK_ALLOWLIST_PREFIXES = (
    "llm/client.py",
    "llm/setup_ai.py",  # downloads the pinned AI files when the owner presses the button; sends nothing
    "llm/ear.py",  # hold-to-talk: speaks only to its own llama-server on 127.0.0.1 (address fixed in code, tests/test_voice.py)
    "voice/local_tts.py",  # optional local TTS: loopback-only (127.0.0.1/localhost/::1), redirects refused
    "collectors/",
    "bot/",
    "pipeline/live_scout.py",
    "pipeline/calendar_sync.py",  # reads the calendar link the owner pasted: GET only, IP-pinned, same site
    "friends/client.py",  # single A2A client called only by friends/send.py (loopback or .ts.net only)
    "app_update.py",  # owner-triggered GitHub Releases GET only; strict ALLOWED_HOSTS checked on every redirect
    "mcp_client.py",  # local MCP servers only (stdio or 127.0.0.1/localhost/::1); no remote hosts
)
URL_PARSE_ALLOWLIST = NETWORK_ALLOWLIST_PREFIXES + (
    "dashboard/source_link.py",  # picks the page to open in the owner's own browser when they press Open; never fetches
    "safety/allowlist.py",
    "safety/mail_clean.py",  # parses link text for tracker hosts; never fetches
    "agent_loop/fast_pick.py",  # checks urlsplit().query on current observation URL only; never fetches
    "friends/invite.py",  # parses invite text only; never fetches
    "lectures/discover.py",  # parses recording link strings only; never fetches
    "lectures/hosts.py",  # checks recording host strings only; never fetches
    "lectures/store.py",  # strips secret query/fragment for recording_key hashing; never fetches
    "pipeline/course_files.py",  # resolves/validates Canvas file URL strings; GET goes via CanvasApiReader
    "unsubscribe.py",  # validates/resolves unsubscribe URLs; Playwright handles navigation in temp profile
    "textutil.py",
)


def _rel_posix(path: Path) -> str:
    return path.relative_to(SECRETARY_DIR).as_posix()


def _is_under(rel: str, prefixes: tuple[str, ...]) -> bool:
    return any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in prefixes)


def test_no_cloud_llm_or_rogue_network_imports_in_secretary():
    violations: list[str] = []
    for py_file in sorted(SECRETARY_DIR.rglob("*.py")):
        rel = _rel_posix(py_file)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.name
                    top = name.split(".")[0]
                    if top in FORBIDDEN_CLOUD_SDKS:
                        violations.append(f"{rel}:{node.lineno}: forbidden import '{name}'")
                    elif top == "httpx" and not _is_under(rel, NETWORK_ALLOWLIST_PREFIXES):
                        violations.append(f"{rel}:{node.lineno}: httpx outside allowlist")
                    elif name == "urllib.parse":
                        if not _is_under(rel, URL_PARSE_ALLOWLIST):
                            violations.append(f"{rel}:{node.lineno}: urllib.parse outside allowlist")
                    elif top in ("urllib", "http") and not _is_under(rel, NETWORK_ALLOWLIST_PREFIXES):
                        violations.append(f"{rel}:{node.lineno}: {name} outside allowlist")
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod = node.module
                top = mod.split(".")[0]
                if top in FORBIDDEN_CLOUD_SDKS:
                    violations.append(f"{rel}:{node.lineno}: forbidden from-import '{mod}'")
                elif top == "httpx" and not _is_under(rel, NETWORK_ALLOWLIST_PREFIXES):
                    violations.append(f"{rel}:{node.lineno}: httpx outside allowlist")
                elif mod == "urllib.parse":
                    if not _is_under(rel, URL_PARSE_ALLOWLIST):
                        violations.append(f"{rel}:{node.lineno}: urllib.parse outside allowlist")
                elif top in ("urllib", "http") and not _is_under(rel, NETWORK_ALLOWLIST_PREFIXES):
                    violations.append(f"{rel}:{node.lineno}: {mod} outside allowlist")

    assert violations == [], "Privacy/network AST violations:\n" + "\n".join(violations)


def test_gitignore_protects_all_private_and_real_data_paths():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    required_paths = [
        ".env",
        "data/secretary.db",
        "eval/real_gold.jsonl",
        "eval/real_log.csv",
        "data/model_comparison_multi.json",
        "recon/sample.html",
        "data/finance.db",
        "data/vault_drop/statement.pdf",
        "data/finance_exports/budget-2026-12.csv",
    ]
    for path in required_paths:
        res = subprocess.run(
            ["git", "check-ignore", "-q", path],
            cwd=ROOT,
            check=False,
        )
        assert res.returncode == 0, f"{path} is NOT ignored by .gitignore"

    for token in (".env", "data/", "eval/real_gold.jsonl", "eval/real_log.csv", "recon/",
                  "data/finance.db", "data/vault_drop/"):
        assert token in gi


def test_finance_modules_have_no_network_or_cloud_imports():
    """The finance vault is local-only: no httpx/urllib/http/requests and no cloud SDKs in its modules."""
    banned = {"httpx", "urllib", "http", "requests", "openai", "anthropic", "google", "socket", "smtplib"}
    for rel in ("pipeline/finance.py", "store/finance_db.py", "collectors/finance_drop.py"):
        tree = ast.parse((SECRETARY_DIR / rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                assert n.split(".")[0] not in banned, f"{rel}: forbidden import {n}"
