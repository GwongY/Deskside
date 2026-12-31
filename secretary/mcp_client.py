"""Local-first MCP client ("Connectors") with T0/T2/T3 safety gating.

Connects to user-configured local MCP servers (over `stdio`, or loopback-only Streamable HTTP).
- Never connects to non-loopback HTTP MCP servers (enforces local-first privacy).
- Classifies every discovered tool as:
    - T0: read-only allowlist (runs automatically; output wrapped in <<<UNTRUSTED-...>>>)
    - T2: staged write (always requires signed approval before execution)
    - T3: destructive / irreversible / credential / shell (always blocked)
- Connector configs live in the SQLite `setting` table under `mcp_connectors`.
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import uuid
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlparse

from secretary.safety.untrusted import wrap_untrusted
from secretary.store import repo

SETTING_KEY = "mcp_connectors"

TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "gmail-mcp",
        "name": "Gmail (MCP)",
        "transport": "stdio",
        "command": ["npx", "-y", "@gongrzhe/server-gmail-autoauth-mcp"],
        "url": "",
        "description": "Local Gmail MCP server (uses local Google credentials).",
    },
    {
        "id": "ms365-mcp",
        "name": "Microsoft 365 (MCP)",
        "transport": "stdio",
        "command": ["npx", "-y", "@softeria/ms-365-mcp-server"],
        "url": "",
        "description": "Outlook mail, calendar & OneDrive via local Microsoft 365 MCP.",
    },
    {
        "id": "gcal-mcp",
        "name": "Google Calendar (MCP)",
        "transport": "stdio",
        "command": ["npx", "-y", "@cocal/google-calendar-mcp"],
        "url": "",
        "description": "Local Google Calendar MCP server.",
    },
    {
        "id": "notion-mcp",
        "name": "Notion (MCP)",
        "transport": "stdio",
        "command": ["npx", "-y", "@notionhq/notion-mcp-server"],
        "url": "",
        "description": "Local Notion MCP server.",
    },
    {
        "id": "filesystem",
        "name": "Local folder (MCP)",
        "transport": "stdio",
        "command": ["npx", "-y", "@modelcontextprotocol/server-filesystem"],
        "url": "",
        "description": "Read/browse one local folder you choose.",
    },
    {
        "id": "custom-stdio",
        "name": "Custom local command (stdio)",
        "transport": "stdio",
        "command": [],
        "url": "",
        "description": "Any local MCP command run on this PC.",
    },
    {
        "id": "custom-http",
        "name": "Local MCP server (HTTP)",
        "transport": "http",
        "command": [],
        "url": "",
        "description": "Loopback-only HTTP MCP server (127.0.0.1 / localhost).",
    },
]

_T3_RE = re.compile(
    r"(?:^|[^a-z0-9])(delete|remove|drop|purge|wipe|destroy|pay|transfer|purchase|checkout|"
    r"password|secret|token|login|sign_?in|submit|withdraw|exec|shell|"
    r"run_?command|bash|powershell)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_T0_VERBS = (
    "get", "list", "read", "search", "find", "fetch",
    "query", "show", "describe", "check", "lookup", "count",
)
_T0_PREFIX_RE = re.compile(r"^(?:" + "|".join(_T0_VERBS) + r")(?:_|$)", re.IGNORECASE)
_SHELL_META_RE = re.compile(r"[;&|`$<>]")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class ConnectorError(ValueError):
    """Raised when a connector configuration fails validation."""


def classify_tool(name: str, description: str = "") -> Literal["T0", "T2", "T3"]:
    """Classify an MCP tool into T0 (read-only), T2 (needs approval), or T3 (blocked)."""
    nm = (name or "").strip()
    desc = (description or "").strip()
    if _T3_RE.search(nm) or _T3_RE.search(desc):
        return "T3"
    if _T0_PREFIX_RE.match(nm):
        return "T0"
    return "T2"


def _normalize_command(raw: Any) -> list[str]:
    if isinstance(raw, str):
        parts = [p for p in raw.strip().split() if p]
    elif isinstance(raw, list):
        parts = [str(p).strip() for p in raw if str(p).strip()]
    else:
        raise ConnectorError("Give a local command as a list of arguments.")
    if not parts:
        raise ConnectorError("Give a command to run.")
    if len(parts) > 16:
        raise ConnectorError("Too many command arguments (max 16).")
    exe = parts[0]
    if _SHELL_META_RE.search(exe):
        raise ConnectorError("Command name must not contain shell metacharacters.")
    return parts


def _normalize_loopback_url(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ConnectorError("Give a local server address, e.g. 127.0.0.1:8000/mcp.")
    if "://" not in text:
        text = "http://" + text
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https"):
        raise ConnectorError("Local MCP server must use http:// on this PC.")
    host = (parsed.hostname or "").strip().lower().strip("[]")
    if host not in _LOOPBACK_HOSTS:
        raise ConnectorError("Remote MCP servers are blocked. Use 127.0.0.1 or localhost only.")
    if parsed.username or parsed.password:
        raise ConnectorError("Do not include credentials in the MCP URL.")
    return text


def validate_connector(data: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one connector config dict."""
    name = " ".join(str(data.get("name") or "").split())
    if not name or len(name) > 60:
        raise ConnectorError("Connector name must be 1 to 60 characters.")
    transport = str(data.get("transport") or "stdio").strip().lower()
    if transport not in ("stdio", "http", "oauth"):
        raise ConnectorError("Transport must be stdio, http, or oauth.")
    command: list[str] = []
    url = ""
    if transport == "stdio":
        command = _normalize_command(data.get("command"))
    elif transport == "http":
        url = _normalize_loopback_url(data.get("url"))
    cid = str(data.get("id") or "").strip() or uuid.uuid4().hex[:10]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", cid):
        cid = uuid.uuid4().hex[:10]
    return {
        "id": cid,
        "name": name,
        "transport": transport,
        "command": command,
        "url": url,
        "enabled": bool(data.get("enabled", True)),
        "template": str(data.get("template") or "")[:40],
        "account": str(data.get("account") or "").strip()[:80],
    }


