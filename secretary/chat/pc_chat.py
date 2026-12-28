"""Basic commands on this PC, in everyday words: "what's eating my disk", "搵返我份CV", "run ipconfig".

The local model reads only the owner's own message and picks one action from a fixed list; code does it. Looking happens at
once. A change (new folder, rename, move, copy, close a program) is a signed card. Names of files are never written to the
model by this module, and nothing here is said on Discord."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from secretary import undo
from secretary.chat.agui_stream import IntentExecutionResult
from secretary.llm.client import every_field
from secretary.pc import change, look, places, typed
from secretary.store import repo

Place = Literal["none", "desktop", "downloads", "documents", "pictures", "videos", "music", "home", "named"]
_ACTIONS: tuple[tuple[str, str], ...] = (
    ("disk_space", "how much free space the drives have"),
    ("big_files", "the largest files, what takes up the most space, on the PC or in one folder"),
    ("find", "find or look for a file or folder, by name, kind or date"),
    ("list", "show what is in a folder, or its newest files"),
    ("open", "open a file or folder"),
    ("programs", "what is running, what uses the memory, why the PC is slow"),
    ("pc_info", "about the PC: Windows version, processor, memory, battery, how long it has been on"),
    ("network", "is it online, its network address"),
    ("run_command", "they typed a command to run, such as ipconfig or ping example.com"),
    ("new_folder", "make a new folder that does not exist yet"),
    ("rename", "rename a file or folder"),
    ("move", "move a file or folder into another folder"),
    ("copy", "copy a file into another folder"),
    ("close_program", "close a program that is running"),
    ("delete", "delete or remove a file or folder"),
    ("other", "anything else, such as installing, shutting down or changing Windows settings"),
)


class PcAsk(BaseModel):
    model_config = ConfigDict(json_schema_extra=every_field)

    action_number: int = Field(ge=1, le=len(_ACTIONS))
    number: int | None = None
    name: str | None = None
    other_names: list[str] = Field(default_factory=list, max_length=3)
    kind: Literal["any", "folder", "document", "pdf", "photo", "video", "music", "spreadsheet", "slides", "zip"] = "any"
    days: int | None = None
    place: Place = "none"
    place_name: str | None = None
    to_place: Place = "none"
    to_place_name: str | None = None
    new_name: str | None = None
    command: str | None = None


_SYSTEM = (
    "The owner asks for something on their own PC. Choose one action from the numbered list and fill in the form as JSON.\n"
    "number: when they point at an entry of the list shown before (\"open number 2\", \"the third one\"), else null.\n"
    "name: the file, folder or program they mean, in their own words without 'file' or 'folder', else null.\n"
    "other_names: only to find or open something: up to 3 other names the file may have (for 'my CV': resume, curriculum vitae).\n"
    "kind: the kind of file they want, else any. days: only when they say how new: today is 1, yesterday 2, this week 7, "
    "this month 31.\n"
    "place: where it is now, or where to look: none when they do not say, named for any other folder or a drive, with its name in place_name.\n"
    "to_place and to_place_name: where it should go, the same way. For a new folder: where to make it.\n"
    "new_name: the new name of a renamed file, or the name of the new folder.\n"
    "command: the exact command they typed, only for the action that runs one.\n"
    "Examples:\n"
    "'why is my laptop so slow' -> programs. 'C drive nearly full, what is eating it' -> big_files.\n"
    "'搵返我份CV' -> find, name CV, other_names [\"resume\", \"curriculum vitae\"]. 'photos from yesterday' -> find, kind photo, days 2.\n"
    "'open my downloads' / '開我個下載資料夾' -> open, place downloads. '熄咗 Chrome' / 'quit Chrome' -> close_program, name Chrome.\n"
    "'largest files in documents' -> big_files, place documents. 'run ipconfig' -> run_command, command ipconfig.\n"
    "'latest pdf in downloads' -> find, kind pdf, place downloads.\n"
    "'put budget.xlsx in documents' -> move, name budget.xlsx, to_place documents. "
    "'call the draft Final essay' -> rename, name draft, new_name Final essay.\n"
)


@dataclass
class Memory:
    """What the last answer showed, so "open number 2" and a bare "2" have something to point at."""

    at: datetime | None = None
    shown: list[Path] = field(default_factory=list)
    ask: PcAsk | None = None  # the request that waits for a number
    text: str = ""            # and his words for it

    def fresh(self, now: datetime) -> bool:
        return self.at is not None and bool(self.shown) and now - self.at < timedelta(minutes=10)


_NUMBER_ONLY = re.compile(r"\W*(?:number|no\.?|open|the|第|開)?\s*#?\s*(\d{1,2})\s*(?:個|份|號)?\W*", re.I)


def picks_number(text: str, memory: Memory, now: datetime) -> int | None:
    """A message that is only a number, just after a numbered list from here."""
    m = _NUMBER_ONLY.fullmatch(text or "") if memory.fresh(now) else None
    return int(m.group(1)) if m and 0 < int(m.group(1)) <= len(memory.shown) else None


def understand(llm: Any, text: str) -> PcAsk:
    listed = "\n".join(f"{n}. {what}" for n, (_key, what) in enumerate(_ACTIONS, 1))
    return llm.complete_json(system=_SYSTEM, user=f"Actions:\n{listed}\n\nThe owner's message: {text[:400]}", schema=PcAsk,
                             step="pc_command", private=True, max_tokens=220)


def _said(value: str | None, text: str) -> str:
    """The value, if every word of it stands in the owner's message."""
    words = look._fold(value or "").split()
    body = look._fold(text)
    return " ".join((value or "").split()) if words and all(w in body for w in words) else ""


