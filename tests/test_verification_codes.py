"""Offline tests for fast Gmail verification codes (`secretary/codes/`).

All 7 test groups run completely offline using a fake IMAP server, fake clipboard, and fake notifier.
"""
from __future__ import annotations

import ast
import email.utils
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from secretary import mydata, secret_store
from secretary.codes.clipboard import CodeClipboard
from secretary.codes.detect import find_code, hide_codes
from secretary.codes.store import CodeEntry, CodeStore
from secretary.codes.watcher import AuthError, CodesWatcherManager
from secretary.collectors import gmail
from secretary.collectors.portal.outlook_web import page_from_pane
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.dashboard.page import page_html
from secretary.pipeline import collect
from secretary.safety import egress
from secretary.store import repo, vault_lock
from secretary.store.db import connect

REPO_ROOT = Path(__file__).resolve().parent.parent


# ================================================================================================
# Helpers: Fake IMAP server, Fake Clipboard, Fake Notifier, RFC822 builder
# ================================================================================================


def _make_raw_email(
    *,
    sender: str = "Security <no-reply@test.invalid>",
    subject: str = "Your verification code",
    body: str = "Your verification code is 482913. Valid for 5 minutes.",
    date: datetime | None = None,
    html: str | None = None,
    message_id: str = "<msg1@test.invalid>",
) -> bytes:
    dt = date or datetime(2026, 12, 25, 14, 0, 0, tzinfo=timezone.utc)
    date_hdr = email.utils.format_datetime(dt)
    if html is not None:
        return (
            f"From: {sender}\r\n"
            f"Subject: {subject}\r\n"
            f"Date: {date_hdr}\r\n"
            f"Message-ID: {message_id}\r\n"
            f"MIME-Version: 1.0\r\n"
            f"Content-Type: text/html; charset=utf-8\r\n\r\n"
            f"{html}"
        ).encode("utf-8")
    return (
        f"From: {sender}\r\n"
        f"Subject: {subject}\r\n"
        f"Date: {date_hdr}\r\n"
        f"Message-ID: {message_id}\r\n"
        f"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        f"{body}"
    ).encode("utf-8")


class FakeMailboxState:
    """In-memory IMAP server state for one Gmail account."""

    def __init__(
        self,
        *,
        password: str = "abcdefghijklmnop",
        uidvalidity: str = "1001",
        refuse_auth: bool = False,
    ) -> None:
        self.password = password
        self.uidvalidity = uidvalidity
        self.refuse_auth = refuse_auth
        self.lock = threading.Lock()
        self.folders: dict[str, dict[int, tuple[bytes, datetime, int]]] = {
            "INBOX": {},
            '"[Gmail]/Spam"': {},
        }
        self.commands: list[tuple[str, tuple[Any, ...]]] = []
        self.idle_wake = threading.Event()
        self.drop_next_idle = False
        self.connections_made = 0

    def add_message(
        self,
        uid: int,
        raw: bytes,
        *,
        folder: str = "INBOX",
        internaldate: datetime | None = None,
        size: int | None = None,
        wake_idle: bool = True,
    ) -> None:
        dt = internaldate or datetime.now(timezone.utc)
        sz = size if size is not None else len(raw)
        with self.lock:
            self.folders.setdefault(folder, {})[uid] = (raw, dt, sz)
        if wake_idle:
            self.idle_wake.set()

    def bump_uidvalidity(self, new_uv: str, *, clear_inbox: bool = False) -> None:
        with self.lock:
            self.uidvalidity = new_uv
            if clear_inbox:
                self.folders["INBOX"].clear()


