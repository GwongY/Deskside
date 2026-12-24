"""First start: the one-button AI download, the setup guide's data and the chat replies before the AI exists.

No test here reaches the internet: the download site is a fake transport and the files are a few bytes long.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import plistlib
import tarfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from secretary import procutil
from secretary.bot import process as bot_process
from secretary.chat.intents import GeneralHelpIntent, detect_setup_request
from secretary.chat.service import UnifiedChatService
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.llm import server, setup_ai
from secretary.llm.setup_ai import AiSetup, Part, SetupError
from secretary.safety import egress
from secretary.store import repo
from secretary.store.db import connect

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)


def _zip(names: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, b in names.items():
            z.writestr(n, b)
    return buf.getvalue()


MODEL_BYTES = b"GGUF" + bytes(range(256)) * 40
DRAFT_BYTES = b"GGUF" + b"draft" * 300
ENGINE_BYTES = _zip({"llama-server.exe": b"MZ", "build/ggml.dll": b"dll", "../../evil.exe": b"x", "run.bat": b"no",
                     "LICENSE-x": b"mit"})


def _part(name: str, data: bytes, url: str, unpacked: int = 0) -> Part:
    return Part(name, name, url, len(data), hashlib.sha256(data).hexdigest(), unpacked)


@pytest.fixture
def small(monkeypatch):
    model = _part("m.gguf", MODEL_BYTES, "https://huggingface.co/x/m.gguf")
    engine = _part("e.zip", ENGINE_BYTES, "https://github.com/x/e.zip", 100)
    monkeypatch.setattr(setup_ai, "MODEL", model)
    monkeypatch.setattr(setup_ai, "DRAFT", _part("m-Dflash2-Q4_K_M.gguf", DRAFT_BYTES, "https://huggingface.co/x/m-Dflash2-Q4_K_M.gguf"))
    monkeypatch.setattr(setup_ai, "ENGINE_VULKAN", (engine,))
    monkeypatch.setattr(setup_ai, "CHUNK", 1000)
    return {"m.gguf": MODEL_BYTES, "m-Dflash2-Q4_K_M.gguf": DRAFT_BYTES, "e.zip": ENGINE_BYTES}


class Site:
    """huggingface.co / github.com: one redirect to their storage host, then the file (with Range)."""

    def __init__(self, files: dict[str, bytes], *, storage: str = "https://cdn.hf.co/", breaks: int = 0) -> None:
        self.files, self.storage, self.breaks, self.asked = files, storage, breaks, []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        name = req.url.path.rsplit("/", 1)[-1]
        if req.url.host in ("huggingface.co", "github.com"):
            return httpx.Response(302, headers={"location": self.storage + name})
        rng = req.headers.get("range")
        self.asked.append((name, rng))
        data = self.files[name]
        start = int(rng[6:-1]) if rng else 0
        body = data[start:]
        if self.breaks:
            self.breaks -= 1
            body = body[:1500]
        return httpx.Response(206 if rng else 200, stream=httpx.ByteStream(body))


def _setup(tmp_path: Path, site, **kw):
    s = Settings(_env_file=None, db_path=tmp_path / "data" / "s.db", llama_server_bin="", llm_model_file="")
    connect(s.db_path).close()
    started: list[bool] = []
    a = AiSetup(s, save=setup_ai.save_paths(s.db_path, s), cuda=lambda: 0, sleep=lambda _s: None,
                client=lambda: httpx.Client(transport=httpx.MockTransport(site)),
                launch=lambda _s: started.append(True) or True, **{"free": lambda _p: 10 ** 12, "system": "windows", **kw})
    return s, a, started


def test_one_press_downloads_checks_unpacks_saves_and_starts(tmp_path, small):
    site = Site(small)
    s, a, started = _setup(tmp_path, site)
    st = a.status()
    assert not st["installed"] and st["done_bytes"] == 0 and st["total_bytes"] == len(MODEL_BYTES) + len(ENGINE_BYTES) + len(DRAFT_BYTES)
    a.start()
    a.join(20)
    st = a.status()
    assert st["error"] == "" and st["installed"] and st["done_bytes"] == st["total_bytes"] and started == [True]
    assert Path(s.llama_server_bin).name == "llama-server.exe" and Path(s.llm_model_file).read_bytes() == MODEL_BYTES
    names = {p.name for p in Path(s.llama_server_bin).parent.iterdir()}
    assert {"llama-server.exe", "ggml.dll", "LICENSE-x"} <= names and "run.bat" not in names
    assert not (tmp_path / "evil.exe").exists() and not (tmp_path / "data" / "evil.exe").exists()
    conn = connect(s.db_path)
    assert conn.execute("SELECT COUNT(*) FROM audit WHERE event = 'ai_setup'").fetchone()[0] == 1
    conn.close()
    assert "/" not in str({k: v for k, v in st.items()}).replace("\\", "/")  # no file path reaches the page


def _tar(files: dict[str, bytes], links: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for n, b in files.items():
            info = tarfile.TarInfo(n)
            info.size = len(b)
            t.addfile(info, io.BytesIO(b))
        for n, to in links.items():
            info = tarfile.TarInfo(n)
            info.type, info.linkname = tarfile.SYMTYPE, to
            t.addfile(info)
    return buf.getvalue()


def test_a_mac_gets_the_metal_engine_with_its_linked_libraries(tmp_path, small, monkeypatch):
    data = _tar({"llama-b1/llama-server": b"MACHO", "llama-b1/libggml.0.1.dylib": b"lib", "../../evil.dylib": b"x",
                 "llama-b1/llama-cli": b"no"}, {"llama-b1/libggml.dylib": "libggml.0.1.dylib"})
    monkeypatch.setattr(setup_ai, "ENGINE_METAL", (_part("mac.tar.gz", data, "https://github.com/x/mac.tar.gz", 100),))
    s, a, started = _setup(tmp_path, Site({**small, "mac.tar.gz": data}), system="mac")
    assert a.status()["engine"] == "metal"
    a.start()
    a.join(20)
    assert a.status()["error"] == "" and started == [True]
    folder = Path(s.llama_server_bin).parent
    assert Path(s.llama_server_bin).name == "llama-server"
    assert (folder / "libggml.dylib").read_bytes() == b"lib" and not (folder / "libggml.dylib").is_symlink()
    assert not (folder / "llama-cli").exists() and not (tmp_path / "evil.dylib").exists()


def test_an_intel_mac_is_told_plainly(tmp_path, small):
    _s, a, _ = _setup(tmp_path, Site(small), system="")
    assert a.status()["supported"] is False
    with pytest.raises(SetupError, match="Apple chip"):
        a.start()


# ---- the installed app has no `python -m`

def test_the_installed_app_starts_its_own_program(monkeypatch, tmp_path):
    assert procutil.app_command("bot", python="py")[1:] == ["-m", "secretary", "bot"] and procutil.own_copy_kwargs() == {}
    monkeypatch.setattr(procutil.sys, "frozen", True, raising=False)
    monkeypatch.chdir(tmp_path)
    assert procutil.app_command("bot", python="app.exe") == ["app.exe", "bot"]
    assert procutil.app_folder() == tmp_path
    assert procutil.own_copy_kwargs()["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    code, _msg = bot_process.set_autostart(True, env={"APPDATA": str(tmp_path)}, python="C:/App/secretary-backend.exe")
    script = next(tmp_path.rglob("*background.cmd")).read_text(encoding="utf-8")
    assert code == 0 and '"C:/App/secretary-backend.exe" background' in script and "-m secretary" not in script


def test_a_mac_login_item_is_written_and_removed(monkeypatch, tmp_path):
    target = tmp_path / "LaunchAgents" / "x.plist"
    monkeypatch.setattr(bot_process, "_mac_agent", lambda: target)
    assert bot_process.autostart_on() is False
    bot_process.set_autostart(True, python="/usr/bin/python3")
    got = plistlib.loads(target.read_bytes())
    assert bot_process.autostart_on() and got["ProgramArguments"][-1] == "background" and got["AbandonProcessGroup"]
    bot_process.set_autostart(False)
    assert not target.exists()


def test_the_speed_up_file_alone_for_someone_already_set_up(tmp_path, small):
    s, a, _ = _setup(tmp_path, Site(small))
    a.start()
    a.join(20)
    assert a.installed("speed") and server.draft_file(s).endswith("m-Dflash2-Q4_K_M.gguf")
    Path(server.draft_file(s)).unlink()  # set up before the file existed
    assert a.installed() and not a.installed("speed")
    a.start("speed")
    a.join(20)
    assert a.status("speed")["error"] == "" and a.installed("speed") and Path(server.draft_file(s)).read_bytes() == DRAFT_BYTES


def test_a_broken_connection_goes_on_from_where_it_stopped(tmp_path, small):
    site = Site(small, breaks=3)
    _s, a, _ = _setup(tmp_path, site)
    a.start()
    a.join(20)
    assert a.status()["installed"]
    assert any(r and r != "bytes=0-" for _n, r in site.asked)


def test_a_half_finished_file_from_yesterday_is_continued(tmp_path, small):
    site = Site(small)
    s, a, _ = _setup(tmp_path, site)
    base = setup_ai.ai_dir(s)
    base.mkdir(parents=True)
    (base / "m.gguf.part").write_bytes(MODEL_BYTES[:4000])
    assert a.status()["can_resume"] and a.status()["done_bytes"] == 4000
    a.start()
    a.join(20)
    assert a.status()["installed"] and ("m.gguf", "bytes=4000-") in site.asked


def test_a_changed_file_is_removed_and_never_used(tmp_path, small):
    bad = {**small, "m.gguf": b"EVIL" + MODEL_BYTES[4:]}
    s, a, started = _setup(tmp_path, Site(bad))
    a.start()
    a.join(20)
    st = a.status()
    assert not st["installed"] and "damaged" in st["error"] and not started and s.llm_model_file == ""
    assert not list(setup_ai.ai_dir(s).glob("m.gguf*"))


def test_a_redirect_to_an_unknown_host_is_refused(tmp_path, small):
    for storage in ("https://hf.co.evil.example/", "http://cdn.hf.co/", "https://evilgithub.com/"):
        site = Site(small, storage=storage)
        _s, a, _ = _setup(tmp_path / hashlib.md5(storage.encode()).hexdigest(), site)
        a.start()
        a.join(20)
        assert "unknown address" in a.status()["error"] and site.asked == []


def test_it_says_what_is_wrong_before_downloading(tmp_path, small):
    s, a, _ = _setup(tmp_path / "a", Site(small), free=lambda _p: 1000)
    with pytest.raises(SetupError, match="GB free"):
        a.start()
    _s, b, _ = _setup(tmp_path / "b", Site(small))
    with pytest.raises(SetupError, match="Set up the AI first"):
        b.start("vision")
    b.settings.offline_mode = True
    with pytest.raises(SetupError, match="Offline mode"):
        b.start()


def test_the_real_pins_are_complete_and_each_card_gets_its_engine():
    parts = [setup_ai.MODEL, setup_ai.DRAFT, *setup_ai.ENGINE_CUDA, *setup_ai.ENGINE_VULKAN, *setup_ai.VISION]
    assert all(len(p.sha256) == 64 and p.size > 10 ** 7 and setup_ai._allowed(p.url) and "/main/" not in p.url for p in parts)
    assert setup_ai.engine_parts(13)[0] == "cuda" and setup_ai.engine_parts(12)[0] == setup_ai.engine_parts(0)[0] == "vulkan"

    class R:
        stdout = "| NVIDIA-SMI 621.47    KMD Version: 621.47     CUDA UMD Version: 13.5     |"
    assert setup_ai.cuda_major(lambda *a, **k: R) == 13


def test_the_download_is_its_own_line_in_the_network_ledger():
    egress.expect_host("huggingface.co", category=egress.AI_DOWNLOAD)
    assert egress.classify("huggingface.co", 443) == egress.AI_DOWNLOAD
    assert egress.classify("evil.example", 443) == egress.UNEXPECTED


# ---- the guide's data

@pytest.fixture
def no_seeded_sites(monkeypatch):
    """A real new student has no site; the other tests get PolyU's two from conftest."""
    from secretary.collectors import sites

    monkeypatch.setattr(sites, "DEFAULT_SITES", ())