def _result(text: str, offer: dict[str, Any] | None = None) -> IntentExecutionResult:
    return IntentExecutionResult(summary_text=text, card_tool_name="render_status_pill",
                                 card_payload={"action": "pc", "message": text}, offer=offer)


ON_PC_ONLY = ("I only look through your PC in the app on the PC itself, so file names never go to Discord.",
              "睇你部電腦嘅嘢只可以喺電腦個 app 度做，咁檔案名就唔會傳去 Discord。")


def size(n: int) -> str:
    for unit, step in (("TB", 1 << 40), ("GB", 1 << 30), ("MB", 1 << 20)):
        if n >= step:
            return f"{n / step:.1f} {unit}"
    return f"{max(1, n // 1024)} KB" if n else "0 KB"


def _where(path: Path) -> str:
    """The folder in a few words: "Downloads", "Documents\\Tax"."""
    folder = path.parent
    try:
        inside = folder.relative_to(places.home())
        return str(inside) if inside.parts else "Home"
    except ValueError:
        return str(folder)


def _rows(found: list[look.Found], zh: bool, *, where: bool = True) -> str:
    out = []
    for n, f in enumerate(found, 1):
        bits = [_where(f.path)] if where else []
        bits.append(("資料夾" if zh else "folder") if f.is_dir else size(f.size))
        bits.append(f"{f.changed.day}/{f.changed.month}/{f.changed.year}" if zh else f"{f.changed.day} {f.changed:%b %Y}")
        if f.cloud:
            bits.append("喺雲端" if zh else "in the cloud")
        out.append(f"{n}. {f.path.name} ({', '.join(bits)})")
    return "\n".join(out)


class _Say(Exception):
    """An answer that ends the request early."""


def _folder(place: str, name: str | None, text: str, zh: bool) -> Path | None:
    if place == "none":
        return None
    if place != "named":
        path = places.known(place)
        if path is None or not path.is_dir():
            raise _Say(f"我搵唔到你嘅 {place} 資料夾。" if zh else f"I can't find your {place} folder.")
        return path
    said = _said(name, text)
    drive = re.fullmatch(r"([A-Za-z])(?::?\\?| drive)", said)
    if drive:
        path = next((d for d in places.drives() if str(d)[0].casefold() == drive[1].casefold()), None)
        if path is not None:
            return path
    if (path := _typed_path(said)) is not None and path.is_dir():
        return path
    found, _ = look.find([said], kind="folder", limit=5) if said else ([], False)
    exact = [f for f in found if look.is_exact(f, said)] or found
    if not exact:
        raise _Say(f"我搵唔到叫「{said or name or ''}」嘅資料夾。" if zh else f"I can't find a folder called \"{said or name or ''}\".")
    if len(exact) > 1:
        raise _Say((f"有幾個資料夾都似「{said}」。請打晒成個位置，例如：" if zh else
                    f"More than one folder fits \"{said}\". Please type its full place, for example:") + f"\n{exact[0].path}")
    return exact[0].path


