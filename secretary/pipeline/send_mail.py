"""T2S: send one owner-approved email through classic Outlook on this PC.

Only `chat/service.py` calls this, and only after `/api/approvals/confirm` has verified a signed,
single-use approval token covering the exact From account, To, Cc, subject and body. Nothing
else in the agent (collectors, digest, scheduler, AgentGraph, Discord bot) imports this module;
`tests/test_email_send.py` checks that.

- Classic Outlook is driven over COM (`pywin32`). It uses the account already signed in to
  Outlook, so the agent never sees or stores a mail password. New Outlook has no COM interface.
- The message is plain text, at most 3 recipients (To + Cc), no Bcc, no attachments.
- Errors are reported by exception type only, never with message content.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal, Protocol

MAX_RECIPIENTS = 3
MAX_SUBJECT_CHARS = 200
MAX_BODY_CHARS = 5000
# A plain address: no display names, quotes, angle brackets, commas or semicolons, so one
# string is always exactly one recipient in Outlook's To/Cc fields.
EMAIL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}")
_FULL_EMAIL_RE = re.compile(rf"^{EMAIL_RE.pattern}$")


class EmailValidationError(ValueError):
    """The message breaks a send rule; nothing is sent."""


def is_plain_address(addr: str) -> bool:
    return bool(_FULL_EMAIL_RE.match(addr or "")) and ".." not in addr


@dataclass(frozen=True)
class OutgoingEmail:
    from_account: str
    to: tuple[str, ...]
    cc: tuple[str, ...]
    subject: str
    body: str

    def validate(self) -> OutgoingEmail:
        if not is_plain_address(self.from_account):
            raise EmailValidationError("the From account is not a plain email address")
        if not self.to:
            raise EmailValidationError("no recipient")
        everyone = list(self.to) + list(self.cc)
        if len(everyone) > MAX_RECIPIENTS:
            raise EmailValidationError(f"more than {MAX_RECIPIENTS} recipients")
        if len({a.lower() for a in everyone}) != len(everyone):
            raise EmailValidationError("a recipient is listed twice")
        for addr in everyone:
            if not is_plain_address(addr):
                raise EmailValidationError("a recipient is not a plain email address")
        if not self.subject.strip() or len(self.subject) > MAX_SUBJECT_CHARS:
            raise EmailValidationError("the subject is empty or too long")
        if any(ch in self.subject for ch in "\r\n\x00"):
            raise EmailValidationError("line break in the subject")  # header injection
        if not self.body.strip() or len(self.body) > MAX_BODY_CHARS or "\x00" in self.body:
            raise EmailValidationError("the body is empty or too long")
        return self

    @property
    def body_sha256(self) -> str:
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()

    def as_signed_fields(self) -> dict[str, object]:
        """What the approval token covers and the card shows, unchanged."""
        return {"from": self.from_account, "to": list(self.to), "cc": list(self.cc),
                "subject": self.subject, "body": self.body}

    @classmethod
    def from_signed_fields(cls, email: dict[str, object]) -> OutgoingEmail:
        return cls(
            from_account=str(email.get("from") or ""),
            to=tuple(str(a) for a in (email.get("to") or [])),  # type: ignore[union-attr]
            cc=tuple(str(a) for a in (email.get("cc") or [])),  # type: ignore[union-attr]
            subject=str(email.get("subject") or ""),
            body=str(email.get("body") or ""),
        ).validate()


class MailClient(Protocol):
    """What the agent needs from a mail program. Tests pass a fake; nothing touches a mailbox."""

    def send(self, msg: OutgoingEmail) -> None: ...
    def save_draft(self, msg: OutgoingEmail) -> None: ...


class OutlookUnavailableError(RuntimeError):
    """pywin32 or classic Outlook is missing, or the configured account is not in Outlook."""


class OutlookComClient:
    """Classic Outlook over COM. Each call runs on the caller's thread with its own COM init."""

    def _new_item(self, msg: OutgoingEmail):
        try:
            import pythoncom  # noqa: F401  (pywin32)
            import win32com.client
        except ImportError as exc:  # pragma: no cover - depends on the machine
            raise OutlookUnavailableError("pywin32 is not installed") from exc
        app = win32com.client.Dispatch("Outlook.Application")
        account = None
        for i in range(1, app.Session.Accounts.Count + 1):
            acc = app.Session.Accounts.Item(i)
            if str(acc.SmtpAddress).strip().lower() == msg.from_account.lower():
                account = acc
                break
        if account is None:
            raise OutlookUnavailableError("the configured account is not signed in to classic Outlook")
        mail = app.CreateItem(0)  # olMailItem
        mail.To = "; ".join(msg.to)
        mail.CC = "; ".join(msg.cc)
        mail.Subject = msg.subject
        mail.Body = msg.body
        try:
            mail.SendUsingAccount = account
        except Exception:  # pragma: no cover - late-bound property put on some pywin32 builds
            mail._oleobj_.Invoke(64209, 0, 8, 0, account)  # DISPID of SendUsingAccount
        chosen = getattr(mail.SendUsingAccount, "SmtpAddress", "") or ""
        if str(chosen).strip().lower() != msg.from_account.lower():
            mail.Delete()
            raise OutlookUnavailableError("Outlook did not accept the From account")
        return mail

    def _run(self, msg: OutgoingEmail, op: Literal["send", "save"]) -> None:  # pragma: no cover
        try:
            import pythoncom
        except ImportError as exc:
            raise OutlookUnavailableError("pywin32 is not installed") from exc
        pythoncom.CoInitialize()  # runs in a worker thread (asyncio.to_thread)
        try:
            mail = self._new_item(msg)
            if op == "send":
                mail.Send()
            else:
                mail.Save()
        finally:
            pythoncom.CoUninitialize()

    def send(self, msg: OutgoingEmail) -> None:  # pragma: no cover - needs real Outlook
        self._run(msg, "send")

    def save_draft(self, msg: OutgoingEmail) -> None:  # pragma: no cover - needs real Outlook
        self._run(msg, "save")

    def reconcile(self, msg: OutgoingEmail, *, window_seconds: int = 300) -> Literal["sent", "not_sent", "unknown"]:  # pragma: no cover - needs real Outlook
        """Check classic Outlook Sent Items for a recently sent copy matching subject and recipients.
        Returns 'unknown' on any COM error so the caller never retries blindly."""
        try:
            import pythoncom
            import win32com.client
            from datetime import datetime, timedelta, timezone
        except ImportError:
            return "unknown"
        pythoncom.CoInitialize()
        try:
            app = win32com.client.Dispatch("Outlook.Application")
            ns = app.GetNamespace("MAPI")
            sent_folder = ns.GetDefaultFolder(5)  # olFolderSentMail
            items = sent_folder.Items
            items.Sort("[SentOn]", True)
            cutoff = datetime.now(timezone.utc) - timedelta(seconds=window_seconds)
            want_to = {a.lower() for a in msg.to}
            checked = 0
            for item in items:
                if checked >= 25:
                    break
                checked += 1
                try:
                    sent_dt = com_time_to_utc(item.SentOn)
                    if sent_dt is not None and sent_dt < cutoff:
                        break
                    if str(getattr(item, "Subject", "") or "") == msg.subject:
                        got_to = {a.lower() for a in EMAIL_RE.findall(str(getattr(item, "To", "") or ""))}
                        if want_to and want_to <= got_to:
                            return "sent"
                except Exception:
                    continue
            return "not_sent"
        except Exception:
            return "unknown"
        finally:
            pythoncom.CoUninitialize()