def _client(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", llama_server_bin="", llm_model_file="",
                 finance_db_path=tmp_path / "f.db", gmail_address="", gmail_app_password="")
    return s, TestClient(create_dashboard_app(s.db_path, settings=s))


def test_the_guide_opens_once_and_home_says_what_to_connect(tmp_path, no_seeded_sites):
    s, c = _client(tmp_path)
    assert c.get("/api/first-start").json() == {"show": True, "connected": False}
    assert c.get("/api/home").json()["connected"] is False
    assert c.post("/api/first-start/done", json={}).status_code == 200
    assert c.get("/api/first-start").json()["show"] is False
    assert c.post("/api/sites", json={"preset": "HKU"}).status_code == 200
    assert c.get("/api/home").json()["connected"] is True
    checks = {x["id"]: x for x in c.get("/api/setup-status").json()["checks"]}
    assert checks["school"]["state"] == "ok" and [k for k, v in checks.items() if v["essential"]] == ["model", "gmail", "school"]


def test_a_new_user_with_a_site_is_never_shown_the_guide(tmp_path, no_seeded_sites):
    s, c = _client(tmp_path)
    c.post("/api/sites", json={"preset": "Outlook"})
    assert c.get("/api/first-start").json() == {"show": False, "connected": True}


# ---- chat before the AI exists

def test_setup_questions_are_read_by_code():
    for q in ("how do I set this up?", "How do I get started", "connect my Outlook", "help me connect my school email",
              "set up", "getting started", "點樣設定？", "連接我嘅電郵"):
        assert detect_setup_request(q), q
    for q in ("set up a study plan", "how do I connect the dots in my essay", "add my HKU Moodle", "what is due this week",
              "remind me to set up the lab at 3pm", "email my lecturer", "how do I start my essay"):
        assert not detect_setup_request(q), q


class _Down:
    def complete_json(self, **_k):
        raise httpx.ConnectError("refused")


def test_chat_explains_the_setup_instead_of_a_stopped_model(tmp_path):
    s, _c = _client(tmp_path)
    svc = UnifiedChatService(settings=s, db_path=s.db_path, llm=_Down())
    for text, part in (("connect my Outlook", "setup guide"), ("tell me something nice", "not set up on this PC yet")):
        p = asyncio.run(svc._route_intent(text)).parsed
        assert isinstance(p, GeneralHelpIntent) and part in p.clarification_prompt, text
    conn = connect(s.db_path)
    repo.set_setting(conn, "x", "1")
    conn.close()