def _typed_path(said: str) -> Path | None:
    """A full path the owner typed."""
    path = Path(said) if said else None
    return path if path is not None and path.is_absolute() and path.exists() and not places.is_private(path) else None


def _one(ask: PcAsk, action: str, text: str, memory: Memory, now: datetime, zh: bool) -> Path:
    """The one file or folder a request is about, or a numbered list to choose from."""
    if ask.number and memory.fresh(now) and 0 < ask.number <= len(memory.shown):
        return memory.shown[ask.number - 1]
    folder = _folder(ask.place, ask.place_name, text, zh)
    name = _said(ask.name, text)
    if not name:
        if action == "open" and folder is not None and ask.kind in ("any", "folder"):
            return folder
        if not (action == "open" and ask.kind not in ("any", "folder")):
            raise _Say("你講緊邊個檔案？講個名俾我聽。" if zh else "Which file do you mean? Tell me its name.")
    if (path := _typed_path(name)) is not None:
        return path
    found, early = look.find([name, *(ask.other_names if action == "open" else [])], kind=ask.kind, folder=folder,
                             newer=_newer(ask, now))
    exact = [f for f in found if name and look.is_exact(f, name)]
    if len(exact) == 1 or len(found) == 1:
        return (exact or found)[0].path
    if not found:
        raise _Say(_nothing(name, early, zh, app=action == "open"))
    memory.at, memory.shown, memory.ask, memory.text = now, [f.path for f in found], ask, text
    raise _Say(("係邊個？講個號碼就得：\n" if zh else "Which one? Just say the number:\n") + _rows(found, zh))


def _newer(ask: PcAsk, now: datetime) -> datetime | None:
    if not ask.days or ask.days < 1:
        return None
    return now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=ask.days - 1)


def _nothing(name: str, early: bool, zh: bool, *, app: bool = False) -> str:
    if zh:
        text = f"搵唔到「{name}」。" if name else "搵唔到。"
        return text + ("我未睇晒所有檔案，講個資料夾名會快啲。" if early else "") + (
            f"如果係程式，可以講「allow the {name} app」。" if app and name else "")
    text = f"I found nothing called \"{name}\"." if name else "I found nothing like that."
    return text + (" I did not get through all your files in time, so tell me a folder to look in." if early else "") + (
        f" If it is an app, say \"allow the {name} app\"." if app and name else "")


def answer(conn: sqlite3.Connection, llm: Any, settings: Any, text: str, *, memory: Memory, now: datetime) -> IntentExecutionResult:
    """`now` is in the owner's time zone."""
    picked = picks_number(text, memory, now)
    zh = bool(re.search(r"[一-鿿]", memory.text if picked else text))
    if picked:
        ask = (memory.ask or PcAsk(action_number=_number_of("open"))).model_copy(update={"number": picked})
        text = memory.text if memory.ask else text
    else:
        try:
            ask = understand(llm, text)
        except Exception:  # noqa: BLE001 - a model that fails does nothing
            return _result("我聽唔明，可唔可以簡單啲講多次？" if zh else "I didn't catch that. Could you say it in a few words?")
        memory.ask = None
    action = _ACTIONS[ask.action_number - 1][0]
    if action not in ("other", "delete"):
        repo.audit(conn, "owner", "pc_look", {"action": action}, now=now)
    try:
        return _do(action, ask, settings, text, memory, now, zh)
    except _Say as said:
        return _result(str(said))
    except change.CannotChange as why:
        return _result(_WHY.get(str(why), _WHY["place"])[1 if zh else 0])
    except OSError:
        return _result("Windows 唔俾我睇嗰度。" if zh else "Windows did not let me do that there.")


