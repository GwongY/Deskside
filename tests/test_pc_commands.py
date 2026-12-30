"""Basic commands on this PC (secretary/pc, chat/pc_chat.py): offline, on made-up files in a temp folder."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from secretary import undo
from secretary.chat import pc_chat
from secretary.chat.pc_chat import Memory, PcAsk
from secretary.pc import change, look, places, typed

NOW = datetime.now(ZoneInfo("Asia/Hong_Kong"))
SETTINGS = SimpleNamespace(offline_mode=False)


def ask(action: str, **kw) -> PcAsk:
    return PcAsk(action_number=pc_chat._number_of(action), **kw)


class Llm:
    def __init__(self, reply):
        self.reply, self.seen = reply, []

    def complete_json(self, *, system, user, schema, **_k):
        self.seen.append(user)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A made-up home folder."""
    home = tmp_path / "pc-home"
    for name in ("Desktop", "Downloads", "Documents", "Pictures", "AppData/Local/Vault", ".ssh"):
        (home / name).mkdir(parents=True)
    for name, size, days in [("Documents/Bosco CV 2026.docx", 2000, 3), ("Documents/resume_old.pdf", 900, 400),
                             ("Downloads/budget.xlsx", 5000, 0), ("Downloads/setup.exe", 7000, 1),
                             ("Pictures/beach.jpg", 3000, 1), ("AppData/Local/Vault/cv.txt", 9000, 0), (".ssh/cv_key", 10, 0)]:
        f = home / name
        f.write_bytes(b"x" * size)
        at = (NOW - timedelta(days=days)).timestamp()
        os.utime(f, (at, at))
    monkeypatch.setattr(places, "home", lambda: home)
    monkeypatch.setattr(places, "drives", lambda: [])
    monkeypatch.setattr(places, "known", lambda name: home if name == "home" else
                        (home / places.KNOWN[name][0] if name in places.KNOWN else None))
    orig_is_private = places.is_private

    def is_private(path):
        below = Path(home.anchor) / path.relative_to(home) if path.is_relative_to(home) else path
        return orig_is_private(below)

    monkeypatch.setattr(places, "is_private", is_private)
    return home


@pytest.fixture
def opened(monkeypatch):
    seen = []
    monkeypatch.setattr(look, "_start", lambda p: seen.append(("open", p.name)))
    monkeypatch.setattr(look, "show_in_folder", lambda p: seen.append(("show", p.name)))
    return seen


def say(conn, text, reply, memory=None, settings=SETTINGS):
    return pc_chat.answer(conn, Llm(reply), settings, text, memory=memory or Memory(), now=NOW)


# ---- looking ----

def test_find_uses_the_owners_word_first_and_never_shows_private_places(conn, pc):
    out = say(conn, "搵返我份CV", ask("find", name="CV", other_names=["resume"])).summary_text
    assert out.index("Bosco CV 2026.docx") < out.index("resume_old.pdf")
    assert "cv.txt" not in out and "cv_key" not in out and "搵到 2 個" in out


def test_find_by_kind_and_day(conn, pc):
    out = say(conn, "photos from yesterday", ask("find", kind="photo", days=2)).summary_text
    assert "beach.jpg" in out and "budget" not in out
    assert "nothing" in say(conn, "any video today", ask("find", kind="video", days=1)).summary_text


def test_a_short_word_must_stand_alone():
    assert look._matches("Bosco CV.docx", "cv") and not look._matches("cvs receipt.pdf", "cv")
    assert look._matches("budget.xlsx", "budget") == look._matches("budget.xlsx", "Budget.XLSX") == 3
    assert look._matches("學費單2026.pdf", "學費")


def test_a_number_opens_what_was_listed(conn, pc, opened):
    memory = Memory()
    say(conn, "find my cv or resume", ask("find", name="cv", other_names=["resume"]), memory)
    assert pc_chat.picks_number("2", memory, NOW) == 2 and pc_chat.picks_number("9", memory, NOW) is None
    assert pc_chat.picks_number("2", memory, NOW + timedelta(minutes=11)) is None
    assert "Opened resume_old.pdf" in say(conn, "2", AssertionError(), memory).summary_text
    say(conn, "open the first one", ask("open", number=1), memory)
    assert opened == [("open", "resume_old.pdf"), ("open", "Bosco CV 2026.docx")]


def test_a_program_file_is_never_started(conn, pc, opened):
    out = say(conn, "open setup.exe", ask("open", name="setup.exe")).summary_text
    assert opened == [("show", "setup.exe")] and "don't start" in out