class FakeIdleImapConnection:
    """Implements `IdleImapLike` against a `FakeMailboxState`, logging every command."""

    def __init__(self, states_by_user: dict[str, FakeMailboxState]) -> None:
        self._states = states_by_user
        self._state: FakeMailboxState | None = None
        self._folder: str = "INBOX"
        self.commands: list[tuple[str, tuple[Any, ...]]] = []

    def _log(self, cmd: str, *args: Any) -> None:
        self.commands.append((cmd, args))
        if self._state is not None:
            with self._state.lock:
                self._state.commands.append((cmd, args))

    def login(self, user: str, password: str) -> None:
        state = self._states.get(user.lower())
        if state is None or state.refuse_auth or state.password != password:
            if state is not None:
                with state.lock:
                    state.commands.append(("LOGIN_FAIL", (user,)))
            raise AuthError("AUTHENTICATIONFAILED")
        self._state = state
        with state.lock:
            state.connections_made += 1
        self._log("LOGIN", user)

    def select_readonly(self, folder: str) -> tuple[str, str | None]:
        assert self._state is not None
        self._folder = folder
        self._log("EXAMINE", folder, "readonly=True")
        with self._state.lock:
            return "OK", self._state.uidvalidity

    def list_folders(self) -> tuple[str, list[Any]]:
        self._log("LIST")
        return "OK", [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Junk) "/" "[Gmail]/Spam"',
        ]

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        assert self._state is not None
        cmd = command.upper()
        self._log(f"UID_{cmd}", *args)
        assert cmd not in ("STORE", "COPY", "MOVE", "EXPUNGE"), f"Write command issued: {cmd}"
        with self._state.lock:
            msgs = self._state.folders.get(self._folder, {})
            if cmd == "SEARCH":
                uid_bytes = b" ".join(str(u).encode("ascii") for u in sorted(msgs))
                return "OK", [uid_bytes]
            if cmd == "FETCH":
                uid_int = int(args[0])
                spec = args[1]
                item = msgs.get(uid_int)
                if item is None:
                    return "OK", []
                raw, dt, sz = item
                if "RFC822.SIZE" in spec.upper():
                    dt_str = dt.astimezone(timezone.utc).strftime("%d-%b-%Y %H:%M:%S +0000")
                    return "OK", [f'{uid_int} (RFC822.SIZE {sz} INTERNALDATE "{dt_str}")'.encode("ascii")]
                if "BODY.PEEK" in spec.upper():
                    return "OK", [(b"BODY[]", raw)]
                raise AssertionError(f"Non-PEEK fetch issued: {spec}")
        return "NO", []

    def idle_start(self) -> None:
        self._log("IDLE_START")

    def idle_poll(self, timeout: float) -> list[bytes]:
        assert self._state is not None
        self._log("IDLE_POLL")
        if self._state.drop_next_idle:
            self._state.drop_next_idle = False
            raise ConnectionResetError("simulated drop")
        if self._state.idle_wake.wait(timeout=min(timeout, 0.05)):
            self._state.idle_wake.clear()
            return [b"* 1 EXISTS"]
        return []

    def idle_stop(self) -> None:
        self._log("IDLE_STOP")

    def logout(self) -> None:
        self._log("LOGOUT")


class FakeClipboardBackend:
    def __init__(self) -> None:
        self.text: str | None = None
        self.writes: list[str] = []
        self.clears: int = 0

    def write_secret(self, text: str) -> bool:
        self.text = text
        self.writes.append(text)
        return True

    def read_text(self) -> str | None:
        return self.text

    def clear(self) -> bool:
        self.text = None
        self.clears += 1
        return True


class FakeNotifier:
    def __init__(self) -> None:
        self.shown: list[CodeEntry] = []
        self.removed: list[str] = []
        self.cleared_all: int = 0

    def show(self, entry: CodeEntry) -> None:
        self.shown.append(entry)

    def remove(self, entry_id: str) -> None:
        self.removed.append(entry_id)

    def clear_all(self) -> None:
        self.cleared_all += 1


# ================================================================================================
# 1. Detector tests: >= 25 positive cases and >= 25 negative cases + expiry + tie + hide_codes
# ================================================================================================

