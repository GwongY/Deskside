"""What the chat says about a school site: page findings, sign-in cards, step cards and their replies."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from secretary.chat.routing import _COURSE_LINE_RE, _GOAL_STOP, _NOTE_URL_RE, _RECOMMEND_RE, _WRITE_GOAL_RE
from secretary.safety.allowlist import read_url

def _page_end_summary(title: str, text: str, goal: str) -> dict[str, Any]:
    """The page a run ended on, read by code: its title and the subjects listed on it (code and name), the ones
    that share words with the goal first. Nothing here is pressed, and no model picks anything."""
    words = {w for w in re.findall(r"[a-z]{2,}", (goal or "").lower()) if w not in _GOAL_STOP}
    if "ai" in re.findall(r"\b[a-z]+\b", (goal or "").lower()):
        words |= {"artificial", "intelligence"}
    seen: dict[str, str] = {}
    for m in _COURSE_LINE_RE.finditer(text or ""):
        code = m.group(1).replace(" ", "")
        if code not in seen:
            seen[code] = " ".join(m.group(2).split())[:70]
    courses = []
    for code, name in seen.items():
        low = name.lower()
        score = sum(1 for w in words if re.search(rf"\b{re.escape(w)}", low))
        courses.append({"code": code, "name": name, "match": score})
    courses.sort(key=lambda c: -c["match"])
    return {"title": " ".join((title or "").split())[:80], "courses": courses[:8],
            "recommend": bool(_RECOMMEND_RE.search(goal or "")), "words": sorted(words)[:6]}


def _page_end_lines(end: dict[str, Any], *, zh: bool) -> list[str]:
    title = end.get("title") or ("呢頁" if zh else "this page")
    courses = end.get("courses") or []
    matched = [c for c in courses if c.get("match")]
    lines: list[str] = []
    if end.get("recommend") and matched:
        lines.append((f"喺「{title}」同你講嘅（{', '.join(end.get('words') or [])}）最夾嘅科目：" if zh else
                      f"On \"{title}\", these subjects match what you asked for ({', '.join(end.get('words') or [])}):"))
        lines += [f"- {c['code']} {c['name']}" for c in matched[:5]]
        lines.append("我只係用字眼配對，揀之前睇吓科目內容。加入購物車要你批准張卡。" if zh else
                     "I matched them by their names only, so check each subject's details before you choose. "
                     "Adding one to your cart waits for your OK on a card.")
    elif courses:
        lines.append((f"「{title}」列出嘅科目：" if zh else f"Subjects listed on \"{title}\":"))
        lines += [f"- {c['code']} {c['name']}" for c in courses[:6]]
        if end.get("recommend"):
            lines.append("冇一科個名同你講嘅字眼夾，所以我冇推薦。" if zh else
                         "None of their names match what you asked for, so I am not recommending one.")
    else:
        lines.append((f"我停喺「{title}」，嗰度冇科目清單。打開 Subject Search（選科搜尋）頁，再叫我喺嗰頁搵。" if zh else
                      f"I stopped on \"{title}\" and found no list of subjects there. Open the subject search page in "
                      "eStudent and ask me again on that page.") if end.get("recommend") else
                     (f"我停喺「{title}」。" if zh else f"I stopped on \"{title}\"."))
    return lines


# timetable-like columns, in the order a student reads a class: what, which session, when, where
_COL_ORDER = (
    ("code", re.compile(r"subject\s*code|course\s*code|\bcode\b|subject|course", re.I)),
    ("kind", re.compile(r"class|component|activity|type|session|group|section", re.I)),
    ("day", re.compile(r"\bday\b|weekday|date", re.I)),
    ("time", re.compile(r"time|start|end|period|hours?", re.I)),
    ("venue", re.compile(r"venue|room|location|place|classroom", re.I)),
    ("title", re.compile(r"title|name|description", re.I)),
)
_HEADER_WORD_RE = re.compile(r"^(?:subject(?:\s*code)?|course(?:\s*code)?|code|title|class|component|activity|type|"
                             r"session|group|section|day|date|time|start|end|venue|room|location|lecturer|teacher|"
                             r"instructor|week|remarks?)$", re.I)


def _table_preview(rows: list[Any]) -> list[str]:
    """Short lines for a read table, written by code: repeated header rows dropped, a subject code carried down to
    its later sessions, and the columns a student reads first (code, class, day, time, venue) kept."""
    out: list[str] = []
    dict_rows = [r for r in rows if isinstance(r, dict)]
    if not dict_rows:
        for row in rows:
            cells = [str(c)[:40] for c in list(row)[:5] if str(c).strip()]
            if cells:
                out.append(" | ".join(cells))
        return out
    keys: list[str] = []
    for r in dict_rows:  # every column any row has (a header row may name fewer)
        keys += [k for k in r if k not in keys]
    picked: list[str] = []
    time_key = None
    clock = re.compile(r"\b\d{1,2}[:.]\d{2}\b")
    for name, rx in _COL_ORDER:
        cands = [k for k in keys if rx.search(str(k)) and k not in picked]
        if name == "time" and len(cands) > 1:
            # "Period" (a number) and "Time" (08:30-10:20) may both be there: take the one holding clock times
            cands.sort(key=lambda k: -sum(1 for r in dict_rows if clock.search(str(r.get(k, "")))))
        if cands:
            picked.append(cands[0])
            if name == "time":
                time_key = cands[0]
    if len(picked) < 2:
        picked = keys[:5]
    carry: dict[str, str] = {}
    for row in dict_rows:
        vals = [str(v).strip() for v in row.values() if str(v).strip()]
        if not vals:
            continue
        if sum(1 for v in vals if _HEADER_WORD_RE.match(v) or v in row) * 2 >= len(vals) \
                and not any(ch.isdigit() for v in vals for ch in v):
            continue  # a second header row, not a class
        cells = []
        for k in picked[:5]:
            v = " ".join(str(row.get(k, "")).split())[:40]
            if not v and k == picked[0] and carry.get(k):
                v = carry[k]  # a later session of the same subject: the page leaves its code blank
            if k == time_key and re.fullmatch(r"\d{1,2}", v):
                v = f"period {v}"  # the page gives a period number, not a clock time
            if v:
                carry[k] = v
                cells.append(v)
        if cells:
            line = " | ".join(cells)
            if not out or out[-1] != line:
                out.append(line)
    return out


def _portal_findings(extracted: dict[str, Any], *, zh: bool) -> str:
    """What the browser agent read, written by code from the page data (never the model's words)."""
    lines: list[str] = []
    if extracted.get("page_end"):
        return "\n".join(_page_end_lines(extracted["page_end"], zh=zh))
    gpa = extracted.get("gpa_credits") or {}
    if gpa:
        bits = []
        for key, en, hk in (("cgpa", "Cumulative GPA", "累積 GPA"), ("gpa", "GPA", "GPA"),
                            ("credits_earned", "Credits earned", "已修學分"),
                            ("credits_required", "Credits required", "所需學分")):
            if gpa.get(key) is not None:
                bits.append(f"{hk if zh else en}: {gpa[key]}")
        if bits:
            lines.append("- " + " | ".join(bits))
        grades = gpa.get("grades") or []
        if grades:
            lines.append(("- 成績：" if zh else "- Grades: ") + str(len(grades)) + (" 科" if zh else " subjects"))
    secs = extracted.get("course_sections") or []
    seen: list[tuple[str, str]] = []
    for sec in secs:
        key = (str(sec.get("course_code", "")), str(sec.get("section", "")))
        if key in seen:
            continue
        seen.append(key)
        if len(seen) > 12:
            lines.append("- ...")
            break
        lines.append(f"- {key[0]} {key[1]} {sec.get('day', '')} {sec.get('start_hhmm', '')}-{sec.get('end_hhmm', '')}"
                     f" {sec.get('venue', '')}".rstrip())
    rows = extracted.get("table_rows") or []
    if rows and not secs and not gpa:
        shown = _table_preview(rows)
        lines.append(f"- 讀到 {len(rows)} 行表格資料：" if zh else f"- Read {len(rows)} table rows:")
        lines += ["  " + ln for ln in shown[:10]]  # the page's own cells, shortened; the full table stays in the tab
        if len(shown) > 10:
            lines.append("  ...")
    if not lines:
        return ""
    return ("讀到：\n" if zh else "What I read:\n") + "\n".join(lines)


BROWSER_STEP_TTL_S = 15 * 60


@dataclass
class PendingBrowserStep:
    id: str
    approval: Any  # ApprovalRequest
    goal: str
    allowed_hosts: tuple[str, ...]
    zh: bool
    created: datetime
    approved: tuple[Any, ...] = ()  # the earlier steps of this request that were approved and pressed


SIGNIN_TTL_S = 15 * 60
AGENT_QUESTION_TTL_S = 15 * 60  # an agent-loop question takes the owner's next message only for this long
_NO_FILL_TYPES = frozenset({"password", "file", "hidden", "submit", "button", "image", "reset"})


def _form_words(text: str) -> str:
    return " ".join(re.sub(r"[_\-:*]+", " ", (text or "").casefold()).split())


def _match_form_control(controls: Any, key: str) -> Any:
    """The one form box that a field key names, by its label or name: an exact match first, then a box whose
    label holds the key's words. None when no box or more than one box fits (the owner fills it)."""
    want = _form_words(key)
    if not want:
        return None
    boxes = [c for c in controls if c.kind in ("input", "select")]
    exact = [c for c in boxes if want in (_form_words(c.label), _form_words(c.name))]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    loose = [c for c in boxes if want in _form_words(c.label) or (c.name and want in _form_words(c.name))]
    return loose[0] if len(loose) == 1 else None


@dataclass
class PendingSignIn:
    """A site that needs the owner to sign in by hand before the agent can carry on (login stays T3)."""
    id: str
    site_name: str
    start_url: str                 # the site's own page, opened when no sign-in tab is left
    signin_url: str | None         # the sign-in page the agent was sent to, if known
    site_hosts: tuple[str, ...]
    signin_hosts: tuple[str, ...]
    goal: str | None               # the task to carry on after the hand-back (None: only sign in)
    target_url: str | None
    zh: bool
    created: datetime
    kind: str = "sign_in"          # "browser": connection failed; "your_step": owner-only T3 step
    step: str = ""                 # what the owner's step is, in fixed words (your_step only)


def signin_card(p: PendingSignIn, *, note: str = "") -> dict[str, Any]:
    """The sign-in card (dashboard) and its words (Discord). Buttons: open the page, I've signed in, cancel."""
    zh = p.zh
    if p.kind == "browser":
        return {"id": p.id, "site": p.site_name, "kind": p.kind, "message": note or signin_text(p),
                "goal": p.goal or "", "expires_in_min": SIGNIN_TTL_S // 60,
                "open_label": "打開 Agent Chrome" if zh else "Open Agent Chrome",
                "done_label": "再試" if zh else "Retry", "cancel_label": "取消" if zh else "Cancel",
                "done_text": "搞掂" if zh else "done", "cancel_text": "取消" if zh else "cancel"}
    if p.kind == "your_step":
        msg = (f"呢一步要你自己做：{p.step}（{p.site_name}）。我唔會代你做（T3）。撳「打開頁面」，想做就自己做，"
               "然後撳「我做完」或者回覆「搞掂」。" if zh else
               f"This step is yours: {p.step} on {p.site_name}. I never do it for you (T3). Press \"Open the page\", "
               "do it yourself if you want to, then press \"I've done it\" or reply \"done\".")
        return {"id": p.id, "site": p.site_name, "kind": p.kind, "message": (note + "\n" + msg).strip() if note else msg,
                "goal": p.goal or "", "expires_in_min": SIGNIN_TTL_S // 60,
                "open_label": "打開頁面" if zh else "Open the page", "done_label": "我做完" if zh else "I've done it",
                "cancel_label": "唔做" if zh else "Not now", "done_text": "搞掂" if zh else "done",
                "cancel_text": "取消" if zh else "cancel"}
    if zh:
        msg = (f"{p.site_name} 要你自己登入（我唔會打密碼或者驗證碼）。撳「打開登入頁」，喺 Agent Chrome 登入，"
               "然後撳「我登入咗」或者回覆「登入咗」，我會檢查再繼續。")
    else:
        msg = (f"{p.site_name} needs you to sign in yourself (I never type passwords or codes). Press "
               "\"Open sign-in page\", sign in in Agent Chrome, then press \"I've signed in\" or reply \"done\". "
               "I check it before I carry on.")
    return {"id": p.id, "site": p.site_name, "kind": p.kind, "message": (note + "\n" + msg).strip() if note else msg,
            "goal": p.goal or "", "expires_in_min": SIGNIN_TTL_S // 60,
            "open_label": "打開登入頁" if zh else "Open sign-in page",
            "done_label": "我登入咗" if zh else "I've signed in", "cancel_label": "取消" if zh else "Cancel",
            "done_text": "登入咗" if zh else "I've signed in", "cancel_text": "取消登入" if zh else "cancel sign in"}


_AUTH_BLOCK_RE = re.compile(r"authentication|sign[\s-]*in|log[\s-]*in|login|password|credential|identity|登入",
                            re.IGNORECASE)
_T3_STEP_WORDS = (("confirm", "confirming the registration", "確認登記"), ("pay", "the payment", "付款"),
                  ("drop", "dropping the course", "退修"), ("withdraw", "the withdrawal", "退出"),
                  ("submit", "the final submit", "最後提交"))


def _t3_step_words(reason: str, *, zh: bool) -> str:
    """Fixed words for the owner's step, picked by code from the block reason (never page text)."""
    low = (reason or "").lower()
    for key, en, zh_w in _T3_STEP_WORDS:
        if key in low:
            return zh_w if zh else en.capitalize()
    return "呢個受保護步驟" if zh else "This protected step"


def signin_text(p: PendingSignIn) -> str:
    """The same hand-off in words, for Discord (no buttons there): open, sign in by hand, reply done."""
    if p.kind == "browser":
        return (f"連唔到 Agent Chrome。要我打開 {p.site_name} 嗎？回覆「好」，準備好就講「搞掂」再試。"
                if p.zh else f"I couldn't connect to Agent Chrome. Open {p.site_name} in it? "
                'Reply "yes" to open it, then "done" when ready to retry.')
    if p.kind == "your_step":
        return (f"呢一步要你自己做：{p.step}。回覆「開登入頁」我會喺 Agent Chrome 打開嗰頁，你做完回覆「搞掂」。" if p.zh else
                f"This step is yours: {p.step}. Reply \"open sign in\" and I bring that page up in Agent Chrome on "
                "your PC; do it yourself, then reply \"done\".")
    if p.zh:
        return (f"{p.site_name} 要你自己登入。回覆「開登入頁」我會喺你部電腦嘅 Agent Chrome 打開登入頁；"
                "你自己登入，然後回覆「登入咗」。回覆「取消登入」就唔做。")
    return (f"{p.site_name} needs you to sign in yourself. Reply \"open sign in\" and I bring the sign-in page up in "
            "Agent Chrome on your PC; sign in there by hand, then reply \"done\". Reply \"cancel sign in\" to stop.")


def browser_step_arguments(approval: Any) -> dict[str, Any]:
    """The exact call the owner approves; the signed card carries these and they are compared again."""
    return {
        "url": approval.url,
        "snapshot_hash": approval.snapshot_hash,
        "action_kind": approval.action_kind,
        "control_n": approval.control_n,
        "control_kind": approval.control_kind,
        "control_label": approval.control_label,
        "value": approval.value,
        "point": list(approval.point) if approval.point else None,
        "occurrence": approval.occurrence,
    }


def browser_step_offer(step: PendingBrowserStep) -> dict[str, Any]:
    from secretary.agent_loop.site_goal import step_words

    a = step.approval
    what = f"{step_words(a)} on {read_url(a.url)[1]}"
    why = f" ({a.reason})" if a.reason else ""
    return {
        "action_type": "browser_step",
        "target": step.id,
        "arguments": browser_step_arguments(a),
        "diff_summary": f"{what}{why}. Only this one step; the page and the element are checked again first.",
        "question": ("要唔要我喺你個 Agent Chrome 做呢一步？" if step.zh else
                     "Should I do this one step in your Agent Chrome?"),
        "approve_label": "做呢一步" if step.zh else "Do this step",
        "cancel_label": "唔好" if step.zh else "Not now",
    }


def _portal_reply(res: Any, *, zh: bool, card: bool) -> str:
    """The chat answer for a browser run, built by code from what happened and what was read."""
    steps_n = len(res.steps)
    found = _portal_findings(res.extracted, zh=zh)
    note = _portal_model_note(res.answer, res.suspicious)
    if res.status == "done":
        head = f"已完成（{steps_n} 步）。" if zh else f"Done ({steps_n} steps)."
        if "read_finished" in (res.reason or ""):
            head = "讀完咗頁面資料。" if zh else "I read the page data."
        if res.reason == "pressed":  # the answer itself says what was pressed and what the page then showed
            head = ""
        return "\n".join(x for x in (head, found, note) if x)
    if res.status == "unverified":
        head = (f"我搵到答案，但證明唔到，請自己核對（{steps_n} 步）。" if zh else
                f"I have an answer, but I could not prove it from the pages, so check it yourself ({steps_n} steps).")
        seen = (("未核實讀數：" if zh else "Unverified reading: ") + note) if note else ""
        return "\n".join(x for x in (head, seen, found) if x)
    if res.status == "needs_approval":
        req = res.approval_request
        what = ((f"「{req.control_label}」（{req.action_kind}）" if zh else f"'{req.control_label}' ({req.action_kind})")
                if req is not None else "")
        if card:
            head = (f"已停低等你決定（T2，第 {steps_n} 步）：{what} {res.reason}。睇吓張卡，批准咗我先會做呢一步。"
                    if zh else
                    f"Paused for your OK (T2, step {steps_n}): {what} {res.reason}. "
                    "Check the card: I do this one step only if you approve it.")
        else:
            head = (f"已停低等你決定（T2，第 {steps_n} 步）：{what} {res.reason}。個分頁仲開住喺嗰一步，你可以自己撳。"
                    if zh else
                    f"Paused for your OK (T2, step {steps_n}): {what} {res.reason}. "
                    "The tab is still open at that step, so you can press it yourself.")
        return "\n".join(x for x in (head, found) if x)
    if res.status == "signed_out":
        return ("呢個網站要你先登入（登入屬於 T3，我唔會代你打密碼）。我停喺登入頁等你。"
                if zh else
                "You need to sign in first (login is T3, so I never type it). I paused at the sign-in page.")
    if res.status == "blocked":
        return f"已攔截 T3／受保護操作：{res.reason}" if zh else f"Blocked a protected/T3 action: {res.reason}"
    if res.reason == "cancelled":
        return "\n".join(x for x in ("已按你要求停止。" if zh else "Stopped as you asked.", found) if x)
    why = {"stuck": ("我搵唔到下一步" if zh else "I could not find the next step"),
           "max_steps": ("步數用晒" if zh else "I used up the steps for one run"),
           "error": ("頁面出錯" if zh else "the page gave an error")}.get(res.status, res.status)
    tail = (f"未完成（{why}，{steps_n} 步）。" if zh else f"Did not finish ({why}, {steps_n} steps).")
    return "\n".join(x for x in (tail, found, _portal_help_line(res.reason, zh=zh)) if x)


def _finish_read(res: Any, goal: str) -> Any:
    """A read goal ("show my timetable") whose page data was read is finished, even if the agent then found
    nothing more to press: the table is the answer. A goal that changes something is never finished this way."""
    read = set(res.extracted or {}) - {"page_end"}  # the last page's title alone is not page data
    if res.status in ("stuck", "max_steps", "error") and read and not _WRITE_GOAL_RE.search(goal or ""):
        res.status = "done"
        res.reason = (res.reason + "; " if res.reason else "") + "read_finished"
    return res


def _portal_help_line(reason: str, *, zh: bool) -> str:
    """A plain line for why the browser agent could not go further (never an exception name alone)."""
    r = reason or ""
    if "vision_off" in r:
        return ("睇畫面嘅助手（vision model）未開，所以我只可以讀頁面文字。喺 Settings → Model → Screen-reading helper 開佢再試。"
                if zh else
                "The screen-reading helper (vision model) is off, so I could only use the page's text. Start it in "
                "Settings → Model → Screen-reading helper, then ask again.")
    if "injection" in r:
        return ("嗰頁有啲字扮指令叫 AI 做嘢，所以我停咗，冇跟佢做。" if zh else
                "A page there held text that tries to give orders to an AI, so I stopped and did not follow it.")
    return ""


def _portal_model_note(answer: str, suspicious: int) -> str:
    """The model's own summary, only when nothing about it looked odd, with links removed."""
    if suspicious or not answer:
        return ""
    return _NOTE_URL_RE.sub("", answer).strip()[:600]