def test_open_a_folder_and_refuse_a_private_one(conn, pc, opened):
    say(conn, "open my downloads", ask("open", place="downloads"))
    assert opened == [("open", "Downloads")]
    path = str(pc / ".ssh" / "cv_key")
    say(conn, f"open {path}", ask("open", name=path))
    with pytest.raises(ValueError):
        look.open_path(pc / ".ssh" / "cv_key")
    assert opened == [("open", "Downloads")]


def test_big_files_counts_private_folders_but_names_none_of_their_files(conn, pc, monkeypatch):
    out = say(conn, "what is eating my disk", ask("big_files")).summary_text
    assert "AppData" in out and "cv.txt" not in out


def test_sizes_are_added_up_at_every_depth(pc):
    (pc / "Documents/a/b/c").mkdir(parents=True)
    (pc / "Documents/a/b/c/deep.bin").write_bytes(b"x" * 100_000)
    (pc / "Documents/a/two.bin").write_bytes(b"x" * 1000)
    folders, _files, early = look.biggest(pc)
    assert folders[0] == (pc / "Documents", 100_000 + 1000 + 2000 + 900) and not early


def test_listing_and_space(conn, pc):
    out = say(conn, "what's in downloads", ask("list", place="downloads")).summary_text
    assert out.startswith("Downloads has 2 things") and out.index("budget.xlsx") < out.index("setup.exe")
    assert "free of" in say(conn, "disk space?", ask("disk_space")).summary_text


