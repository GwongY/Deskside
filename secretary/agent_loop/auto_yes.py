"""Which changing steps run without asking while "Talk to the AI" is on (Bosco, 28 Dec 2026: "enable ai auto approve all
basic requests"). Code decides from the button itself. Sending to people, deleting, sharing, uploading, booking, signing up,
agreeing and anything unreadable still ask; T3 stays blocked and email keeps its own approval, because neither comes here."""
from __future__ import annotations

import re
from typing import Any

from secretary.agent_loop.schemas import ChooseArgs, ClickArgs, PressKeyArgs, ScheduleArgs, TypeArgs
from secretary.collectors.desktop.policy import names_label, normalize_shortcut, words_about_the_task
from secretary.collectors.portal.agent_actions import BOOK_ACTION_PAT, _T2_FORCE_RE

ASKS_RE = re.compile(
    r"^\W*rate\W*$|\brate\s+(?:now|us|this|it|app|the\s+app)\b|"
    + BOOK_ACTION_PAT
    + r"|\b(?:send|submit|post|publish|share|reply|forward|comment|upload|attach|invite|call|dial|ring|video|e?mail|message|contact|"
    r"delete|remove|erase|discard|clear|empty|reset|replace|overwrite|trash|bin|format|uninstall|wipe|cut|"
    r"pay|buy|order|purchase|checkout|cart|donate|bid|subscribe|unsubscribe|upgrade|trial|plan|premium|pro|"
    r"agree|accept|allow|grant|approve|confirm|authori[sz]e|consent|yes|ok|okay|go|proceed|continue|"
    r"reserve|register|enrol+|apply(?!\s+filters?\b)|join|follow|unfollow|like|vote|report|block|sign|log ?(?:in|out)|leave|decline|reject|"
    r"transfer|merge|push|deploy|commit|restart|reboot|shut ?down|public|everyone|assign|request|connect|link|import)\b"
    r"|傳送|發送|發出|寄出|提交|發佈|發布|分享|回覆|轉寄|留言|上載|上傳|附加|邀請|致電|通話|刪|移除|清除|清空|重設|取代|覆寫|捨棄"
    r"|付款|購買|訂購|結帳|捐|訂閱|升級|同意|接受|允許|批准|確認|確定|授權|繼續|預約|預訂|登記|註冊|報名|申請|加入|追蹤|讚好|投票|舉報|封鎖"
    r"|簽|登入|登出|離開|拒絕|轉賬|合併|重新啟動|關機|公開|評分", re.I)
BASIC_RE = re.compile(
    r"\b(?:save|add|new|create|edit|rename|copy|paste|undo|redo|play|pause|resume|stop|start|record|turn (?:on|off)|enable|disable|"
    r"download|export|print|move|archive|update|set|change|manage|done|finish|complete|close|sync|mute|unmute|dismiss|"
    r"increase|decrease|zoom|pin|unpin|star|mark)\b"
    r"|儲存|新增|建立|編輯|重新命名|複製|貼上|復原|播放|暫停|停止|開始|錄|開啟|關閉|啟用|停用|下載|匯出|列印|移動|封存|更新|完成|同步|靜音", re.I)

# Only the two words "new/create/compose" + "post/message/mail": it opens an empty form. "Post" or "Create post and share" still ask.
_BLANK_ONE_RE = re.compile(r"\W*(?:new|create|compose)(?: an?)? (?:post|message|e?mail)\W*", re.I)


def _opens_a_blank_one(label: str, obs: Any, session: Any) -> bool:
    """In some apps "Create post" is what publishes, so it runs by itself only while nothing is written anywhere in the window."""
    if not _BLANK_ONE_RE.fullmatch(" ".join((label or "").split())):
        return False
    written = [c for c in getattr(obs, "controls", ()) or () if getattr(c, "control_type", "") in ("edit", "box", "combobox", "document")
               and str(getattr(c, "value", "") or "").strip()]
    return not (written or str(getattr(obs, "boxes", "") or "").strip() or getattr(session, "desktop_typed", None))


def _button_ok(label: str, request: str, *, website: bool) -> bool:
    text = " ".join((label or "").split())
    if len(re.sub(r"[\W\d_]+", "", text)) < 2 or ASKS_RE.search(text):
        return False
    if website and _T2_FORCE_RE.search(text) and not re.fullmatch(r"\W*(?:save|儲存)\b[\w ]{0,20}\W*", text, re.I):
        return False  # "Add" on a school's website can enrol
    return bool(BASIC_RE.search(text)) or names_label(text, words_about_the_task(request))


def basic_step(args: Any, session: Any, request: str, *, cursor_ok: bool = False) -> bool:
    """May this step, which would need a card, run at once? `cursor_ok`: the owner allowed their own mouse in Settings."""
    if getattr(args, "allow_foreground", False) and not cursor_ok:
        return False
    if isinstance(args, ScheduleArgs):
        return args.kind == "watch"  # it only reads
    if isinstance(args, PressKeyArgs):
        return normalize_shortcut(args.key) == "ctrl+s"
    if not isinstance(args, (ClickArgs, TypeArgs, ChooseArgs)):
        return False
    on_desktop = args.target == "desktop"
    obs = getattr(session, "last_desktop_obs" if on_desktop else "last_browser_obs", None)
    ctrl = next((c for c in getattr(obs, "controls", ()) or () if c.n == args.n), None)
    if ctrl is None or (on_desktop and not getattr(obs, "front_ok", False)):
        return False
    if isinstance(args, TypeArgs):
        return not args.text.startswith("vault:")  # it only stands in the box; what sends it asks, and shows it
    if isinstance(args, ChooseArgs):
        return not ASKS_RE.search(f"{args.option} {ctrl.label}")
    if on_desktop and isinstance(args, ClickArgs) and _opens_a_blank_one(ctrl.label, obs, session):
        return True
    return _button_ok(ctrl.label, request, website=not on_desktop)


def basic_action(action_type: str, arguments: dict[str, Any]) -> bool:
    """The same for a change the chat itself makes: only what stays on this PC and loses nothing."""
    if action_type == "pc_change":
        return arguments.get("action") in ("new_folder", "rename", "move", "copy")
    if action_type == "calendar_change":
        return arguments.get("action") in ("add", "move")
    if action_type == "change_setting":
        key, new = arguments.get("setting_key"), arguments.get("new_value")
        if key == "desktop_control_enabled":
            return new is True
        if key == "desktop_allowed_apps":  # one more ordinary app; the list itself refuses the others
            was = {a.strip() for a in str(arguments.get("old_value") or "").split(",") if a.strip()}
            return was <= {a.strip() for a in str(new or "").split(",")}
        return False
    return action_type in ("export_calendar", "export_study_plan")


def is_on(settings: Any, via: str) -> bool:
    """Only for the owner at this PC with the one switch on."""
    return bool(getattr(settings, "voice_enabled", False)) and via == "chat"