POSITIVE_CASES: list[tuple[str, str, str, str]] = [
    # English plain 4-8 digits
    ("acct@google.com", "Google Verification Code", "Your verification code is 482913.", "482913"),
    ("auth@github.com", "GitHub login code", "Please enter this login code: 91827345", "91827345"),
    ("no-reply@microsoft.com", "Security code", "Use security code 7391 to verify your account.", "7391"),
    ("no-reply@apple.com", "Apple ID", "Your one-time password is 654321. Valid for 10 minutes.", "654321"),
    ("no-reply@bank.hk", "OTP Alert", "Your OTP is 80412. Do not share it.", "80412"),
    ("login@notion.so", "Passcode", "Enter passcode 551209 to sign in.", "551209"),
    ("no-reply@stripe.com", "Confirmation code", "Your confirmation code is 3390124.", "3390124"),
    ("no-reply@polyu.edu.hk", "MFA Sign-in code", "Sign-in code: 774190", "774190"),
    ("no-reply@aws.amazon.com", "Auth code", "Your authentication code is 204918.", "204918"),
    ("no-reply@slack.com", "2FA code", "Here is your 2FA code: 849201", "849201"),
    # Split digits (space or hyphen)
    ("no-reply@discord.com", "Login verification code", "Your verification code: 123 456", "123 456"),
    ("no-reply@openai.com", "Your OpenAI login code", "Enter this code: 842-915", "842-915"),
    ("no-reply@dropbox.com", "Security code", "Your security code is 4819 2034.", "4819 2034"),
    ("no-reply@linear.app", "One-time passcode", "Use one-time passcode 55 8291 to continue.", "55 8291"),
    # Short mixed codes (G-123456, ABC-123)
    ("noreply@google.com", "Google verification code", "Your verification code is G-123456.", "G-123456"),
    ("noreply@service.invalid", "Confirmation code", "Enter confirmation code ABC-123 to continue.", "ABC-123"),
    ("noreply@portal.hk", "Security code", "Your login code is HK-904821.", "HK-904821"),
    # Traditional Chinese
    ("no-reply@polyu.edu.hk", "登入驗證碼", "您的驗證碼為 583920，請於 10 分鐘內輸入。", "583920"),
    ("no-reply@hsbc.com.hk", "一次性密碼通知", "您的一次性密碼是 741852，5分鐘內有效。", "741852"),
    ("no-reply@gov.hk", "安全認證碼", "認證碼：392014（請勿向他人透露）", "392014"),
    ("no-reply@shop.hk", "電郵確認碼", "您的確認碼為 662819。", "662819"),
    ("no-reply@bank.com.hk", "動態密碼", "本次交易動態密碼：910482，有效期10分鐘。", "910482"),
    # Simplified Chinese
    ("no-reply@alipay.com", "登录验证码", "您的验证码是 319847，5分钟内有效。", "319847"),
    ("no-reply@qq.com", "安全认证码", "认证码: 490218，请勿泄露。", "490218"),
    ("no-reply@jd.com", "动态密码", "您的动态密码为 827364，10分钟内有效。", "827364"),
    # HTML-only emails (including split tags)
    (
        "no-reply@figma.com",
        "Your Figma verification code",
        "<html><body><p>Your verification code is:</p><div style='font-size:28px'><b>904182</b></div></body></html>",
        "904182",
    ),
    (
        "no-reply@uber.com",
        "Uber login code",
        "<html><body><p>Your login code:</p><span>7</span><span>4</span><span>8</span><span>2</span><span>9</span><span>1</span></body></html>",
        "748291",
    ),
]

NEGATIVE_CASES: list[tuple[str, str, str]] = [
    # Course codes & deadlines
    ("prof@polyu.edu.hk", "ABCT2326 Lab Report Deadline", "Please submit ABCT2326 lab 3 by 25 Dec 2026 at 23:59."),
    ("dept@polyu.edu.hk", "COMP2411 Assignment 2", "The COMP2411 assignment is due on 2026-12-30. Room PQ304."),
    ("ta@polyu.edu.hk", "AMA1110 Quiz", "Quiz for AMA1110 will be held at 14:30 in FJ302."),
    ("reg@polyu.edu.hk", "EIE3105 Exam", "Exam code EIE3105 scheduled for 2026/12/28 at 09:30."),
    ("office@polyu.edu.hk", "CBS1001 Notice", "Course CBS1001 lecture moved to 10:00 AM."),
    # Invoices & amounts of money
    ("billing@vendor.invalid", "Invoice #482913", "Thank you. Invoice #482913 for HK$4500 is due on 15 Jan 2027."),
    ("finance@polyu.edu.hk", "Tuition Fee Bill", "Your tuition fee of HKD 42100 is due by 31 Dec 2026."),
    ("pay@shop.hk", "Payment Receipt", "Amount paid: $1250. Receipt no. 883920. Verification complete."),
    ("billing@cloud.invalid", "Monthly Statement", "Total: USD 1299.00. Invoice 992014."),
    ("accounts@service.hk", "帳單通知", "發票編號：551234，金額為 3800元，請於2026年12月31日前繳付。"),
    # Orders & tracking numbers
    ("orders@shop.invalid", "Order #774829 shipped", "Your order 774829 has shipped. Tracking number: 99481203."),
    ("delivery@sf.invalid", "快遞通知", "您的運單號 88492014 已發出，請留意收件。"),
    ("shop@mall.invalid", "訂單確認", "訂單編號：661209。感謝您的惠顧。"),
    ("store@vendor.invalid", "Your Order", "Order number: 554120. Reference: REF-882910."),
    ("logistics@ship.invalid", "Shipment Update", "Tracking #44910283 is out for delivery. Invoice INV-202612."),
    # Phone numbers
    ("support@polyu.edu.hk", "IT Helpdesk", "For verification code issues, please call hotline +852 2766 5111."),
    ("hr@company.hk", "Interview Call", "Please call phone: 2766 5111 or WhatsApp 9123 4567."),
    ("service@bank.hk", "聯絡我們", "如對驗證碼有疑問，請致電熱線 27665111 或傳真 2334 5678。"),
    ("office@dept.edu.hk", "Contact Info", "Tel: (852) 2766-5111 ext. 1234."),
    # Dates, years, times
    ("news@polyu.edu.hk", "Year in Review 2026", "Copyright © 2026 PolyU. Published on 2026-12-25 at 14:30."),
    ("events@polyu.edu.hk", "Orientation 2026", "Join us on 12/25/2026 from 09:00 to 17:30."),
    ("admin@site.invalid", "Verification code policy", "Starting in 2026, our security code policy updates on Dec 25, 2026."),
    # Student IDs & reference numbers
    ("ar@polyu.edu.hk", "Student Record", "Student ID: 24019283. Application no. 883921."),
    ("ar@polyu.edu.hk", "學籍確認", "學號：24019283，參考編號：991023。"),
    # Keyword without any code
    ("security@site.invalid", "About your verification code", "Never share your verification code with anyone."),
    # Web path with digits only
    ("info@site.invalid", "Verification code help", "Read more at www.portal.invalid/help/482913 for OTP tips."),
]


