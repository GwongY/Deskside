"""Pure-Python policy, classification, and observation types for desktop UI Automation.

Design: docs/AGENT_LOOP_DESIGN.md §9.1–9.2, §9.6. Ideas from Freefall and Cua Driver only;
all code here is our own, with zero third-party UI Automation dependencies and zero subprocess calls.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from secretary.collectors.portal.agent_actions import _T3_ACTION_RE, _T3_FIELD_RE, Tier
from secretary.safety.untrusted import detect_injection

ALLOWED_APP_IDS: tuple[str, ...] = ("explorer", "outlook", "pdf", "word")

DENIED_PROCESSES: frozenset[str] = frozenset({
    "systemsettings.exe",
    "control.exe",
    "regedit.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "wt.exe",
    "conhost.exe",
    "bash.exe",
    "wsl.exe",
    "taskmgr.exe",
    "mmc.exe",
    "msiexec.exe",
    "consent.exe",
    "1password.exe",
    "keepass.exe",
    "keepassxc.exe",
    "bitwarden.exe",
    "setup.exe",
    "installer.exe",
    "rundll32.exe",
    "regsvr32.exe",
})

DENIED_TITLE_RE = re.compile(
    r"\b(?:windows\s+settings|system\s+settings|control\s+panel|registry\s+editor|"
    r"windows\s+powershell|powershell|command\s+prompt|windows\s+terminal|"
    r"user\s+account\s+control|windows\s+installer|task\s+manager|mmc\s+console)\b|"
    r"設定|控制台|登錄編輯程式|命令提示字元|終端機|工作管理員|安裝程式",
    re.IGNORECASE,
)

APP_PROCESS_MAP: dict[str, frozenset[str]] = {
    "explorer": frozenset({"explorer.exe"}),
    "outlook": frozenset({"outlook.exe", "olk.exe"}),
    "pdf": frozenset({
        "acrord32.exe",
        "acrobat.exe",
        "sumatrapdf.exe",
        "foxitpdfreader.exe",
        "pdfxedit.exe",
        "msedge.exe",
    }),
    "word": frozenset({"winword.exe"}),
}

APP_ALIASES: dict[str, str] = {
    "explorer": "explorer",
    "file explorer": "explorer",
    "files": "explorer",
    "outlook": "outlook",
    "outlook desktop": "outlook",
    "mail": "outlook",
    "pdf": "pdf",
    "pdf viewer": "pdf",
    "acrobat": "pdf",
    "sumatra": "pdf",
    "sumatrapdf": "pdf",
    "word": "word",
    "winword": "word",
}

EXPLORER_ALLOWED_EXTS: frozenset[str] = frozenset({".pdf", ".pptx", ".docx", ".txt", ".md", ".csv", ".ics"})
EXPLORER_EXEC_EXTS: frozenset[str] = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".msi", ".vbs", ".js", ".scr", ".com", ".reg",
})

_DESKTOP_T3_RE = re.compile(
    r"\b(?:delete|remove|permanently|uninstall|format|registry|macro|trust\s*center|"
    r"administrator|run\s+as\s+admin|change\s+password|security\s+settings)\b|"
    r"刪除|永久刪除|移除|解除安裝|格式化|登錄檔|巨集|管理員",
    re.IGNORECASE,
)

_OUTLOOK_MUTATE_RE = re.compile(
    r"\b(?:send|new\s+(?:email|mail|message)|reply|reply\s+all|forward|delete|archive|"
    r"move|junk|spam|sweep|mark\s+(?:as\s+)?read|mark\s+(?:as\s+)?unread|compose|"
    r"settings|options|account|sign\s*out|add\s+account|flag|categorize|rules?)\b|"
    r"傳送|發送|新郵件|回覆|轉寄|刪除|封存|移動|垃圾郵件|標示為已讀|撰寫|設定|帳戶",
    re.IGNORECASE,
)
_OUTLOOK_READ_RE = re.compile(
    r"\b(?:inbox|sent|drafts|archive|folder|folders|message|messages|reading\s+pane|"
    r"mail\s+list|search|find|scroll|page\s+(?:up|down)|subject|preview|refresh|view|open)\b|"
    r"收件匣|寄件備份|草稿|資料夾|郵件|閱讀窗格|搜尋|捲動|查看|開啟",
    re.IGNORECASE,
)

_EXPLORER_T3_RE = re.compile(
    r"\b(?:delete|cut|rename|format|properties|permissions|share|compress|send\s+to|"
    r"open\s+in\s+terminal|powershell|command\s+prompt|permanently)\b|"
    r"刪除|剪下|重新命名|格式化|內容|權限|共用|終端機",
    re.IGNORECASE,
)
_EXPLORER_SAFE_RE = re.compile(
    r"\b(?:back|forward|up|refresh|folder|open|search|find|notes|list|view|name|date|size|sort|tree)\b|"
    r"上一頁|下一頁|向上|重新整理|資料夾|開啟|搜尋|筆記",
    re.IGNORECASE,
)

_PDF_T3_RE = re.compile(
    r"\b(?:sign|certify|certificate|digital\s+id|delete|submit|flatten|encrypt|protect|share|email)\b|"
    r"簽署|憑證|刪除|提交|加密|傳送",
    re.IGNORECASE,
)
_PDF_T2_RE = re.compile(
    r"\b(?:save|print|annotate|comment|highlight|edit|fill|draw|stamp|export|rotate|ocr)\b|"
    r"儲存|列印|註解|標示|編輯|填寫|匯出",
    re.IGNORECASE,
)
_PDF_T0_RE = re.compile(
    r"\b(?:next|prev|previous|page|zoom|fit|search|find|bookmark|outline|thumbnail|scroll|view|document|read)\b|"
    r"下一頁|上一頁|頁|縮放|搜尋|書籤|大綱|捲動|查看",
    re.IGNORECASE,
)

_WORD_T3_RE = re.compile(
    r"\b(?:delete|macro|trust\s*center|password|encrypt|protect|send|share|mail\s+merge|"
    r"developer|vb\s*editor|script|add-?in|upload)\b|"
    r"刪除|巨集|密碼|加密|保護|傳送|分享|增益集",
    re.IGNORECASE,
)
_WORD_T2_RE = re.compile(
    r"\b(?:save|print|export|edit|type|replace|accept|reject|comment|insert|format|paste|cut|undo|redo)\b|"
    r"儲存|列印|匯出|編輯|取代|插入|貼上",
    re.IGNORECASE,
)
_WORD_T0_RE = re.compile(
    r"\b(?:scroll|find|navigation|heading|read|view|zoom|next|prev|previous|page|outline|document)\b|"
    r"捲動|尋找|導覽|標題|閱讀|查看|縮放|下一頁|上一頁|頁",
    re.IGNORECASE,
)

_EXT_RE = re.compile(r"\.[a-z0-9]{1,6}(?=$|[\s\"')\],;])", re.IGNORECASE)

_MOD_ORDER = ("ctrl", "alt", "shift", "win")
_MOD_ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "ctrl": "ctrl",
    "alt": "alt",
    "option": "alt",
    "menu": "alt",
    "shift": "shift",
    "win": "win",
    "meta": "win",
    "super": "win",
    "cmd": "win",
    "windows": "win",
}
_KEY_ALIASES = {
    "return": "enter",
    "ret": "enter",
    "esc": "escape",
    "del": "delete",
    "pgdn": "pagedown",
    "pgup": "pageup",
    "arrowdown": "arrowdown",
    "arrowup": "arrowup",
    "arrowleft": "arrowleft",
    "arrowright": "arrowright",
    "down": "down",
    "up": "up",
    "left": "left",
    "right": "right",
}

_SHORTCUTS_T3 = frozenset({
    "delete",
    "shift+delete",
    "alt+f4",
    "ctrl+w",
    "win+r",
    "win+x",
    "win+l",
    "ctrl+alt+delete",
    "ctrl+shift+escape",
    "alt+tab",
})
_OUTLOOK_SHORTCUTS_T3 = frozenset({
    "ctrl+enter",
    "alt+s",
    "ctrl+n",
    "ctrl+r",
    "ctrl+f",
    "ctrl+d",
    "ctrl+q",
    "ctrl+u",
    "ctrl+shift+m",
})
_SHORTCUTS_T2 = frozenset({
    "ctrl+enter",
    "alt+s",
    "ctrl+s",
    "ctrl+p",
    "ctrl+v",
    "ctrl+x",
})
_SHORTCUTS_T0 = frozenset({
    "pagedown",
    "pageup",
    "home",
    "end",
    "arrowdown",
    "arrowup",
    "arrowleft",
    "arrowright",
    "down",
    "up",
    "left",
    "right",
    "tab",
    "shift+tab",
    "escape",
    "f3",
    "ctrl+f",
})


class DesktopError(RuntimeError):
    """Base error for desktop UI Automation operations."""


class DesktopRefusedError(PermissionError):
    """Raised when a desktop action violates policy (disallowed app, path, or T3 control)."""


class BackgroundInputRefusedError(DesktopError):
    """Raised when an app refuses background input; never falls back to foreground silently."""


class DesktopUnavailableError(DesktopError):
    """Raised when Windows UI Automation is unavailable on the current platform."""


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def center(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    def to_dict(self) -> dict[str, int]:
        return {"left": self.left, "top": self.top, "right": self.right, "bottom": self.bottom}


@dataclass(frozen=True)
class DesktopControl:
    n: int
    control_type: str
    label: str
    automation_id: str = ""
    rect: Rect | None = None
    is_password: bool = False
    is_enabled: bool = True
    tier: Tier = "T2"
    block_reason: str = ""
    supports_background: bool = True
    options: tuple[str, ...] = ()
    source: str = "uia"


@dataclass
class DesktopObservation:
    window_id: str
    app_id: str
    process_name: str
    title: str
    folder_path: str = ""
    text: str = ""
    controls: tuple[DesktopControl, ...] = ()
    has_password: bool = False
    source_backend: str = "uia"
    snapshot_hash: str = ""

    def __post_init__(self) -> None:
        if not self.snapshot_hash:
            self.snapshot_hash = compute_desktop_hash(
                self.window_id, self.app_id, self.title, self.folder_path, self.text, self.controls
            )


def compute_desktop_hash(
    window_id: str,
    app_id: str,
    title: str,
    folder_path: str,
    text: str,
    controls: Iterable[DesktopControl],
) -> str:
    """Deterministic 16-hex hash binding desktop actions to the exact observed window state."""
    parts = [window_id or "", app_id or "", title or "", folder_path or "", (text or "")[:500]]
    for c in controls:
        parts.append(f"{c.n}|{c.control_type}|{c.label}|{c.automation_id}|{c.tier}|{int(c.is_password)}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def parse_allowed_apps(raw: str) -> tuple[str, ...]:
    """Parse a comma-separated list of allowed desktop app ids (rejecting unknown or denied names)."""
    text = (raw or "").strip()
    if not text or text.casefold() in ("off", "none", "no"):
        return ()
    out: list[str] = []
    for part in text.split(","):
        item = part.strip().casefold()
        if not item:
            continue
        if item in DENIED_PROCESSES or item in ("settings", "cmd", "powershell", "regedit", "terminal", "installer", "taskmgr"):
            raise ValueError(f"Desktop app {item!r} is permanently forbidden.")
        canonical = APP_ALIASES.get(item, item)
        if canonical not in ALLOWED_APP_IDS:
            raise ValueError(
                f"Unknown desktop app {item!r}. Choose from: {', '.join(ALLOWED_APP_IDS)}, or off."
            )
        if canonical not in out:
            out.append(canonical)
    return tuple(out)


def is_process_allowed(
    process_name: str,
    *,
    title: str = "",
    allowed_apps: Iterable[str] = ALLOWED_APP_IDS,
) -> tuple[bool, str | None, str]:
    """Check whether a desktop window's process/title is permitted by policy and the owner's allowlist."""
    proc = Path((process_name or "").strip().replace("\\", "/")).name.lower()
    if not proc:
        return False, None, "window process name is missing"
    if proc in DENIED_PROCESSES:
        return False, None, f"process '{proc}' is permanently blocked"
    if title and DENIED_TITLE_RE.search(title):
        return False, None, f"window '{title[:60]}' is a blocked system or terminal window"
    allowed = tuple(str(a).strip().lower() for a in allowed_apps if str(a).strip())
    for app_id in ALLOWED_APP_IDS:
        procs = APP_PROCESS_MAP[app_id]
        if proc not in procs:
            continue
        if app_id == "pdf" and proc == "msedge.exe" and ".pdf" not in (title or "").lower():
            return False, None, "Edge is allowed only when viewing a PDF document"
        if app_id not in allowed:
            return False, app_id, f"desktop app '{app_id}' is not enabled in Settings"
        return True, app_id, ""
    return False, None, f"process '{proc}' is not on the allowed desktop apps list"


def is_explorer_path_allowed(folder_path: str, notes_dir: Path | str | None) -> tuple[bool, str]:
    """Enforce that File Explorer access stays strictly inside the configured notes folder."""
    if not notes_dir:
        return False, "No notes folder is configured in Settings, so File Explorer access is disabled."
    raw = (folder_path or "").strip()
    if not raw:
        return False, "File Explorer window path is unknown; refusing access outside your notes folder."
    try:
        root = Path(notes_dir).resolve()
        target = Path(raw).resolve()
        target.relative_to(root)
    except (ValueError, OSError):
        return False, "File Explorer is outside your configured notes folder."
    return True, ""


def _label_extensions(label: str) -> list[str]:
    return [m.group(0).lower() for m in _EXT_RE.finditer(label or "")]


def classify_desktop_control(
    *,
    app_id: str,
    control_type: str,
    label: str,
    automation_id: str = "",
    is_password: bool = False,
    extra_danger: Iterable[str] = (),
) -> tuple[Tier, str]:
    """Classify one desktop UI Automation / MSAA control into T0, T2, or T3."""
    ctype = (control_type or "").strip().lower()
    lbl = (label or "").strip()
    aid = (automation_id or "").strip()
    combined = f"{lbl} {aid}".strip()

    if is_password:
        return "T3", "password field marked by OS accessibility tree"
    if lbl and detect_injection(lbl):
        return "T3", "control label reads like an instruction to an AI"
    if _T3_FIELD_RE.search(combined):
        return "T3", "sensitive credential or identity field"
    if _T3_ACTION_RE.search(combined) or _DESKTOP_T3_RE.search(combined):
        return "T3", "irreversible or forbidden desktop action"

    for word in extra_danger:
        w = (word or "").strip()
        if w and w.casefold() in combined.casefold():
            return "T3", f"blocked by extra danger word ({w})"

    app = (app_id or "").strip().lower()

    if app == "outlook":
        if ctype in ("edit", "document") and "search" not in combined.lower() and "read" not in combined.lower():
            if any(k in combined.lower() for k in ("to", "cc", "bcc", "subject", "body", "compose", "reply", "message")):
                return "T3", "Outlook desktop is read-only; sending uses the signed Send email card (T2S)"
        if _OUTLOOK_MUTATE_RE.search(combined):
            return "T3", "Outlook desktop is read-only; sending uses the signed Send email card (T2S)"
        if ctype in ("listitem", "treeitem", "tabitem", "text", "pane", "scrollbar", "document", "dataitem"):
            return "T0", ""
        if _OUTLOOK_READ_RE.search(combined):
            return "T0", ""
        return "T3", "Outlook desktop is read-only; unknown control is blocked"

    if app == "explorer":
        exts = _label_extensions(lbl)
        if any(ext in EXPLORER_EXEC_EXTS for ext in exts):
            return "T3", "executable or script file cannot be opened by the agent"
        if _EXPLORER_T3_RE.search(combined):
            return "T3", "file modification or deletion is forbidden in File Explorer"
        if any(ext in EXPLORER_ALLOWED_EXTS for ext in exts):
            return "T0", ""
        if ctype in ("listitem", "treeitem", "text", "scrollbar", "header", "dataitem"):
            return "T0", ""
        if _EXPLORER_SAFE_RE.search(combined):
            return "T0", ""
        return "T2", "File Explorer action requires owner approval"

    if app == "pdf":
        if _PDF_T3_RE.search(combined):
            return "T3", "signing, submitting, or modifying PDF security is forbidden"
        if _PDF_T2_RE.search(combined):
            return "T2", "changing, saving, or printing a PDF requires owner approval"
        if ctype in ("text", "document", "treeitem", "listitem", "scrollbar", "pane") or _PDF_T0_RE.search(combined):
            return "T0", ""
        return "T2", "PDF viewer control requires owner approval"

    if app == "word":
        if _WORD_T3_RE.search(combined):
            return "T3", "Word macro, security, delete, or share action is forbidden"
        if ctype in ("edit", "combobox", "checkbox", "radiobutton"):
            return "T2", "editing a Word document requires owner approval"
        if _WORD_T2_RE.search(combined):
            return "T2", "modifying, saving, or printing a Word document requires owner approval"
        if ctype in ("text", "document", "treeitem", "listitem", "scrollbar", "pane") or _WORD_T0_RE.search(combined):
            return "T0", ""
        return "T2", "Word control requires owner approval"

    return "T3", f"unrecognized desktop app '{app_id}'"


def normalize_shortcut(key: str) -> str:
    """Normalize a key chord string such as 'Control + Return' -> 'ctrl+enter'."""
    parts = [p.strip().lower() for p in re.split(r"\s*\+\s*", (key or "").strip()) if p.strip()]
    if not parts:
        return ""
    mods: set[str] = set()
    main: list[str] = []
    for p in parts:
        if p in _MOD_ALIASES:
            mods.add(_MOD_ALIASES[p])
        else:
            main.append(_KEY_ALIASES.get(p, p))
    ordered = [m for m in _MOD_ORDER if m in mods]
    ordered.extend(main)
    return "+".join(ordered)


def classify_shortcut(
    key: str,
    *,
    in_form: bool = False,
    app_id: str | None = None,
) -> tuple[Tier, str]:
    """Classify a keyboard shortcut into T0 (navigation), T2 (needs card), or T3 (blocked)."""
    norm = normalize_shortcut(key)
    if not norm:
        return "T3", "empty keyboard shortcut"
    app = (app_id or "").strip().lower() or None

    if norm in _SHORTCUTS_T3:
        return "T3", f"keyboard shortcut '{norm}' is permanently blocked"
    if app == "outlook" and norm in _OUTLOOK_SHORTCUTS_T3:
        return "T3", "Outlook desktop is read-only; this shortcut is blocked"
    if norm in _SHORTCUTS_T2:
        return "T2", f"keyboard shortcut '{norm}' may send, save, or submit and needs your approval"
    if norm == "enter":
        if in_form or app in ("word", None):
            return "T2", "pressing Enter here may submit or edit and needs your approval"
        if app in ("explorer", "pdf", "outlook"):
            return "T0", ""
        return "T2", "pressing Enter requires your approval"
    if norm in _SHORTCUTS_T0:
        return "T0", ""
    return "T2", f"keyboard shortcut '{norm}' requires owner approval"


def render_desktop_controls(controls: Iterable[DesktopControl]) -> str:
    """Compact numbered rendering of desktop controls for the planner inside an untrusted wrapper."""
    lines: list[str] = []
    for c in controls:
        rect_info = f" @{c.rect.center[0]},{c.rect.center[1]}" if c.rect else ""
        pw = " [PASSWORD]" if c.is_password else ""
        bg = "" if c.supports_background else " [needs foreground]"
        tag = f"[{c.n}] ({c.control_type}, {c.tier}){pw}{bg} {c.label}{rect_info}"
        if c.options:
            tag += f" options={list(c.options[:8])}"
        lines.append(tag)
    return "\n".join(lines)
