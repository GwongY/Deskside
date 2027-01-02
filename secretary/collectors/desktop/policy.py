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

from secretary.collectors.portal.agent_actions import BOOK_ACTION_PAT, ORDER_REASON, _T3_ACTION_RE, _T3_FIELD_RE, Tier, places_an_order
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

# Apps the owner may never add. A terminal, a code editor or a script runner could do anything on this PC; password and
# money apps hold what the agent must not touch; websites have their own, stricter reader in Agent Chrome.
_NEVER_AN_APP_RE = re.compile(
    r"\b(?:settings|control panel|control|registry|regedit|terminal|console|power ?shell|pwsh|cmd|command|bash|wsl|ubuntu|debian|"
    r"task manager|taskmgr|task scheduler|services|computer management|administrative|admin|disk|defender|security|firewall|run|"
    r"install\w*|uninstall\w*|setup|update|driver\w*|recovery|remote desktop|teamviewer|anydesk|"
    r"\w*password\w*|passkeys?|keepass\w*|lastpass|nordpass|enpass|bitwarden|dashlane|authenticator|wallet|bank\w*|\w*pay|coinbase|binance|"
    r"chrome|edge|firefox|brave|opera|vivaldi|chromium|browser|"
    r"code|visual studio|cursor|windsurf|pycharm|intellij|jupyter|python|node|java|git|script\w*)\b"
    r"|設定|控制台|終端機|命令|登錄|工作管理員|安裝|密碼|銀行|錢包|瀏覽器",
    re.IGNORECASE,
)
_APP_NAME_RE = re.compile(r"[\w][\w .+&\-]{1,39}")
CAPTION_BUTTONS = frozenset({"minimize", "minimise", "maximize", "maximise", "restore", "close", "system", "最小化", "最大化", "還原", "關閉"})

# In an app the owner added: words on a button that changes, sends or agrees to something. Always a card. Everything else
# there only opens or shows something (a chat, a playlist, a tab), like a plain link on a page.
_APP_T2_RE = re.compile(
    r"^\W*(?!\d+\W*$)(?:[a-z0-9]{1,2}|\w)\W*$|^\W*rate\W*$|"  # "Go", "OK", "Rate", or one character (a number in a table is fine)
    r"\brate\s+(?:now|us|this|it|app|the\s+app)\b|"
    r"^\W*(?:re-?order|buy\s+(?:again|tickets?|credits?|coins?|a\s+plan))\W*$|^\W*(?:購買|购买|訂購|订购)(?!紀錄|記錄|记录|歷史|历史|清單|清单)|"
    + BOOK_ACTION_PAT
    + r"|\b(?:go|done|order|checkout|donate|bid|vote|like|follow|unfollow|block|report|mute|leave|retry|restart|reboot|shut ?down|"
    r"merge|push|commit|deploy|copy|cut|paste|undo|redo|edit|switch account|log ?out|sign ?out|log ?in|sign ?in|record|"
    r"dial|ring|video call|voice call|always|got it|proceed|finish|complete|request|register|enrol+|assign|download|link|sync|back ?up|"
    r"erase|empty|discard|reject|decline|dismiss|unlock|lock|set as|make|change|manage|trial|plan|premium|pro)\b|"
    r"\b(?:send|submit|post|publish|share|upload|reply|forward|save|export|print|add|insert|import|allow|accept|agree|grant|"
    r"approve|confirm|enable|disable|turn (?:on|off)|connect|disconnect|run|start|stop|execute|create|invite|call|join|"
    r"upgrade|subscribe|update|apply|replace|rename|move|archive|clear|reset|close|quit|exit|yes|ok|continue)\b"
    r"|傳送|發送|提交|發佈|分享|上載|回覆|轉寄|儲存|匯出|列印|新增|允許|接受|同意|確認|啟用|停用|連接|執行|開始|停止|建立|邀請|升級|訂閱|更新|套用|關閉|繼續|確定|評分",
    re.IGNORECASE,
)
# The grey words inside an empty text box.
_BOX_WORDS_RE = re.compile(
    r"^\W*(?:ask|type|write|message|enter \w|search|find|say|reply to|start typing|what's on)\b"
    r"|^(?:輸入|搜尋|問|訊息|說點)", re.IGNORECASE)