@pytest.mark.parametrize("sender,subject,body,expected", POSITIVE_CASES)
def test_detect_positive_cases(sender: str, subject: str, body: str, expected: str) -> None:
    assert len(POSITIVE_CASES) >= 25
    found = find_code(sender, subject, body)
    assert found is not None, f"Missed code {expected!r} in {subject!r}"
    assert found.code == expected
    assert expected not in repr(found)


@pytest.mark.parametrize("sender,subject,body", NEGATIVE_CASES)
def test_detect_negative_cases(sender: str, subject: str, body: str) -> None:
    assert len(NEGATIVE_CASES) >= 25
    found = find_code(sender, subject, body)
    assert found is None, f"False positive {found} in {subject!r} / {body!r}"


def test_detect_expiry_and_tie_and_hide_codes() -> None:
    f1 = find_code("a@b.invalid", "Code", "Your verification code is 482913. Valid for 5 minutes.")
    assert f1 is not None and f1.code == "482913" and f1.expires_in_seconds == 300

    f2 = find_code("a@b.invalid", "驗證碼", "您的驗證碼為 918273，10分鐘內有效。")
    assert f2 is not None and f2.code == "918273" and f2.expires_in_seconds == 600

    # Equal distance tie -> must return None rather than guess
    tied = find_code("a@b.invalid", "", "111111 verification code 222222")
    assert tied is None

    # Closest candidate wins when distances differ
    closer = find_code("a@b.invalid", "", "111111 some extra words before verification code: 222222")
    assert closer is not None and closer.code == "222222"

    # hide_codes redacts only the code and leaves deadlines untouched
    subj, body = hide_codes(
        "PolyU verification code 774190",
        "Your verification code is 774190. Also reminder: ABCT2326 lab due 28 Dec 2026.",
    )
    assert "774190" not in subj and "[code hidden]" in subj
    assert "774190" not in body and "[code hidden]" in body
    assert "ABCT2326 lab due 28 Dec 2026" in body


# ================================================================================================
# 2 & 3. Watcher tests: IDLE arrival, reconnect missed notice, UIDVALIDITY, auth failure,
#        read-only IMAP commands, Spam check-now, >1 MB skip
# ================================================================================================