def com_time_to_utc(value) -> "datetime | None":  # noqa: ANN001 - a pywintypes datetime or None
    """Outlook's SentOn as UTC. pywin32 may hand back an aware time (then convert it) or a naive one,
    which is this PC's local clock (then read it as local, never as UTC: in Hong Kong that would be
    8 hours off and an older mail with the same subject could be taken for the one just sent)."""
    from datetime import datetime as _dt, timezone as _tz
    if value is None:
        return None
    try:
        naive = _dt(value.year, value.month, value.day, value.hour, value.minute, value.second)
    except (AttributeError, TypeError, ValueError):
        return None
    tzinfo = getattr(value, "tzinfo", None)
    if tzinfo is not None:
        try:
            return naive.replace(tzinfo=tzinfo).astimezone(_tz.utc)
        except (TypeError, ValueError, OverflowError):
            return None
    return naive.astimezone(_tz.utc)  # naive = local time


@dataclass(frozen=True)
class DeliveryResult:
    status: Literal["sent", "saved_to_drafts", "uncertain", "failed"]
    error_type: str | None = None


class OutlookWebClient:
    """Outlook on the web inside the owner's signed-in Agent Chrome (no COM / pywin32 needed)."""

    def __init__(self, cdp_url: str = "http://127.0.0.1:9333") -> None:
        self.cdp_url = cdp_url

    def _compose(self, msg: OutgoingEmail, op: Literal["send", "save"]) -> None:
        from secretary.collectors import cdp
        from secretary.collectors.sites import OUTLOOK_HOSTS
        from secretary.safety.allowlist import read_url

        try:
            with cdp.connect_cdp(self.cdp_url) as browser:
                target_page = None
                for ctx in browser.contexts:
                    for pg in ctx.pages:
                        url = str(getattr(pg, "url", "") or "")
                        host = read_url(url)[1]
                        if host not in OUTLOOK_HOSTS or not cdp.tab_answers(pg):
                            continue
                        try:
                            title, html = pg.title(), pg.content()
                        except Exception:  # noqa: BLE001
                            continue
                        if cdp.page_signin_verdict(url, title or "", html or "") == "signed_in":
                            target_page = pg
                            break
                    if target_page is not None:
                        break
                if target_page is None:
                    raise OutlookUnavailableError("Outlook is not signed in in Agent Chrome")

                target_page.bring_to_front()
                new_btn = target_page.locator('button[aria-label="New mail"], button[aria-label="新郵件"]').first
                new_btn.click(timeout=10_000)

                to_box = target_page.locator(
                    'div[role="textbox"][aria-label="To"], div[aria-label="To"][contenteditable="true"], '
                    'input[aria-label="To"], div[role="textbox"][aria-label="收件者"]'
                ).first
                to_box.wait_for(state="visible", timeout=10_000)
                to_box.click()
                for addr in msg.to:
                    target_page.keyboard.type(addr)
                    target_page.keyboard.press("Enter")

                if msg.cc:
                    cc_btn = target_page.locator('button[aria-label="Cc"], button[aria-label="副本"]').first
                    cc_box = target_page.locator(
                        'div[role="textbox"][aria-label="Cc"], div[aria-label="Cc"][contenteditable="true"], '
                        'input[aria-label="Cc"], div[role="textbox"][aria-label="副本"]'
                    ).first
                    if cc_box.count() == 0 and cc_btn.count() > 0:
                        cc_btn.click(timeout=5_000)
                    cc_box.wait_for(state="visible", timeout=5_000)
                    cc_box.click()
                    for addr in msg.cc:
                        target_page.keyboard.type(addr)
                        target_page.keyboard.press("Enter")

                subj = target_page.locator(
                    'input[aria-label*="subject" i], input[placeholder*="subject" i], input[aria-label*="主旨"]'
                ).first
                subj.wait_for(state="visible", timeout=5_000)
                subj.fill(msg.subject)

                body_box = target_page.locator(
                    'div[role="textbox"][aria-label*="Message body" i], '
                    'div[role="textbox"][aria-label*="郵件內文"], '
                    'div[contenteditable="true"][aria-label*="Message body" i]'
                ).first
                body_box.wait_for(state="visible", timeout=5_000)
                body_box.click()
                target_page.keyboard.insert_text(msg.body)

                if op == "send":
                    send_btn = target_page.locator(
                        'button[aria-label^="Send"], button[title^="Send"], button[aria-label^="傳送"]'
                    ).first
                    send_btn.click(timeout=10_000)
                else:
                    target_page.keyboard.press("Control+s")
                target_page.wait_for_timeout(1500)
        except OutlookUnavailableError:
            raise
        except Exception as exc:
            raise OutlookUnavailableError(f"Outlook Web compose failed ({type(exc).__name__})") from exc

    def send(self, msg: OutgoingEmail) -> None:
        self._compose(msg, "send")

    def save_draft(self, msg: OutgoingEmail) -> None:
        self._compose(msg, "save")