# Words that only move around inside an app.
_APP_T0_RE = re.compile(
    r"^\W*(?:(?:open|show|hide|go to|view|see|new|all|my|recent|search|find|select|choose|browse|switch to)\b[\w '’\-]{0,30}|"
    r"menu|chats?|tasks?|folders?|files?|search|back|next|previous|home|history|library|model|mode|tabs?|lists?|more|options|help|"
    r"today|yesterday|recents?|expand|collapse|cancel|minimi[sz]e|maximi[sz]e|restore|"
    r"(?:ask|message|type|write|enter|search|find)\b[\w '’\-]{0,40})\W*$"
    r"|^(?:新對話|新聊天|聊天|任務|資料夾|檔案|搜尋|選單|返回|上一頁|下一頁|主頁|歷史|模型|模式|更多|選項|取消|最小化|最大化|還原)$",
    re.IGNORECASE,
)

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
    place: int = 0  # where it stands in the window's own list, when that is not n
    value: str = ""  # what stands in a text box now (an added app; never a password box)

    @property
    def index(self) -> int:
        return (self.place or self.n) - 1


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
    boxes: str = ""  # what stands in the text boxes, in full: part of the hash, so a card is only for the text it was made for
    front_ok: bool = False  # the owner named this added app: ordinary steps in it need no card; his mouse and keyboard still do

    def __post_init__(self) -> None:
        if not self.snapshot_hash:
            self.snapshot_hash = compute_desktop_hash(
                self.window_id, self.app_id, self.title, self.folder_path, self.text, self.controls, self.boxes
            )


def compute_desktop_hash(
    window_id: str,
    app_id: str,
    title: str,
    folder_path: str,
    text: str,
    controls: Iterable[DesktopControl],
    boxes: str = "",
) -> str:
    """Deterministic 16-hex hash binding desktop actions to the exact observed window state."""
    parts = [window_id or "", app_id or "", title or "", folder_path or "", (text or "")[:500], *([boxes] if boxes else [])]
    for c in controls:
        parts.append(f"{c.n}|{c.control_type}|{c.label}|{c.automation_id}|{c.tier}|{int(c.is_password)}|{int(c.is_enabled)}")
        if not c.label and c.tier == "T2":
            parts.append(str(c.rect))  # identical nameless buttons can swap places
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
            ok, why = is_app_name_allowed(canonical)
            if not ok:
                raise ValueError(f"{why} Choose from: {', '.join(ALLOWED_APP_IDS)}, the name of another app, or off.")
        if canonical not in out:
            out.append(canonical)
    return tuple(out)


def is_app_name_allowed(name: str) -> tuple[bool, str]:
    """May the owner add an app with this name to the ones the agent uses?"""
    text = " ".join((name or "").split())
    if not _APP_NAME_RE.fullmatch(text):
        return False, f"'{text[:40]}' is not an app name."
    if _NEVER_AN_APP_RE.search(text) or f"{text.casefold()}.exe" in DENIED_PROCESSES:
        return False, f"'{text}' is a kind of app I never use (settings, terminals, code editors, browsers, password and money apps)."
    return True, ""


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").casefold())


# Programs that only run somebody else's app, so their own name says nothing.
_HOSTS = frozenset({"applicationframehost.exe", "python.exe", "pythonw.exe", "java.exe", "javaw.exe", "electron.exe", "dotnet.exe"})
_BROWSERS = frozenset({"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "chromium.exe", "arc.exe",
                       "iexplore.exe", "zen.exe", "librewolf.exe", "ego.exe"})


def _title_names(title: str, app: str, *, loosely: bool) -> bool:
    """ "My App", "My App 1.2" or "Untitled - My App"; `loosely` also "My App - Untitled"."""
    said, name = " ".join((title or "").casefold().split()), re.escape(app.casefold())
    return (re.fullmatch(rf"(?:.*\s[-\u2013\u2014|]\s)?{name}(?:\s+v?[\d.]+\w*)?", said) is not None
            or loosely and re.match(rf"{name}\s*[-\u2013\u2014|:(]", said) is not None)