def detect_auth_hint(connector: dict[str, Any], error: Exception | None = None) -> str:
    """Return a clear, owner-facing hint when a local MCP server fails to start or connect."""
    import shutil

    if connector.get("transport") == "stdio":
        cmd = connector.get("command") or []
        exe = str(cmd[0]) if cmd else ""
        if exe and shutil.which(exe) is None:
            return f"'{exe}' is not installed on this PC. Install Node.js (for npx) or use Google Sign-in above."
    tpl = str(connector.get("template") or "")
    if tpl == "ms365-mcp":
        return "Click Connect on Microsoft 365 (MCP) to sign in with the pop-up window (no Node.js needed)."
    if tpl == "gmail-mcp":
        return "Click Connect on Gmail (MCP) to sign in with Google in the pop-up window."
    if tpl == "gcal-mcp":
        return "Click Connect on Google Calendar (MCP) to sign in with Google in the pop-up window."
    if tpl == "notion-mcp":
        return "Click Connect on Notion (MCP) to sign in with Notion in the pop-up window."
    err_name = type(error).__name__ if error is not None else "error"
    return f"Could not connect ({err_name})."


def list_connectors(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    raw = repo.get_setting(conn, SETTING_KEY)
    if not raw:
        return []
    try:
        items = json.loads(raw)
        return items if isinstance(items, list) else []
    except ValueError:
        return []


def _write_connectors(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> None:
    repo.set_setting(conn, SETTING_KEY, json.dumps(items))


def get_connector(conn: sqlite3.Connection, cid: str) -> dict[str, Any] | None:
    for c in list_connectors(conn):
        if str(c.get("id")) == str(cid):
            return c
    return None


def save_connector(conn: sqlite3.Connection, data: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    item = validate_connector(data)
    items = list_connectors(conn)
    replaced = False
    for i, existing in enumerate(items):
        if existing.get("id") == item["id"]:
            items[i] = item
            replaced = True
            break
    if not replaced:
        if len(items) >= 20:
            raise ConnectorError("Maximum of 20 connectors reached.")
        items.append(item)
    _write_connectors(conn, items)
    repo.audit(
        conn,
        "owner",
        "connector_saved",
        {"id": item["id"], "transport": item["transport"], "replaced": replaced},
        now=now,
    )
    conn.commit()
    return item


def delete_connector(conn: sqlite3.Connection, cid: str, *, now: datetime) -> bool:
    items = list_connectors(conn)
    new_items = [c for c in items if str(c.get("id")) != str(cid)]
    if len(new_items) == len(items):
        return False
    _write_connectors(conn, new_items)
    repo.audit(conn, "owner", "connector_removed", {"id": str(cid)}, now=now)
    conn.commit()
    return True


def set_enabled(conn: sqlite3.Connection, cid: str, enabled: bool, *, now: datetime) -> dict[str, Any] | None:
    items = list_connectors(conn)
    found = None
    for c in items:
        if str(c.get("id")) == str(cid):
            c["enabled"] = bool(enabled)
            found = c
            break
    if found is None:
        return None
    _write_connectors(conn, items)
    repo.audit(conn, "owner", "connector_toggled", {"id": str(cid), "enabled": bool(enabled)}, now=now)
    conn.commit()
    return found


def ensure_oauth_connector(
    conn: sqlite3.Connection,
    template_id: str,
    account: str,
    *,
    now: datetime,
) -> dict[str, Any]:
    """Create or enable an `oauth`-transport connector for a signed-in account."""
    tpl_map = {str(t["id"]): t for t in TEMPLATES}
    tpl = tpl_map.get(template_id) or {}
    base_name = str(tpl.get("name") or template_id)
    acct = (account or "").strip()[:80]
    for existing in list_connectors(conn):
        if (
            existing.get("template") == template_id
            and existing.get("transport") == "oauth"
            and (existing.get("account") or "").casefold() == acct.casefold()
        ):
            if not existing.get("enabled", True):
                set_enabled(conn, str(existing["id"]), True, now=now)
            return existing
    return save_connector(
        conn,
        {
            "name": base_name,
            "transport": "oauth",
            "command": [],
            "url": "",
            "enabled": True,
            "template": template_id,
            "account": acct,
        },
        now=now,
    )


def _extract_result_text(result: Any) -> str:
    content = getattr(result, "content", None)
    if not content:
        return str(result) if result is not None else ""
    parts: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(str(text))
        elif isinstance(block, dict) and "text" in block:
            parts.append(str(block["text"]))
        else:
            parts.append(str(block))
    return "\n".join(parts)


async def _open_session(connector: dict[str, Any], fn: Any, *, timeout_s: float) -> Any:
    from mcp.client.session import ClientSession

    valid = validate_connector(connector)
    if valid["transport"] == "stdio":
        from mcp.client.stdio import StdioServerParameters, stdio_client

        cmd = valid["command"]
        params = StdioServerParameters(command=cmd[0], args=cmd[1:])
        async with stdio_client(params) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(), timeout=timeout_s)
                return await asyncio.wait_for(fn(session), timeout=timeout_s)
    else:
        from mcp.client.streamable_http import streamable_http_client

        async with streamable_http_client(valid["url"]) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(), timeout=timeout_s)
                return await asyncio.wait_for(fn(session), timeout=timeout_s)


_OAUTH_TOOLS: dict[str, list[dict[str, Any]]] = {
    "gmail": [
        {"name": "list_messages", "description": "List recent Gmail messages (read-only).", "tier": "T0"},
        {"name": "search_messages", "description": "Search Gmail messages by query (read-only).", "tier": "T0"},
    ],
    "gcal": [
        {"name": "list_events", "description": "List upcoming Google Calendar events (read-only).", "tier": "T0"},
        {"name": "search_events", "description": "Search Google Calendar events by query (read-only).", "tier": "T0"},
    ],
    "ms365": [
        {"name": "list_messages", "description": "List recent Outlook mail messages (read-only).", "tier": "T0"},
        {"name": "list_events", "description": "List upcoming Outlook calendar events (read-only).", "tier": "T0"},
        {"name": "list_files", "description": "List OneDrive root files (read-only).", "tier": "T0"},
    ],
    "notion": [
        {"name": "search_pages", "description": "Search Notion pages and databases (read-only).", "tier": "T0"},
        {"name": "read_page", "description": "Read a Notion page by ID (read-only).", "tier": "T0"},
    ],
    "filesystem": [
        {"name": "list_files", "description": "List files in the local folder (read-only).", "tier": "T0"},
        {"name": "read_file", "description": "Read a text file in the local folder (read-only).", "tier": "T0"},
    ],
}


def _oauth_provider_for(connector: dict[str, Any]) -> str:
    from secretary.collectors.connector_oauth import TEMPLATE_TO_PROVIDER

    tpl = str(connector.get("template") or "").strip()
    return TEMPLATE_TO_PROVIDER.get(tpl, "")


def _call_oauth_tool(
    connector: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any],
    *,
    settings: Any,
    opener: Any = None,
) -> dict[str, Any]:
    import urllib.parse
    import urllib.request

    from secretary.collectors import connector_oauth, gmail_oauth

    if settings is None:
        raise RuntimeError("Settings required for OAuth connector.")
    provider = _oauth_provider_for(connector)
    if not provider:
        raise RuntimeError("Unknown OAuth connector template.")
    acct = str(connector.get("account") or "").strip()

    def _get_json(url: str, token: str, *, method: str = "GET", body: dict[str, Any] | None = None,
                  extra_headers: dict[str, str] | None = None) -> dict[str, Any]:
        hdrs = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if extra_headers:
            hdrs.update(extra_headers)
        data = None
        if body is not None:
            hdrs["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        open_fn = opener or urllib.request.urlopen
        with open_fn(req, timeout=20) as resp:
            raw = resp.read()
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}

    if provider == "gmail":
        token = gmail_oauth.refresh_access_token(settings)
        q = str(arguments.get("query") or "").strip()
        qs = urllib.parse.urlencode({"maxResults": min(20, int(arguments.get("limit") or 10)), **({"q": q} if q else {})})
        res = _get_json(f"https://gmail.googleapis.com/gmail/v1/users/me/messages?{qs}", token)
        raw = json.dumps(res.get("messages") or [], indent=2)
    elif provider == "gcal":
        token, _ = connector_oauth.get_access_token(settings, "gcal", address=acct, opener=opener)
        q = str(arguments.get("query") or "").strip()
        params: dict[str, Any] = {
            "maxResults": min(20, int(arguments.get("limit") or 10)),
            "singleEvents": "true",
            "orderBy": "startTime",
            "timeMin": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if q:
            params["q"] = q
        res = _get_json(f"https://www.googleapis.com/calendar/v3/calendars/primary/events?{urllib.parse.urlencode(params)}", token)
        items = [
            {
                "summary": e.get("summary", ""),
                "start": (e.get("start") or {}).get("dateTime") or (e.get("start") or {}).get("date", ""),
                "end": (e.get("end") or {}).get("dateTime") or (e.get("end") or {}).get("date", ""),
                "location": e.get("location", ""),
            }
            for e in (res.get("items") or [])
        ]
        raw = json.dumps(items, indent=2)
    elif provider == "ms365":
        token, _ = connector_oauth.get_access_token(settings, "ms365", address=acct, opener=opener)
        limit = min(20, int(arguments.get("limit") or 10))
        if tool_name == "list_events":
            res = _get_json(f"https://graph.microsoft.com/v1.0/me/events?$top={limit}&$select=subject,start,end,location", token)
            raw = json.dumps(res.get("value") or [], indent=2)
        elif tool_name == "list_files":
            res = _get_json(f"https://graph.microsoft.com/v1.0/me/drive/root/children?$top={limit}&$select=name,size,webUrl", token)
            raw = json.dumps(res.get("value") or [], indent=2)
        else:
            res = _get_json(f"https://graph.microsoft.com/v1.0/me/messages?$top={limit}&$select=subject,from,receivedDateTime", token)
            raw = json.dumps(res.get("value") or [], indent=2)
    elif provider == "notion":
        token, _ = connector_oauth.get_access_token(settings, "notion", address=acct, opener=opener)
        nh = {"Notion-Version": "2022-06-28"}
        if tool_name == "read_page":
            pid = str(arguments.get("page_id") or "").strip()
            if not pid:
                raise ValueError("Give a Notion page_id.")
            res = _get_json(f"https://api.notion.com/v1/blocks/{urllib.parse.quote(pid)}/children?page_size=25", token, extra_headers=nh)
            raw = json.dumps(res.get("results") or [], indent=2)
        else:
            q = str(arguments.get("query") or "").strip()
            res = _get_json("https://api.notion.com/v1/search", token, method="POST", body={"query": q, "page_size": 10}, extra_headers=nh)
            raw = json.dumps(res.get("results") or [], indent=2)
    else:
        raise RuntimeError(f"Unsupported OAuth provider: {provider}")

    src = f"mcp:{connector.get('name', 'connector')}:{tool_name}"
    return {
        "tool": tool_name,
        "tier": "T0",
        "is_error": False,
        "output": wrap_untrusted(raw, src),
    }


def _is_native_filesystem(connector: dict[str, Any]) -> bool:
    if str(connector.get("template") or "") != "filesystem":
        return False
    cmd = connector.get("command") or []
    return list(cmd) == ["npx", "-y", "@modelcontextprotocol/server-filesystem"] or str(connector.get("transport") or "") == "oauth"


def _call_filesystem_tool(connector: dict[str, Any], tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    from pathlib import Path

    raw_root = str(connector.get("account") or "").strip()
    root = (Path(raw_root) if raw_root else (Path.home() / "Documents")).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Folder does not exist: {root}")
    if tool_name == "read_file":
        rel = str(arguments.get("path") or arguments.get("query") or "").strip()
        if not rel:
            raise ValueError("Give a file path inside the folder.")
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise ValueError("File not found inside the allowed folder.")
        raw = target.read_text(encoding="utf-8", errors="replace")[:16000]
    else:
        entries = []
        for p in sorted(root.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:50]:
            entries.append({"name": p.name, "type": "dir" if p.is_dir() else "file"})
        raw = json.dumps({"folder": str(root), "entries": entries}, indent=2)
    src = f"mcp:{connector.get('name', 'Local folder')}:{tool_name}"
    return {"tool": tool_name, "tier": "T0", "is_error": False, "output": wrap_untrusted(raw, src)}


async def list_tools(
    connector: dict[str, Any],
    *,
    timeout_s: float = 15.0,
    session_factory: Any = None,
    settings: Any = None,
) -> list[dict[str, Any]]:
    """Connect to a configured local MCP server (or native OAuth connector) and list its tools."""
    if _is_native_filesystem(connector):
        return list(_OAUTH_TOOLS["filesystem"])
    if str(connector.get("transport") or "").lower() == "oauth":
        provider = _oauth_provider_for(connector)
        return list(_OAUTH_TOOLS.get(provider, []))

    async def _run(session: Any) -> list[dict[str, Any]]:
        res = await session.list_tools()
        tools = getattr(res, "tools", None) or []
        out: list[dict[str, Any]] = []
        for t in tools:
            name = str(getattr(t, "name", "") or "")
            desc = str(getattr(t, "description", "") or "")
            out.append({
                "name": name,
                "description": desc[:200],
                "tier": classify_tool(name, desc),
            })
        return out

    if session_factory is not None:
        async with session_factory() as session:
            return await asyncio.wait_for(_run(session), timeout=timeout_s)
    return await _open_session(connector, _run, timeout_s=timeout_s)


def _pick_connector_and_tool(
    connectors: list[dict[str, Any]],
    query: str,
    connector_name: str = "",
) -> tuple[dict[str, Any] | None, str]:
    enabled = [c for c in connectors if c.get("enabled", True)]
    if not enabled:
        return None, ""
    q = (query or "").lower()
    target_name = (connector_name or "").strip().lower()
    chosen: dict[str, Any] | None = None
    if target_name:
        for c in enabled:
            if target_name in str(c.get("name") or "").lower() or target_name in str(c.get("template") or "").lower():
                chosen = c
                break
    if chosen is None:
        hints = (
            ("notion", "notion-mcp"),
            ("outlook", "ms365-mcp"),
            ("onedrive", "ms365-mcp"),
            ("microsoft", "ms365-mcp"),
            ("ms365", "ms365-mcp"),
            ("365", "ms365-mcp"),
            ("calendar", "gcal-mcp"),
            ("gcal", "gcal-mcp"),
            ("gmail", "gmail-mcp"),
        )
        for kw, tpl in hints:
            if kw in q:
                for c in enabled:
                    if c.get("template") == tpl or kw in str(c.get("name") or "").lower():
                        chosen = c
                        break
            if chosen is not None:
                break
    if chosen is None:
        chosen = enabled[0]

    provider = _oauth_provider_for(chosen)
    if provider == "notion":
        return chosen, "search_pages"
    if provider == "gcal":
        return chosen, "list_events"
    if provider == "ms365":
        if any(w in q for w in ("file", "drive", "onedrive", "doc")):
            return chosen, "list_files"
        if any(w in q for w in ("event", "calendar", "schedule", "meeting")):
            return chosen, "list_events"
        return chosen, "list_messages"
    if provider == "gmail":
        return chosen, "search_messages" if q else "list_messages"
    return chosen, ""


async def run_connector_query(
    conn: sqlite3.Connection,
    settings: Any,
    query: str,
    *,
    connector_name: str = "",
    opener: Any = None,
    session_factory: Any = None,
) -> dict[str, Any]:
    """Run a read-only (T0) query against a matching enabled MCP connector."""
    connectors = list_connectors(conn)
    chosen, tool_name = _pick_connector_and_tool(connectors, query, connector_name=connector_name)
    if chosen is None:
        return {"ok": False, "message": "No enabled MCP connectors yet. Connect one in Settings -> Websites & Mail."}
    if not tool_name:
        tools = await list_tools(chosen, settings=settings, session_factory=session_factory)
        t0 = next((t["name"] for t in tools if t.get("tier") == "T0"), "")
        if not t0:
            return {"ok": False, "message": f"{chosen.get('name', 'Connector')} has no read-only (T0) tools."}
        tool_name = t0
    res = await call_tool(
        chosen,
        tool_name,
        {"query": query[:200], "limit": 10},
        settings=settings,
        opener=opener,
        session_factory=session_factory,
    )
    return {
        "ok": True,
        "connector": chosen.get("name", ""),
        "tool": tool_name,
        "output": res.get("output", ""),
    }


async def call_tool(
    connector: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    approved_t2: bool = False,
    tool_description: str = "",
    timeout_s: float = 20.0,
    session_factory: Any = None,
    settings: Any = None,
    opener: Any = None,
) -> dict[str, Any]:
    """Execute one MCP tool under T0/T2/T3 policy and wrap output as untrusted data."""
    tier = classify_tool(tool_name, tool_description)
    if tier == "T3":
        raise PermissionError("Blocked by T3 safety policy.")
    if tier == "T2" and not approved_t2:
        raise PermissionError("Requires signed T2 approval.")
    if _is_native_filesystem(connector):
        return await asyncio.to_thread(_call_filesystem_tool, connector, tool_name, arguments or {})
    if str(connector.get("transport") or "").lower() == "oauth":
        return await asyncio.to_thread(
            _call_oauth_tool,
            connector,
            tool_name,
            arguments or {},
            settings=settings,
            opener=opener,
        )

    async def _run(session: Any) -> dict[str, Any]:
        res = await session.call_tool(tool_name, arguments or {})
        raw = _extract_result_text(res)
        src = f"mcp:{connector.get('name', 'connector')}:{tool_name}"
        return {
            "tool": tool_name,
            "tier": tier,
            "is_error": bool(getattr(res, "isError", False)),
            "output": wrap_untrusted(raw, src),
        }

    if session_factory is not None:
        async with session_factory() as session:
            return await asyncio.wait_for(_run(session), timeout=timeout_s)
    return await _open_session(connector, _run, timeout_s=timeout_s)


def _pick_connector_and_tool(
    connectors: list[dict[str, Any]],
    query: str,
    connector_name: str = "",
) -> tuple[dict[str, Any] | None, str]:
    enabled = [c for c in connectors if c.get("enabled", True)]
    if not enabled:
        return None, ""
    q = (query or "").lower()
    target_name = (connector_name or "").strip().lower()
    chosen: dict[str, Any] | None = None
    if target_name:
        for c in enabled:
            if target_name in str(c.get("name") or "").lower() or target_name in str(c.get("template") or "").lower():
                chosen = c
                break
    if chosen is None:
        hints = (
            ("notion", "notion-mcp"),
            ("outlook", "ms365-mcp"),
            ("onedrive", "ms365-mcp"),
            ("microsoft", "ms365-mcp"),
            ("ms365", "ms365-mcp"),
            ("365", "ms365-mcp"),
            ("calendar", "gcal-mcp"),
            ("gcal", "gcal-mcp"),
            ("gmail", "gmail-mcp"),
        )
        for kw, tpl in hints:
            if kw in q:
                for c in enabled:
                    if c.get("template") == tpl or kw in str(c.get("name") or "").lower():
                        chosen = c
                        break
            if chosen is not None:
                break
    if chosen is None:
        chosen = enabled[0]

    provider = _oauth_provider_for(chosen)
    if provider == "notion":
        return chosen, "search_pages"
    if provider == "gcal":
        return chosen, "list_events"
    if provider == "ms365":
        if any(w in q for w in ("file", "drive", "onedrive", "doc")):
            return chosen, "list_files"
        if any(w in q for w in ("event", "calendar", "schedule", "meeting")):
            return chosen, "list_events"
        return chosen, "list_messages"
    if provider == "gmail":
        return chosen, "search_messages" if q else "list_messages"
    return chosen, ""


async def run_connector_query(
    conn: sqlite3.Connection,
    settings: Any,
    query: str,
    *,
    connector_name: str = "",
    opener: Any = None,
    session_factory: Any = None,
) -> dict[str, Any]:
    """Run a read-only (T0) query against a matching enabled MCP connector."""
    connectors = list_connectors(conn)
    chosen, tool_name = _pick_connector_and_tool(connectors, query, connector_name=connector_name)
    if chosen is None:
        return {"ok": False, "message": "No enabled MCP connectors yet. Connect one in Settings -> Websites & Mail."}
    if not tool_name:
        tools = await list_tools(chosen, settings=settings, session_factory=session_factory)
        t0 = next((t["name"] for t in tools if t.get("tier") == "T0"), "")
        if not t0:
            return {"ok": False, "message": f"{chosen.get('name', 'Connector')} has no read-only (T0) tools."}
        tool_name = t0
    res = await call_tool(
        chosen,
        tool_name,
        {"query": query[:200], "limit": 10},
        settings=settings,
        opener=opener,
        session_factory=session_factory,
    )
    return {
        "ok": True,
        "connector": chosen.get("name", ""),
        "tool": tool_name,
        "output": res.get("output", ""),
    }