_WHY = {  # change.CannotChange -> what the owner reads
    "place": ("I only change your own files. Windows, programs and the main folders themselves stay as they are.",
              "我只會改你自己嘅檔案。Windows、程式同埋主要資料夾本身，我唔會郁。"),
    "gone": ("That file is not there any more.", "嗰個檔案已經唔喺度。"),
    "name": ("That name can't be used in Windows. Leave out \\ / : * ? \" < > |", "Windows 唔俾用呢個名。唔好用 \\ / : * ? \" < > |"),
    "taken": ("There is already something with that name there, and I never write over a file.", "嗰度已經有同名嘅嘢，我唔會覆蓋檔案。"),
    "folder": ("I can't find the folder it should go to.", "我搵唔到要放去嘅資料夾。"),
    "folder_copy": ("I can copy single files, and move folders on the same drive. This one I leave to you.",
                    "我可以複製單個檔案，或者喺同一個磁碟搬資料夾。呢個要你自己做。"),
    "program": ("That program has to stay open.", "嗰個程式要開住。"),
    "changed": ("Something changed since the card was shown, so I did nothing. Please ask again.",
                "張卡出咗之後有嘢改咗，所以我冇做。請再講多次。"),
}


def _number_of(action: str) -> int:
    return next(n for n, (key, _what) in enumerate(_ACTIONS, 1) if key == action)


def _show(memory: Memory, found: list[look.Found], now: datetime) -> None:
    memory.at, memory.shown, memory.ask = now, [f.path for f in found], None


def _do(action: str, ask: PcAsk, settings: Any, text: str, memory: Memory, now: datetime, zh: bool) -> IntentExecutionResult:
    if action == "disk_space":
        rows = [f"- {d} 仲有 {size(free)}（全部 {size(total)}）" if zh else f"- {d} {size(free)} free of {size(total)}"
                for d, free, total in look.disk_space()]
        return _result(("你嘅磁碟：\n" if zh else "Your drives:\n") + "\n".join(rows))
    if action == "big_files":
        root = _folder(ask.place, ask.place_name, text, zh)
        folders, files, early = look.biggest(root)
        _show(memory, files, now)
        head = ("最大嘅資料夾：" if zh else "Biggest folders:") + "\n" + "\n".join(f"- {p.name}: {size(n)}" for p, n in folders)
        tail = (("\n\n最大嘅檔案：\n" if zh else "\n\nBiggest files:\n") + _rows(files, zh)) if files else ""
        note = ("\n\n檔案太多，未計晒。" if zh else "\n\nThere are many files, so this is not a full count.") if early else ""
        if not folders and not files:
            return _result("嗰度冇大嘢。" if zh else "Nothing there takes much space.")
        return _result((head if folders else "") + tail + note)
    if action == "find":
        name = _said(ask.name, text)
        folder = _folder(ask.place, ask.place_name, text, zh)
        if not name and ask.kind == "any" and not ask.days and folder is None:
            raise _Say("你想搵咩？講個名俾我聽。" if zh else "What should I look for? Tell me part of its name.")
        found, early = look.find([name, *ask.other_names] if name else [], kind=ask.kind, folder=folder, newer=_newer(ask, now))
        if not found:
            raise _Say(_nothing(name, early, zh))
        _show(memory, found, now)
        end = "講個號碼就幫你開。" if zh else "Say a number and I open it."
        return _result((f"搵到 {len(found)} 個：\n" if zh else f"I found {len(found)}:\n") + _rows(found, zh) + "\n" + end)
    if action == "list":
        folder = _folder(ask.place, ask.place_name, text, zh) or places.known("downloads")
        if folder is None or not folder.is_dir() or places.is_private(folder):
            raise _Say("邊個資料夾？" if zh else "Which folder?")
        rows, total = look.list_folder(folder)
        if not rows:
            raise _Say(f"{folder.name} 係空嘅。" if zh else f"{folder.name} is empty.")
        _show(memory, rows, now)
        head = f"{folder.name} 有 {total} 樣嘢，最新嘅係：\n" if zh else f"{folder.name} has {total} things. The newest:\n"
        return _result(head + _rows(rows, zh, where=False))
    if action == "open":
        path = _one(ask, action, text, memory, now, zh)
        try:
            how = look.open_path(path)
        except ValueError:
            raise change.CannotChange("gone") from None
        if how == "shown":
            return _result(f"我唔會直接開 {path.name} 呢類檔案，但已經喺資料夾幫你揀住佢。" if zh else
                           f"I don't start this kind of file myself. I opened its folder with {path.name} marked.")
        return _result(f"開咗 {path.name}。" if zh else f"Opened {path.name}.")
    if action == "programs":
        facts, rows = look.pc_facts(), look.programs()[:8]
        used = facts.memory_total - facts.memory_free
        head = (f"記憶體用咗 {size(used)}，全部有 {size(facts.memory_total)}。用得最多嘅程式：\n" if zh else
                f"Memory: {size(used)} of {size(facts.memory_total)} in use. The programs that use the most:\n")
        return _result(head + "\n".join(f"- {look_name(n)}: {size(m)}" for n, m, _c in rows))
    if action == "pc_info":
        return _result(_facts(look.pc_facts(), zh))
    if action == "network":
        on, own = look.network()
        if not on:
            return _result("部電腦而家冇連到網絡。" if zh else "This PC is not connected to a network now.")
        address = own[0] if own else "?"
        return _result(f"有連到網絡。部電腦喺你網絡入面嘅地址係 {address}。" if zh else
                       f"Connected. This PC's address in your own network is {address}.")
    if action == "run_command":
        return _result(_typed(_said(ask.command, text), settings, zh))
    if action == "close_program":
        return _close(ask, text, zh)
    if action == "delete":
        path = _one(ask, action, text, memory, now, zh)
        look.show_in_folder(path)
        return _result(f"我唔會刪檔案。我開咗個資料夾，揀住咗 {path.name}，你撳鍵盤嘅 Delete 就得。" if zh else
                       f"I never delete files. I opened the folder with {path.name} marked, so you only need to press Delete.")
    if action in change.ACTIONS:
        return _change(action, ask, text, memory, now, zh)
    return _result("呢樣我喺部電腦做唔到。我可以睇磁碟空間、搵同開檔案、睇邊個程式拖慢部電腦、改名、搬或者複製檔案、開新資料夾，同埋閂程式。" if zh else
                   "I can't do that on this PC. I can check disk space, find and open files, see what slows the PC down, rename, move "
                   "or copy files, make a folder, and close a program.")