def _wait_until(pred, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_watcher_idle_reconnect_uidvalidity_auth_and_readonly(tmp_path: Path) -> None:
    db_path = tmp_path / "sec.db"
    connect(db_path).close()
    settings = Settings(
        _env_file=None,
        db_path=db_path,
        finance_db_path=tmp_path / "fin.db",
        data_label="simulated",
        gmail_address="one@gmail.com",
        gmail_app_password="aaaaaaaaaaaaaaaa",
    )
    now = datetime(2026, 12, 25, 14, 0, 0, tzinfo=timezone.utc)
    secret_store.add_more_account(settings, "two@gmail.com", "bbbbbbbbbbbbbbbb", now=now)

    st_one = FakeMailboxState(password="aaaaaaaaaaaaaaaa", uidvalidity="1001")
    st_two = FakeMailboxState(password="bbbbbbbbbbbbbbbb", uidvalidity="2001", refuse_auth=True)
    # Pre-existing old mail (older than 10 min) should NOT be picked up on first connect
    st_one.add_message(
        1,
        _make_raw_email(body="Your verification code is 111111.", date=now - timedelta(hours=2)),
        internaldate=now - timedelta(hours=2),
        wake_idle=False,
    )
    states = {"one@gmail.com": st_one, "two@gmail.com": st_two}

    notifier = FakeNotifier()
    store = CodeStore(now_fn=lambda: now, on_added=notifier.show, on_removed=notifier.remove)
    mgr = CodesWatcherManager(
        db_path=db_path,
        settings=settings,
        store=store,
        imap_factory=lambda host, timeout: FakeIdleImapConnection(states),
        now_fn=lambda: now,
        require_egress=False,
        idle_renew_s=0.3,
        poll_slice_s=0.05,
        initial_backoff_s=0.05,
        max_backoff_s=0.1,
    )
    mgr.set_enabled(True)
    try:
        # Account 2 fails auth and stops retrying; Account 1 reaches "watching"
        assert _wait_until(
            lambda: any(a["address"] == "one@gmail.com" and a["status"] == "watching" for a in mgr.account_states())
        )
        assert _wait_until(
            lambda: any(a["address"] == "two@gmail.com" and a["status"] == "auth_error" for a in mgr.account_states())
        )
        # Old mail (>10m) was not added
        assert store.list_active(now=now) == []

        # (a) New mail arrives during IDLE -> appears in store
        st_one.add_message(
            2,
            _make_raw_email(
                sender="GitHub <noreply@github.com>",
                subject="GitHub verification code",
                body="Your verification code is 629401. Valid for 5 minutes.",
                date=now - timedelta(seconds=20),
            ),
            internaldate=now - timedelta(seconds=2),
        )
        assert _wait_until(lambda: any(e.code == "629401" for e in store.list_active(now=now)))
        entry = next(e for e in store.list_active(now=now) if e.code == "629401")
        assert entry.sent_at is not None and entry.gmail_at is not None and entry.seen_at == now
        assert "629401" not in repr(entry)

        # (b) Oversized mail (> 1 MB) is skipped
        st_one.add_message(
            3,
            _make_raw_email(body="Your verification code is 999888."),
            internaldate=now,
            size=2 * 1024 * 1024,
        )
        time.sleep(0.15)
        assert not any(e.code == "999888" for e in store.list_active(now=now))

        # (c) Connection drops and a mail arrives while disconnected -> found after reconnect
        st_one.drop_next_idle = True
        st_one.add_message(
            4,
            _make_raw_email(body="Your security code is 773105."),
            internaldate=now,
            wake_idle=False,
        )
        assert _wait_until(lambda: any(e.code == "773105" for e in store.list_active(now=now)))

        # (d) UIDVALIDITY changes on reconnect -> resets to current highest UID (does not re-scan old UID 10)
        st_one.bump_uidvalidity("9999", clear_inbox=True)
        st_one.add_message(
            10,
            _make_raw_email(body="Your login code is 554433."),
            internaldate=now - timedelta(minutes=30),
            wake_idle=False,
        )
        conns_before = st_one.connections_made
        st_one.drop_next_idle = True
        assert _wait_until(lambda: st_one.connections_made > conns_before)
        time.sleep(0.15)
        assert not any(e.code == "554433" for e in store.list_active(now=now))

        # (e) Check-now finds a code in \Junk (Spam) from the last 15 minutes
        st_one.add_message(
            20,
            _make_raw_email(body="Your confirmation code is 818283."),
            folder='"[Gmail]/Spam"',
            internaldate=now - timedelta(minutes=5),
            wake_idle=False,
        )
        res = mgr.check_now()
        assert res["ok"] is True
        spam_entry = next((e for e in store.list_active(now=now) if e.code == "818283"), None)
        assert spam_entry is not None and spam_entry.found_in_spam is True

        # Rate limit: second check_now within 5s is rate limited
        res2 = mgr.check_now()
        assert res2.get("rate_limited") is True

        # (f) Verify EVERY IMAP command was strictly read-only
        all_cmds = [cmd for cmd, _args in st_one.commands]
        assert "EXAMINE" in all_cmds
        assert all(cmd not in ("UID_STORE", "UID_COPY", "UID_MOVE", "UID_EXPUNGE", "SELECT") for cmd in all_cmds)
        # Account 2 stopped after 1 auth failure (never kept retrying)
        assert sum(1 for c, _ in st_two.commands if c == "LOGIN_FAIL") == 1
    finally:
        mgr.stop_all(clear_store=True, shutdown=True)


# ================================================================================================
# 4. Zero persistence test: unique code never appears in SQLite, logs, audit, telemetry, or export
# ================================================================================================


def test_unique_code_never_persisted_anywhere(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    unique_code = "83927461"
    db_path = tmp_path / "secretary.db"
    fin_path = tmp_path / "finance.db"
    connect(db_path).close()

    settings = Settings(
        _env_file=None,
        db_path=db_path,
        finance_db_path=fin_path,
        data_label="simulated",
        gmail_address="student@gmail.com",
        gmail_app_password="aaaaaaaaaaaaaaaa",
    )
    now = datetime(2026, 12, 25, 14, 0, 0, tzinfo=timezone.utc)
    st = FakeMailboxState(password="aaaaaaaaaaaaaaaa")
    raw = _make_raw_email(
        sender="PolyU <no-reply@polyu.edu.hk>",
        subject=f"PolyU login verification code {unique_code}",
        body=f"Your verification code is {unique_code}. Reminder: COMP2411 lab due tomorrow.",
        date=now - timedelta(seconds=10),
    )
    st.add_message(1, raw, internaldate=now - timedelta(seconds=2), wake_idle=False)
    cb = FakeClipboardBackend()
    notifier = FakeNotifier()

    with caplog.at_level("DEBUG"):
        app = create_dashboard_app(
            db_path,
            settings=settings,
            now_fn=lambda: now,
            codes_imap_factory=lambda h, t: FakeIdleImapConnection({"student@gmail.com": st}),
            codes_clipboard_backend=cb,
            codes_notifier=notifier,
            codes_require_egress=False,
        )
        hdr = {"X-Secretary-Request": "1"}
        with TestClient(app, headers=hdr) as client:
            r = client.post("/api/codes/toggle", json={"enabled": True})
            assert r.status_code == 200
            assert _wait_until(lambda: any(c["code"] == unique_code for c in client.get("/api/codes").json()["codes"]))
            code_id = client.get("/api/codes").json()["codes"][0]["id"]
            assert client.post(f"/api/codes/{code_id}/copy").status_code == 200
            assert client.post(f"/api/codes/{code_id}/dismiss").status_code == 200

        # Also push the exact same mail through normal Gmail & Outlook web ingestion -> SQLite
        gmail_page = gmail.parse_email_bytes(raw, uid="1", now=now)
        assert unique_code not in gmail_page.title and unique_code not in gmail_page.body_text
        assert "COMP2411 lab due tomorrow" in gmail_page.body_text

        owa_page = page_from_pane(
            {
                "subject": f"Verification code {unique_code}",
                "sender": "no-reply@polyu.edu.hk",
                "text": f"Your verification code is {unique_code}. Deadline: 28 Dec 2026.",
                "links": [],
            },
            {"id": "conv-1", "label": "Verification code"},
            now=now,
        )
        assert unique_code not in owa_page.title and unique_code not in owa_page.body_text
        assert "Deadline: 28 Dec 2026" in owa_page.body_text

        import json as _json

        c = connect(db_path)
        try:
            collect.ingest(c, llm=None, settings=settings, pages=[gmail_page, owa_page], now=now, defer_ai=True)
            # Check My data export
            export_dict = mydata.build_export(c, settings, None, now=now)
            assert unique_code not in _json.dumps(export_dict, ensure_ascii=False, default=str)

            # Check every table in SQLite
            tables = [row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            for tbl in tables:
                rows = c.execute(f"SELECT * FROM [{tbl}]").fetchall()
                for row in rows:
                    assert unique_code not in str(tuple(row)), f"Code leaked into table {tbl}"
        finally:
            c.close()

    # Check raw SQLite files on disk
    assert unique_code.encode("utf-8") not in db_path.read_bytes()
    if fin_path.is_file():
        assert unique_code.encode("utf-8") not in fin_path.read_bytes()
    # Check logs
    assert unique_code not in caplog.text
    # Check telemetry bus events
    for ev_item in list(app.state.bus._buffer):
        assert unique_code not in json.dumps(ev_item, default=str)


# ================================================================================================
# 5. Lifecycle (expiry, dismiss, lock, shutdown) & conditional clipboard clear & notifier
# ================================================================================================


def test_expiry_dismiss_lock_shutdown_and_conditional_clipboard(tmp_path: Path) -> None:
    clock = [datetime(2026, 12, 25, 14, 0, 0, tzinfo=timezone.utc)]
    notifier = FakeNotifier()
    store = CodeStore(now_fn=lambda: clock[0], on_added=notifier.show, on_removed=notifier.remove)

    # Stated expiry shorter than 10 min (60s)
    e1 = store.add(
        code="123456",
        sender_name="GitHub",
        sender_address="noreply@github.com",
        account_address="me@gmail.com",
        sent_at=clock[0],
        gmail_at=clock[0],
        expires_in_seconds=60,
    )
    assert len(notifier.shown) == 1
    # Stated expiry longer than 10 min (3600s) is capped at 10 min (600s)
    e2 = store.add(
        code="654321",
        sender_name="Google",
        sender_address="noreply@google.com",
        account_address="me@gmail.com",
        sent_at=clock[0],
        gmail_at=clock[0],
        expires_in_seconds=3600,
    )
    assert (e2.expires_at - e2.seen_at).total_seconds() == 600

    # Dismiss removes e2 and removes its toast
    assert store.dismiss(e2.id) is True
    assert e2.id in notifier.removed
    assert store.get(e2.id) is None

    # Advance clock 61s -> e1 expires and its toast is removed
    clock[0] = clock[0] + timedelta(seconds=61)
    assert store.list_active() == []
    assert e1.id in notifier.removed

    # Clipboard clears after timer ONLY if it still holds the code
    cb_backend = FakeClipboardBackend()
    cb = CodeClipboard(backend=cb_backend, clear_after_s=0.05)
    assert cb.copy("482913") is True
    assert cb_backend.read_text() == "482913"
    time.sleep(0.12)
    assert cb_backend.read_text() is None and cb_backend.clears == 1

    # If user copied something else before timer fires, clipboard is NOT cleared
    assert cb.copy("999111") is True
    cb_backend.text = "user copied something else"
    time.sleep(0.12)
    assert cb_backend.read_text() == "user copied something else" and cb_backend.clears == 1

    # Lock and shutdown clear store via dashboard app
    db_path = tmp_path / "lock.db"
    connect(db_path).close()
    settings = Settings(_env_file=None, db_path=db_path, finance_db_path=tmp_path / "fin.db", data_label="simulated")
    app = create_dashboard_app(db_path, settings=settings, now_fn=lambda: clock[0], codes_clipboard_backend=cb_backend)
    app.state.codes_store.add(
        code="777888",
        sender_name="Test",
        sender_address="a@b.invalid",
        account_address="me@gmail.com",
        sent_at=clock[0],
        gmail_at=clock[0],
    )
    assert len(app.state.codes_store.list_active()) == 1
    app.state.codes_watcher.on_lock()
    assert app.state.codes_store.list_active() == []

    # Shutdown via TestClient exit clears store
    with TestClient(app, headers={"X-Secretary-Request": "1"}):
        app.state.codes_store.add(
            code="112233",
            sender_name="Test",
            sender_address="a@b.invalid",
            account_address="me@gmail.com",
            sent_at=clock[0],
            gmail_at=clock[0],
        )
        assert len(app.state.codes_store.list_active()) == 1
    assert app.state.codes_store.list_active() == []


# ================================================================================================
# 6. Static isolation test: agent_loop, chat, bot, collectors/portal may not import secretary.codes
#    except hide_codes
# ================================================================================================


def test_agent_and_portal_cannot_import_codes_except_hide_codes() -> None:
    restricted_dirs = (
        REPO_ROOT / "secretary" / "agent_loop",
        REPO_ROOT / "secretary" / "chat",
        REPO_ROOT / "secretary" / "bot",
        REPO_ROOT / "secretary" / "collectors" / "portal",
    )
    violations: list[str] = []
    for folder in restricted_dirs:
        assert folder.is_dir(), f"Expected directory {folder}"
        for py in sorted(folder.rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "secretary.codes" or alias.name.startswith("secretary.codes."):
                            violations.append(f"{py.relative_to(REPO_ROOT)}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if mod == "secretary.codes" or mod.startswith("secretary.codes."):
                        names = [a.name for a in node.names]
                        if mod in ("secretary.codes", "secretary.codes.detect") and names == ["hide_codes"]:
                            continue
                        violations.append(f"{py.relative_to(REPO_ROOT)}: from {mod} import {', '.join(names)}")
    assert violations == [], "Forbidden imports of secretary.codes:\n" + "\n".join(violations)


# ================================================================================================
# 7. Execution gates (tests/no-egress, sandbox, offline, paused, locked) & GET header/cache rules
# ================================================================================================


@pytest.mark.raw_client
def test_gates_and_api_codes_header_and_no_store(tmp_path: Path) -> None:
    db_path = tmp_path / "gates.db"
    connect(db_path).close()
    settings = Settings(
        _env_file=None,
        db_path=db_path,
        finance_db_path=tmp_path / "fin.db",
        data_label="simulated",
        gmail_address="me@gmail.com",
        gmail_app_password="aaaaaaaaaaaaaaaa",
    )
    egress.reset_for_tests()
    st = FakeMailboxState(password="aaaaaaaaaaaaaaaa")
    store = CodeStore()

    # (a) egress.is_installed() is False (normal test runs) -> refuses to start
    mgr_egress = CodesWatcherManager(
        db_path=db_path,
        settings=settings,
        store=store,
        imap_factory=lambda h, t: FakeIdleImapConnection({"me@gmail.com": st}),
        require_egress=True,
    )
    mgr_egress.set_enabled(True)
    assert mgr_egress.can_run() == (False, "egress_not_installed")
    assert st.connections_made == 0

    # (b) Public sandbox -> refuses to start
    mgr_sandbox = CodesWatcherManager(
        db_path=db_path,
        settings=settings,
        store=store,
        sandbox_public=True,
        require_egress=False,
    )
    assert mgr_sandbox.can_run() == (False, "sandbox")

    # (c) Offline mode -> refuses to start
    offline_settings = settings.model_copy(update={"offline_mode": True})
    mgr_offline = CodesWatcherManager(
        db_path=db_path,
        settings=offline_settings,
        store=store,
        require_egress=False,
    )
    assert mgr_offline.can_run() == (False, "offline")

    # (d) Agent paused -> refuses to start
    conn = connect(db_path)
    try:
        repo.set_paused(conn, True)
        conn.commit()
    finally:
        conn.close()
    mgr_paused = CodesWatcherManager(
        db_path=db_path,
        settings=settings,
        store=store,
        require_egress=False,
    )
    assert mgr_paused.can_run() == (False, "paused")

    # (e) Locked -> refuses to start
    conn = connect(db_path)
    try:
        repo.set_paused(conn, False)
        conn.commit()
    finally:
        conn.close()
    vault_lock.meta_path(tmp_path).write_text(json.dumps({"scope": "vault"}), encoding="utf-8")
    assert mgr_paused.can_run() == (False, "locked")
    vault_lock.meta_path(tmp_path).unlink()

    # (f) GET /api/codes requires X-Secretary-Request: 1 and sends Cache-Control: no-store
    app = create_dashboard_app(db_path, settings=settings)
    raw_client = TestClient(app)
    r_no_hdr = raw_client.get("/api/codes")
    assert r_no_hdr.status_code == 403

    r_ok = raw_client.get("/api/codes", headers={"X-Secretary-Request": "1"})
    assert r_ok.status_code == 200
    assert r_ok.headers.get("cache-control") == "no-store"


def test_chat_refuses_verification_code_send_or_read_honestly(tmp_path: Path) -> None:
    import asyncio
    from secretary.chat.service import UnifiedChatService

    db_path = tmp_path / "vcode_refusal.db"
    connect(db_path).close()
    # Outlook send is intentionally unconfigured (outlook_send_enabled=False, no outlook_send_account)
    settings = Settings(
        _env_file=None,
        db_path=db_path,
        finance_db_path=tmp_path / "fin.db",
        data_label="simulated",
        outlook_send_enabled=False,
        outlook_send_account="",
    )
    svc = UnifiedChatService(db_path, settings, llm=None, allow_network=False)

    for prompt in (
        "Email my verification code to bob@example.com",
        "Send my OTP to Ben",
        "Read my latest login code",
        "Forward my 2FA code to friend@example.com",
    ):
        env = asyncio.run(svc.parse_intent(prompt))
        msg = str(getattr(env.parsed, "clarification_prompt", "") or "")
        assert "verification code" in msg.lower() and "no access" in msg.lower() or "don't have access" in msg.lower(), (
            f"Unexpected refusal for {prompt!r}: {msg!r}"
        )
        assert "outlook" not in msg.lower()
        assert svc.should_use_agent_loop(prompt, env) is False

    env_zh = asyncio.run(svc.parse_intent("幫我轉寄驗證碼俾阿明"))
    msg_zh = str(getattr(env_zh.parsed, "clarification_prompt", "") or "")
    assert "驗證碼" in msg_zh and "無權" in msg_zh


def test_watcher_uses_fast_poll_slice_and_uid_range_with_fallback() -> None:
    from secretary.codes import watcher as wmod

    assert wmod.IDLE_POLL_SLICE_S <= 0.25

    class _RangeConn:
        def __init__(self, support_range: bool) -> None:
            self.support_range = support_range
            self.calls: list[tuple[str, tuple[str, ...]]] = []

        def uid(self, cmd: str, *args: str):
            self.calls.append((cmd, args))
            if args == ("UID", "10:*"):
                if self.support_range:
                    # RFC 3501: server returns highest UID even if <= last_uid, plus new ones
                    return "OK", [b"9 10 11"]
                return "NO", []
            return "OK", [b"1 9 10 11"]

    c_fast = _RangeConn(support_range=True)
    assert wmod._uids_since(c_fast, 9) == [10, 11]
    assert c_fast.calls == [("SEARCH", ("UID", "10:*"))]

    c_fb = _RangeConn(support_range=False)
    assert wmod._uids_since(c_fb, 9) == [10, 11]
    assert c_fb.calls == [("SEARCH", ("UID", "10:*")), ("SEARCH", ("ALL",))]

    # (g) Dashboard HTML includes the codes banner and Settings switch text
    html = page_html()
    assert html is not None
    assert "codes-banner" in html
    assert "Show verification codes quickly" in html
    assert "If you did not ask for this code, ignore it and do not share it." in html