class AutoOutlookClient:
    """Prefer signed-in Outlook on the web in Agent Chrome; fall back to classic Outlook COM."""

    def __init__(self, cdp_url: str = "http://127.0.0.1:9333") -> None:
        self.web = OutlookWebClient(cdp_url)
        self.com = OutlookComClient()

    def send(self, msg: OutgoingEmail) -> None:
        try:
            self.web.send(msg)
        except OutlookUnavailableError:
            self.com.send(msg)

    def save_draft(self, msg: OutgoingEmail) -> None:
        try:
            self.web.save_draft(msg)
        except OutlookUnavailableError:
            self.com.save_draft(msg)


def deliver(msg: OutgoingEmail, *, mode: Literal["drafts", "send"], client: MailClient) -> DeliveryResult:
    """Send (or save to Drafts) the already-approved message. Never retries a send: if sending
    raises and the client supports `reconcile`, check actual state first (NVIDIA Control #3) so
    we never save a duplicate draft or misreport an already-sent email as failed."""
    msg.validate()
    if mode == "drafts":
        try:
            client.save_draft(msg)
            return DeliveryResult("saved_to_drafts")
        except Exception as exc:
            return DeliveryResult("failed", type(exc).__name__)
    try:
        client.send(msg)
        return DeliveryResult("sent")
    except Exception as exc:
        send_error = type(exc).__name__
    reconcile = getattr(client, "reconcile", None)
    if callable(reconcile):
        try:
            state = reconcile(msg)
        except Exception:
            state = "unknown"
        if state == "sent":
            return DeliveryResult("sent", send_error)
        if state == "unknown":
            return DeliveryResult("uncertain", send_error)
    try:
        client.save_draft(msg)
        return DeliveryResult("saved_to_drafts", send_error)
    except Exception:
        return DeliveryResult("failed", send_error)