def _added_app_for(proc: str, title: str, allowed: Iterable[str]) -> str | None:
    """The app the owner added that this window belongs to: by its program name, or by the name in its title.

    The title is needed for an app somebody built (it may run as python.exe, or its file has another name) and for Store
    apps, which all run inside one Windows program. A browser's title is written by the website, so it never counts, and
    neither does the title of a terminal, an editor or any other program that can never be added."""
    stem = _letters(Path(proc).stem)
    for app in allowed:
        if app in ALLOWED_APP_IDS or not is_app_name_allowed(app)[0]:
            continue
        names = {_letters(app), *(_letters(w) for w in app.split() if len(w) >= 4)}
        if stem and stem in names:
            return app
        if _title_names(title, app, loosely=proc in _HOSTS) and (
                proc in _HOSTS or not _NEVER_AN_APP_RE.search(re.sub(r"[_\-]+", " ", Path(proc).stem)) and proc not in _BROWSERS):
            return app
    return None


def names_app(app_id: str, request: str) -> bool:
    """The owner's own words name this app. Chinese is written without spaces, so there a name may touch other words."""
    if not app_id.isascii():
        return app_id.casefold() in (request or "").casefold()
    return re.search(rf"(?<![a-z0-9_]){re.escape(app_id)}(?![a-z0-9_])", request or "", re.IGNORECASE) is not None


def names_label(label: str, request: str) -> bool:
    """The owner's own words name this button, folder or list entry ("choose Task", "the folder campus-agent")."""
    text = " ".join(re.sub(r"[^\w\-]+", " ", label or "").split())
    if len(text) < (3 if text.isascii() else 2) or len(text) > 60:  # a Chinese word is often two characters
        return False
    said = " ".join(re.sub(r"[^\w\-]+", " ", request or "").split())
    if re.fullmatch(r"\d+ [a-z]{2,}", text, re.IGNORECASE):  # "25 min" for "25 minutes"
        return re.search(rf"(?<![\w\-]){re.escape(text)}", said, re.IGNORECASE) is not None
    if not text.isascii():
        return text.casefold() in said.casefold()
    return re.search(rf"(?<![\w\-]){re.escape(text)}(?![\w\-])", said, re.IGNORECASE) is not None


_FENCE_RE = re.compile(r"```(?:[\w+\-]*\n)?(.+?)```", re.S)
_AFTER_COLON_RE = re.compile(
    r"(?:prompt|message|text|this|following|below|\u63d0\u793a|\u5167\u5bb9|\u8a0a\u606f)\s*[:\uff1a]\s*(.{8,})\Z", re.I | re.S)


def quotations(request: str) -> list[str]:
    """Every quotation of the request, the outer ones only: a quoted text may have quotations of its own."""
    said, found, begun, depth = request or "", [], 0, 0
    for i, c in enumerate(said):
        before, after = said[i - 1:i], said[i + 1:i + 2]
        inner = not before or before.isspace() or before in "(["
        if c in "\u201c\u300c" or c == '"' and (depth == 0 or inner and after and not after.isspace()):
            depth += 1
            begun = i + 1 if depth == 1 else begun
        elif c in "\u201d\u300d\"" and depth:
            depth -= 1
            if depth == 0 and said[begun:i].strip():
                found.append(said[begun:i].strip())
    return found


def texts_given(request: str) -> list[str]:
    """The texts the owner gave to be typed, exactly as written: a ``` block, quotations, or what follows "prompt:"."""
    return ([t.strip() for t in _FENCE_RE.findall(request or "")] or quotations(request)
            or [t.strip() for t in _AFTER_COLON_RE.findall(request or "")])


def text_to_paste(request: str) -> str:
    """The one text to paste: the longest one given. A short quotation alone is a name ("Study beats"), not a text."""
    longest = max(texts_given(request), key=len, default="")
    return longest if len(longest) >= (12 if longest in quotations(request) else 1) else ""


def owners_text(raw: str, request: str) -> str:
    """The exact text behind the planner's "owner:text". With several texts in one request it must say which one, by its
    first words ("owner:start without me"), so a box never gets the text of another one. Else ""."""
    given = texts_given(request)
    rest = " ".join(raw.partition(":")[2].split()).strip(" .\"'")
    if len(rest) < 2 or rest.casefold() in ("text", "the owner's text", "prompt", "message"):
        return text_to_paste(request) if len(given) < 2 else ""
    for text in sorted(given, key=len):  # the shortest that has it: that one is meant
        if rest.casefold()[:40] in " ".join(text.split()).casefold():
            return text
    found = re.search(r"\s+".join(map(re.escape, rest.split())), request or "", re.IGNORECASE)
    return found[0] if found else ""