def look_name(program: str) -> str:
    return re.sub(r"\.exe$", "", program, flags=re.I)


def _facts(f: look.PcFacts, zh: bool) -> str:
    rows = [f.system, f.processor]
    if f.memory_total:
        rows.append(f"記憶體 {size(f.memory_total)}，仲有 {size(f.memory_free)}" if zh else
                    f"Memory {size(f.memory_total)}, {size(f.memory_free)} free")
    if f.battery is not None:
        plug = ("，充緊電" if zh else ", plugged in") if f.charging else ""
        rows.append(f"電池 {f.battery}%{plug}" if zh else f"Battery {f.battery}%{plug}")
    if f.up is not None:
        hours = int(f.up.total_seconds() // 3600)
        rows.append(f"開咗 {hours // 24} 日 {hours % 24} 個鐘" if zh else f"On for {hours // 24} days and {hours % 24} hours")
    return "\n".join(f"- {r}" for r in rows if r)


def _typed(line: str, settings: Any, zh: bool) -> str:
    try:
        known, _args = typed.parse(line)
    except typed.NotAllowed:
        return (f"呢個指令我唔會行。我可以行：{typed.NAMES}。" if zh else f"I don't run that command. I can run: {typed.NAMES}.")
    if known.host and getattr(settings, "offline_mode", False):
        return "離線模式開住，所以冇行呢個指令。" if zh else "Offline mode is on, so I did not run it."
    out = typed.run(line)
    if not out:
        return f"{line} 冇回應。" if zh else f"{line} gave no answer on this PC."
    lines = [" ".join(row.split()) for row in out.splitlines() if row.strip()]
    more = ("\n（之後嘅冇顯示）" if zh else "\n(The rest is not shown.)") if len(lines) > 40 else ""
    return f"{line}:\n" + "\n".join(lines[:40])[:3500] + more


def _close(ask: PcAsk, text: str, zh: bool) -> IntentExecutionResult:
    name = _said(ask.name, text)
    if not name:
        raise _Say("想閂邊個程式？" if zh else "Which program should I close?")
    from secretary.collectors.desktop import start_apps

    want = look._fold(name)
    running = {p for p, _m, _c in look.programs()}
    hits = {p for p in running if want in look._fold(look_name(p))} or {
        p for p, title in start_apps.open_windows() if want in look._fold(title)} & running
    exact = {p for p in hits if look._fold(look_name(p)) == want} or hits
    if not exact:
        raise _Say(f"「{name}」而家冇開。" if zh else f"\"{name}\" is not running.")
    if len(exact) > 1:
        raise _Say(("係邊個？" if zh else "Which one do you mean: ") + ", ".join(sorted(map(look_name, exact))[:6]) + ("" if zh else "?"))
    args = change.plan("close_program", program=exact.pop())
    shown = look_name(args["program"])
    return _offer(args, f"閂 {shown} 嘅所有視窗。未儲存嘅嘢佢會先問你。" if zh else
                  f"Close all windows of {shown}. It can still ask you to save your work.", zh)


def _change(action: str, ask: PcAsk, text: str, memory: Memory, now: datetime, zh: bool) -> IntentExecutionResult:
    new_name = _said(ask.new_name, text)
    if action in ("new_folder", "rename") and not new_name:
        raise _Say("想改咩名？" if zh else "What should the name be?")
    if action == "new_folder":
        folder = _folder(ask.to_place, ask.to_place_name, text, zh) or _folder(ask.place, ask.place_name, text, zh) or places.known("desktop")
        args = change.plan(action, folder=folder, name=new_name)
        target = Path(args["target"])
        return _offer(args, f"開新資料夾：{target.name}\n位置：{target.parent}" if zh else f"New folder: {target.name}\nIn: {target.parent}", zh)
    if action != "rename" and ask.to_place == "none":
        raise _Say("想放去邊個資料夾？" if zh else "Which folder should it go to?")
    source = _one(ask, action, text, memory, now, zh)
    if action == "rename":
        args = change.plan(action, source=source, name=new_name)
        lines = (f"改名：{source.name}\n新名：{Path(args['target']).name}\n位置：{source.parent}" if zh else
                 f"Rename: {source.name}\nNew name: {Path(args['target']).name}\nIn: {source.parent}")
        return _offer(args, lines, zh)
    folder = _folder(ask.to_place, ask.to_place_name, text, zh)
    args = change.plan(action, source=source, folder=folder)
    verb = ({"move": "搬", "copy": "複製"} if zh else {"move": "Move", "copy": "Copy"})[action]
    return _offer(args, f"{verb}：{source.name}\n由：{source.parent}\n去：{folder}" if zh else
                  f"{verb}: {source.name}\nFrom: {source.parent}\nTo: {folder}", zh)


def _offer(args: dict[str, Any], lines: str, zh: bool) -> IntentExecutionResult:
    return _result("睇啱先撳 Approve。" if zh else "Check this and press Approve.",
                   {"action_type": "pc_change", "target": f"pc:{args['action']}", "arguments": {**args, "zh": zh}, "diff_summary": lines,
                    "question": "喺你部電腦做呢樣嘢？" if zh else "Do this on your PC?", "approve_label": "Approve", "cancel_label": "Cancel"})


def execute(conn: sqlite3.Connection, arguments: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    """After the owner pressed Approve: `arguments` is the server's signed copy."""
    args = dict(arguments)
    zh = bool(args.pop("zh", False))
    action = str(args.get("action"))
    track = (undo.begin(conn, "pc_change", {k: args[k] for k in ("action", "source", "target")})
             if action in ("new_folder", "rename", "move") else None)
    try:
        change.execute(args)
    except change.CannotChange as why:
        return {"ok": False, "message": _WHY.get(str(why), _WHY["place"])[1 if zh else 0]}
    except OSError:
        return {"ok": False, "message": "Windows 做唔到。如果個檔案開緊，請閂咗先再試。" if zh else
                "Windows could not do it. If the file is open, close it and try again."}
    repo.audit(conn, "owner", "pc_change", {"action": action}, now=now)
    if action == "close_program":
        shown = look_name(args["program"])
        return {"ok": True, "message": f"叫咗 {shown} 閂。" if zh else f"I asked {shown} to close."}
    if track is not None:
        undo.finish(track, conn, now=now)
    done = {"new_folder": ("Made the folder", "開咗資料夾"), "rename": ("Renamed it to", "改咗名做"),
            "move": ("Moved", "搬咗"), "copy": ("Copied", "複製咗")}[action][1 if zh else 0]
    back = ("" if track is None else "想改返就講「undo」。" if zh else " Say \"undo\" to change it back.")
    return {"ok": True, "message": f"{done} {Path(args['target']).name}{'。' if zh else '.'}{back}"}