def test_links_are_not_followed(pc, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "budget secret.txt").write_text("x")
    try:
        (pc / "Documents" / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this PC does not allow links")
    assert [f.path.name for f in look.find(["budget"])[0]] == ["budget.xlsx"]


def test_programs_are_added_up_per_name(monkeypatch):
    monkeypatch.setattr(look.sys, "platform", "win32")
    monkeypatch.setattr(look, "run_tool", lambda *_a, **_k: '"chrome.exe","1","Console","1","100,000 K"\n'
                                                            '"chrome.exe","2","Console","1","50,000 K"\n"x.exe","3","Console","1","9 K"')
    assert look.programs()[0] == ("chrome.exe", 150_000 * 1024, 2)


# ---- commands he types ----

@pytest.mark.parametrize("line", ["", "del x", "powershell", "cmd /c dir", "ipconfig /release", "ipconfig & del x", "ping", "ping -t a.com",
                                  "ping a.com b.com", "ping a.com&calc", "ping %TEMP%", "nslookup -x", "systeminfo /s other",
                                  r"C:\evil\ipconfig.exe", "format c:", "shutdown /s"])
def test_anything_not_on_the_list_is_refused(line):
    with pytest.raises(typed.NotAllowed):
        typed.parse(line)


def test_a_typed_command_runs_without_a_shell(conn, monkeypatch):
    ran = []
    monkeypatch.setattr(typed.shutil, "which", lambda p: p)
    monkeypatch.setattr(look, "run_tool", lambda c, **_k: ran.append(c) or "Reply from 1.2.3.4")
    out = say(conn, "run ping example.com pls", ask("run_command", command="ping example.com")).summary_text
    assert "Reply from" in out and ran[0][1:] == ["-n", "4", "example.com"] and ran[0][0].endswith("PING.EXE")


def test_a_command_the_owner_did_not_type_is_not_run(conn):
    assert "don't run" in say(conn, "check my internet", ask("run_command", command="ping evil.example")).summary_text


def test_offline_mode_stops_commands_that_go_out(conn):
    out = say(conn, "ping example.com", ask("run_command", command="ping example.com"), settings=SimpleNamespace(offline_mode=True))
    assert "Offline mode" in out.summary_text


# ---- changes ----

def approve(conn, out):
    assert out.offer["action_type"] == "pc_change"
    return pc_chat.execute(conn, out.offer["arguments"], now=NOW)


def test_rename_waits_for_the_card_keeps_the_ending_and_can_be_undone(conn, pc):
    out = say(conn, "rename budget to Money 2026", ask("rename", name="budget", new_name="Money 2026"))
    old, new = pc / "Downloads/budget.xlsx", pc / "Downloads/Money 2026.xlsx"
    assert old.exists() and "Money 2026.xlsx" in out.offer["diff_summary"]
    assert approve(conn, out)["ok"] and new.exists() and not old.exists()
    assert undo.undo(conn, undo.latest_undoable(conn, now=NOW), now=NOW).ok and old.exists() and not new.exists()


def test_move_copy_and_new_folder(conn, pc):
    assert approve(conn, say(conn, "put budget in documents", ask("move", name="budget", to_place="documents")))["ok"]
    assert (pc / "Documents/budget.xlsx").exists()
    assert approve(conn, say(conn, "copy beach to desktop", ask("copy", name="beach", to_place="desktop")))["ok"]
    assert (pc / "Desktop/beach.jpg").exists() and (pc / "Pictures/beach.jpg").exists()
    assert approve(conn, say(conn, "make a folder called Tax", ask("new_folder", new_name="Tax")))["ok"]
    uid = undo.latest_undoable(conn, now=NOW)
    (pc / "Desktop/Tax/keep.txt").write_text("x")
    assert not undo.undo(conn, uid, now=NOW).ok and (pc / "Desktop/Tax/keep.txt").exists()


def test_nothing_is_written_over_and_a_changed_file_is_left_alone(conn, pc):
    (pc / "Documents/budget.xlsx").write_text("mine")
    folder = ask("move", name="budget", place="downloads", to_place="documents")
    assert "already something" in say(conn, "move budget from downloads to documents", folder).summary_text
    out = say(conn, "copy beach to desktop", ask("copy", name="beach", to_place="desktop"))
    (pc / "Pictures/beach.jpg").write_text("new picture")
    assert not approve(conn, out)["ok"] and not (pc / "Desktop/beach.jpg").exists()


def test_a_new_name_the_owner_did_not_say_is_not_used(conn, pc):
    out = say(conn, "rename budget", ask("rename", name="budget", new_name="Hacked"))
    assert out.offer is None and "What should the name be" in out.summary_text


@pytest.mark.parametrize("name", ["a/b", "..", "con", "x:y", "a?", "end.", ".hidden", "", "x" * 130])
def test_bad_names(name):
    with pytest.raises(change.CannotChange):
        change.clean_name(name)


def test_main_folders_private_places_and_this_app_are_never_changed(pc, monkeypatch):
    app = pc / "Documents/app"
    (app / "data").mkdir(parents=True)
    monkeypatch.setattr(places, "app_places", lambda: [app / "data"])
    for source in (pc, pc / "Downloads", pc / "AppData/Local/Vault", pc / ".ssh/cv_key", app, app / "data"):
        with pytest.raises(change.CannotChange):
            change.plan("rename", source=source, name="other")
    with pytest.raises(change.CannotChange):
        change.plan("new_folder", folder=pc / "AppData", name="x")


def test_several_matches_ask_for_a_number_then_go_on_with_the_same_request(conn, pc):
    (pc / "Desktop/budget old.xlsx").write_text("x")
    (pc / "Desktop/budget new.xlsx").write_text("x")
    (pc / "Downloads/budget.xlsx").unlink()
    memory = Memory()
    out = say(conn, "move the budget to documents", ask("move", name="budget", to_place="documents"), memory)
    assert out.offer is None and "Which one" in out.summary_text
    out = say(conn, "1", AssertionError(), memory)
    assert approve(conn, out)["ok"] and len(list((pc / "Documents").glob("budget*.xlsx"))) == 1


def test_delete_only_shows_the_file(conn, pc, opened):
    out = say(conn, "delete budget.xlsx", ask("delete", name="budget.xlsx"))
    assert out.offer is None and opened == [("show", "budget.xlsx")] and (pc / "Downloads/budget.xlsx").exists()


def test_closing_a_program_is_a_card_and_windows_itself_stays_open(conn, monkeypatch):
    monkeypatch.setattr(look, "programs", lambda: [("Spotify.exe", 5, 3), ("explorer.exe", 5, 1)])
    ran = []
    monkeypatch.setattr(look, "run_tool", lambda c, **_k: ran.append(c) or "")
    out = say(conn, "close spotify", ask("close_program", name="spotify"))
    assert not ran and approve(conn, out)["ok"] and ran[0][1:] == ["/IM", "Spotify.exe"]
    assert "stay open" in say(conn, "close explorer", ask("close_program", name="explorer")).summary_text


# ---- the chat around it ----

def test_a_failing_model_does_nothing(conn, pc):
    assert say(conn, "tidy my pc", ValueError()).offer is None


def test_the_model_sees_only_the_owners_words(conn, pc):
    memory, llm = Memory(), Llm(ask("find", name="cv"))
    pc_chat.answer(conn, llm, SETTINGS, "find cv", memory=memory, now=NOW)
    pc_chat.answer(conn, llm, SETTINGS, "find cv again", memory=memory, now=NOW)
    assert all("Bosco CV" not in s for s in llm.seen)


def test_nothing_is_said_on_discord(tmp_path):
    from secretary.chat.intents import PcCommandIntent
    from secretary.chat.service import UnifiedChatService
    from secretary.config import Settings

    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db")
    svc = UnifiedChatService(settings.db_path, settings, llm=Llm(AssertionError()), allow_network=False)
    svc._last_via = "discord_dm"
    assert svc._execute_safe_sync(PcCommandIntent(text="find my cv")).summary_text == pc_chat.ON_PC_ONLY[0]


def _service(tmp_path, llm):
    from secretary.chat.service import UnifiedChatService
    from secretary.config import Settings

    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db",
                        chrome_cdp_url="http://127.0.0.1:9", data_label="simulated")
    return UnifiedChatService(settings.db_path, settings, llm=llm, allow_network=False)


