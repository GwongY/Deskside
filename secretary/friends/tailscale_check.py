"""Read-only Tailscale status checker for AI Group Chat setup.

NEVER runs `tailscale up`, `tailscale funnel --bg`, `tailscale serve`, or any
command that changes the PC or network. Runs only `tailscale status --json`
and `tailscale funnel status` with `**NO_WINDOW`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from secretary.procutil import NO_WINDOW

DNS_ADMIN_URL = "https://login.tailscale.com/admin/dns"
ACL_ADMIN_URL = "https://login.tailscale.com/admin/acls"
DOWNLOAD_URL = "https://tailscale.com/download"
FUNNEL_NODE_ATTR_SNIPPET = (
    '"nodeAttrs": [{"target": ["autogroup:member"], "attr": ["funnel"]}]'
)


def find_tailscale_bin() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    if os.name == "nt":
        for cand in (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Tailscale" / "tailscale.exe",
        ):
            if cand.is_file():
                return str(cand)
    return None


def _run_readonly(
    cmd: list[str], *, run_fn: Callable[..., Any] = subprocess.run, timeout: int = 8
) -> tuple[int, str, str]:
    try:
        r = run_fn(cmd, capture_output=True, text=True, timeout=timeout, **NO_WINDOW)
        return int(getattr(r, "returncode", 0)), str(getattr(r, "stdout", "") or ""), str(getattr(r, "stderr", "") or "")
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def _clean_dns_name(raw: str) -> str:
    return (raw or "").strip().rstrip(".").lower()


def check_tailscale(
    *,
    port: int = 8771,
    bin_path: str | None = None,
    run_fn: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """Inspect local Tailscale readiness (read-only) and return guided steps."""
    p = int(port)
    open_cmd = f"tailscale funnel --bg {p}"
    close_cmd = "tailscale funnel --https=443 off"
    exe = bin_path if bin_path is not None else find_tailscale_bin()

    if not exe:
        return {
            "installed": False,
            "running": False,
            "dns_name": "",
            "magic_dns": False,
            "https_enabled": False,
            "funnel_allowed": False,
            "funnel_active": False,
            "mcp_url": "",
            "open_cmd": open_cmd,
            "close_cmd": close_cmd,
            "summary": "Tailscale is not installed on this PC. Install it and sign in to expose port "
            f"{p} to cloud AIs.",
            "steps": [
                {
                    "id": "installed",
                    "label": "Install Tailscale",
                    "ok": False,
                    "detail": "Not found on PATH or in Program Files.",
                    "link": DOWNLOAD_URL,
                },
            ],
        }

    rc_st, out_st, err_st = _run_readonly([exe, "status", "--json"], run_fn=run_fn)
    try:
        data = json.loads(out_st) if rc_st == 0 and out_st.strip() else {}
    except ValueError:
        data = {}

    backend_state = str(data.get("BackendState") or "")
    running = backend_state == "Running"
    self_info = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    dns_name = _clean_dns_name(str(self_info.get("DNSName") or ""))
    magic_dns = bool(dns_name)
    cert_domains = data.get("CertDomains") if isinstance(data.get("CertDomains"), list) else []
    https_enabled = len([d for d in cert_domains if str(d or "").strip()]) > 0

    caps_raw = self_info.get("Capabilities") if isinstance(self_info.get("Capabilities"), list) else []
    cap_map = self_info.get("CapMap") if isinstance(self_info.get("CapMap"), dict) else {}
    caps_lower = [str(c).lower() for c in caps_raw] + [str(k).lower() for k in cap_map.keys()]
    funnel_allowed = any("funnel" in c for c in caps_lower)

    rc_fn, out_fn, err_fn = _run_readonly([exe, "funnel", "status"], run_fn=run_fn)
    funnel_text = (out_fn + "\n" + err_fn).strip()
    funnel_low = funnel_text.lower()
    funnel_active = (
        rc_fn == 0
        and bool(funnel_text)
        and "no serve config" not in funnel_low
        and (f":{p}" in funnel_low or f"/{p}" in funnel_low or f" {p}" in funnel_low or "funnel on" in funnel_low)
    )
    if funnel_active:
        funnel_allowed = True

    mcp_url = f"https://{dns_name}/mcp" if dns_name else ""

    steps: list[dict[str, Any]] = [
        {
            "id": "installed",
            "label": "Tailscale installed",
            "ok": True,
            "detail": "Found Tailscale CLI.",
        },
        {
            "id": "running",
            "label": "Tailscale running & signed in",
            "ok": running,
            "detail": f"State: {backend_state}" if backend_state else (err_st.strip()[:120] or "Not running."),
        },
        {
            "id": "magic_dns",
            "label": "MagicDNS enabled",
            "ok": magic_dns,
            "detail": dns_name if dns_name else "Enable MagicDNS in Tailscale Admin -> DNS.",
            "link": "" if magic_dns else DNS_ADMIN_URL,
        },
        {
            "id": "https",
            "label": "HTTPS Certificates enabled",
            "ok": https_enabled,
            "detail": (
                f"Certificates active ({len(cert_domains)} domain(s))."
                if https_enabled
                else "CertDomains is empty on this PC. Open Admin -> DNS -> HTTPS Certificates -> Enable HTTPS."
            ),
            "link": "" if https_enabled else DNS_ADMIN_URL,
        },
        {
            "id": "funnel_acl",
            "label": "Funnel allowed in tailnet policy",
            "ok": funnel_allowed,
            "detail": (
                "Funnel capability present."
                if funnel_allowed
                else "If `tailscale funnel` asks for permission, add funnel to nodeAttrs in Admin -> Access controls -> JSON editor."
            ),
            "link": "" if funnel_allowed else ACL_ADMIN_URL,
            "command": "" if funnel_allowed else FUNNEL_NODE_ATTR_SNIPPET,
        },
        {
            "id": "funnel_open",
            "label": f"Funnel open on port {p}",
            "ok": funnel_active,
            "detail": (
                f"Active -> {mcp_url}" if funnel_active and mcp_url else f"Run this command by hand in PowerShell: {open_cmd}"
            ),
            "command": "" if funnel_active else open_cmd,
        },
    ]

    if not running:
        summary = "Tailscale is installed but not running/signed in. Start Tailscale from the tray icon, then check again."
    elif not magic_dns:
        summary = "MagicDNS is off. Turn it on in Tailscale Admin -> DNS, then check again."
    elif not https_enabled:
        summary = (
            "MagicDNS is on, but HTTPS Certificates are NOT active on this PC yet (CertDomains is empty). "
            "Open Tailscale Admin -> DNS -> HTTPS Certificates -> Enable HTTPS, wait ~10s, then check again."
        )
    elif not funnel_active:
        summary = (
            f"Ready to open Funnel! Run `{open_cmd}` in PowerShell. "
            + (
                f"Your MCP URL will be {mcp_url}."
                if mcp_url
                else ""
            )
            + (
                ""
                if funnel_allowed
                else " (If Tailscale says Funnel isn't enabled, allow `funnel` in Admin -> Access controls -> JSON editor.)"
            )
        )
    else:
        summary = f"Funnel is open! Give outside AIs the URL {mcp_url or 'https://<pc>.<tailnet>.ts.net/mcp'}."

    return {
        "installed": True,
        "running": running,
        "dns_name": dns_name,
        "magic_dns": magic_dns,
        "https_enabled": https_enabled,
        "funnel_allowed": funnel_allowed,
        "funnel_active": funnel_active,
        "mcp_url": mcp_url,
        "open_cmd": open_cmd,
        "close_cmd": close_cmd,
        "summary": summary,
        "steps": steps,
    }