def first_words(text: str, room: int = 50) -> str:
    """A text by its beginning, on one line."""
    line = " ".join((text or "").replace('"', "'").split())
    return line if len(line) <= room else line[:room].rsplit(" ", 1)[0] + " ..."


def words_about_the_task(request: str) -> str:
    """The owner's request without the text to paste: that text is content and names no button."""
    said = request or ""
    for text in {text_to_paste(request), *(t for t in texts_given(request) if len(t.split()) > 4 or len(t) > 40)} - {""}:
        said = said.replace(text, " ")
    return said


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
    added = _added_app_for(proc, title, allowed)
    if added is not None:
        return True, added, ""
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
    owner_words: str = "",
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

    if app and is_app_name_allowed(app)[0]:
        if ctype not in ("edit", "box", "document") and len(lbl) <= 120 and places_an_order(lbl, aid):
            return "T3", ORDER_REASON
        return _classify_in_added_app(ctype, lbl, owner_words)

    return "T3", f"unrecognized desktop app '{app_id}'"


def _is_the_owners_name_for_a_thing(label: str, owner_words: str) -> bool:
    """A folder or list called "order-forms": a name the owner gave that has more in it than the word itself."""
    return "-" in label.strip("- ") and names_label(label, owner_words)


def _classify_in_added_app(ctype: str, label: str, owner_words: str) -> tuple[Tier, str]:
    """An app the owner added. Opening and showing things is free. What sends, changes or agrees to something needs a card
    even when the owner named it, and so does a button without a name."""
    if not label:
        return "T2", "a button without a name needs your approval"
    if (ctype not in ("edit", "box", "document") and len(label) <= 60 and _APP_T2_RE.search(label)
            and not _APP_T0_RE.match(label) and not _is_the_owners_name_for_a_thing(label, owner_words)):
        return "T2", f"'{label[:60]}' may send or change something, so it needs your approval"
    if ctype in ("edit", "box", "listitem", "treeitem", "tabitem", "document", "scrollbar"):
        return "T0", ""
    return "T0", ""


_SEARCH_RE = re.compile(r"^\W*(?:search|find)\b|^搜尋", re.IGNORECASE)
_ONLY_OPEN_RE = r"^\W*(?:(?:please|can you|could you|hey|唔該|請)\W+)*(?:open(?: up)?|launch|start|bring up|開|打開|開啟)\s*(?:the |my )?{app}(?: app)?(?:\s*(?:for me|please|now|啦|唔該))*\W*$"


def only_opens(app: str, request: str) -> bool:
    """The owner wants the app opened and nothing else."""
    return bool(app) and re.match(_ONLY_OPEN_RE.format(app=re.escape(app)), request or "", re.IGNORECASE) is not None


def is_search_box(label: str) -> bool:
    return _SEARCH_RE.search(label or "") is not None


SENDS_RE = re.compile(r"\b(?:send|submit|post|publish)\b|傳送|發送|提交|發佈|發布", re.I)  # the button that sends what was typed


def looks_like_a_box(label: str) -> bool:
    """In a window read from its picture, an empty text box shows only the grey words that ask for text."""
    return _BOX_WORDS_RE.search(label or "") is not None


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
    controls = list(controls)
    boxes = {c.label.strip(" :*").casefold() for c in controls if c.control_type == "edit" and c.label}
    for c in controls:
        if c.control_type == "text" and c.source != "picture" and c.label.strip(" :*").casefold() in boxes:
            continue  # the words beside a box: only the box can be used, and a small model took the wrong one of the two
        rect_info = f" @{c.rect.center[0]},{c.rect.center[1]}" if c.rect else ""
        pw = " [PASSWORD]" if c.is_password else ""
        bg = "" if c.supports_background or c.source == "picture" else " [needs foreground]"
        tag = f"[{c.n}] ({c.control_type}, {c.tier}){pw}{bg} {c.label}{rect_info}"
        if c.options:
            tag += f" options={list(c.options[:8])}"
        lines.append(tag)
    return "\n".join(lines)