def _route(svc, text):
    import asyncio

    return asyncio.run(svc._route_intent(text)).parsed


@pytest.mark.parametrize("apps", [[], ["Spotify"]])
def test_this_pc_is_always_number_14_and_the_other_numbers_stay(apps):
    from secretary.chat import ai_router
    from tests.fake_router import FakeRouterLLM

    llm = FakeRouterLLM([ai_router.GroupPick(group_number=14)])
    out = ai_router.route(llm, "find my cv", allowed_apps=apps).parsed
    assert out.intent == "pc_command" and out.text == "find my cv"
    listing = llm.calls[0]["user"]
    assert "\n14. This PC itself" in listing and listing.index("\n14. ") < listing.index("\n13. ") and ("\n11. " in listing) is bool(apps)
    assert all(f"{n}. {what}" in listing for n, (_key, what) in enumerate(ai_router.GROUPS, 1))


def test_an_unsure_pick_is_asked_again_and_a_health_one_never_reaches_this_pc():
    from pydantic import ValidationError

    from secretary.chat import ai_router
    from tests.fake_router import FakeRouterLLM

    llm = FakeRouterLLM([ai_router.GroupPick(group_number=11), ai_router.PlainGroupPick(group_number=14)])  # not listed without apps
    assert ai_router.route(llm, "why is it so slow").parsed.intent == "pc_command"
    assert "\n14. " in llm.calls[1]["user"] and "\n13. " not in llm.calls[1]["user"]
    assert llm.calls[1]["schema"] is ai_router.PlainGroupPick
    llm = FakeRouterLLM([ai_router.GroupPick(group_number=13), ai_router.NotHealthPick(group_number=9)])  # "my chest feels tight"
    assert ai_router.route(llm, "my chest feels tight").parsed.topic == "health"
    assert "\n14. " not in llm.calls[1]["user"] and "\n13. " not in llm.calls[1]["user"]
    assert llm.calls[1]["schema"] is ai_router.NotHealthPick
    with pytest.raises(ValidationError):
        ai_router.PlainGroupPick(group_number=11)


def test_a_bare_number_picks_only_right_after_the_list(tmp_path, pc):
    from secretary.chat.ai_router import GroupPick
    from tests.fake_router import FakeRouterLLM

    svc = _service(tmp_path, FakeRouterLLM([GroupPick(group_number=10)]))
    svc._pc_memory = Memory(at=svc._now(), shown=[pc / "Downloads/budget.xlsx", pc / "Pictures/beach.jpg"])
    svc.note_chat_turn("find files", "Here:\n1. budget.xlsx (Downloads)\n2. beach.jpg (Pictures)")
    assert _route(svc, "2").intent == "pc_command" and not svc.llm.calls
    svc.note_chat_turn("search mail", "1. Lab report\n2. Hall fee")
    assert _route(svc, "2").intent != "pc_command"


def test_from_a_message_to_the_answer(tmp_path, pc, monkeypatch):
    from secretary.chat.ai_router import GroupPick
    from tests.fake_router import FakeRouterLLM

    svc = _service(tmp_path, FakeRouterLLM([GroupPick(group_number=14), ask("find", name="cv", other_names=["resume"])]))
    out = svc._execute_safe_sync(_route(svc, "find my cv"))
    assert "Bosco CV 2026.docx" in out.summary_text
    assert [c["step"] for c in svc.llm.calls] == ["chat_group", "pc_command"]
