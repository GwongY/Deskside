"""python -m secretary [--now ISO] collect|digest|bot|eval|doctor|dashboard|privacy-report"""
from __future__ import annotations

import argparse
import logging
import shutil
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from secretary.procutil import NO_WINDOW, frozen
from secretary.bot.discord_bot import run_bot
from secretary.bot.commands import cmd_digest
from secretary.config import Settings
from secretary.llm.client import is_local
from secretary.llm.factory import make_llm
from secretary.pipeline.collect import collect_all
from secretary.store import repo
from secretary.store.db import connect
from secretary.store.instance_lock import DatabaseInUse, acquire_db_lock


def _now(arg: str | None, settings: Settings) -> datetime:
    if not arg:
        return datetime.now(settings.tz)
    dt = datetime.fromisoformat(arg)
    return dt if dt.tzinfo else dt.replace(tzinfo=settings.tz)


def _tcp_open(host: str, port: int, timeout_s: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def _parse_host_port(url: str, default_port: int) -> tuple[str, int]:
    without_scheme = url.split("://", 1)[-1].split("/", 1)[0]
    if ":" in without_scheme:
        h, p = without_scheme.rsplit(":", 1)
        try:
            return h.strip("[]"), int(p)
        except ValueError:
            return h.strip("[]"), default_port
    return without_scheme.strip("[]"), default_port


def _query_gpu_vram() -> dict[str, Any]:
    if not shutil.which("nvidia-smi"):
        return {"available": False, "detail": "nvidia-smi not found"}
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
            text=True,
            timeout=2.5,
            **NO_WINDOW,  # no console flash when the backend runs as pythonw (desktop app)
        ).strip()
        first = out.splitlines()[0].split(",")
        return {
            "available": True,
            "gpu": first[0].strip(),
            "used_mb": int(first[1].strip()),
            "total_mb": int(first[2].strip()),
        }
    except Exception as exc:
        return {"available": False, "detail": type(exc).__name__}


def _private_cortex_status(settings: Settings, conn: Any) -> dict[str, Any]:
    """Dev repo and notes folder status; folder names only, never absolute paths."""
    dev = settings.dev_repo_path
    dev_exists = bool(dev and Path(dev).is_dir())
    notes = settings.notes_dir
    notes_exists = bool(notes and Path(notes).is_dir())
    indexed = 0
    try:
        indexed = int(conn.execute("SELECT COUNT(*) FROM note_meta").fetchone()[0])
    except Exception:  # noqa: BLE001 - table missing on an odd database: report 0
        indexed = 0
    return {
        "dev_repo": {
            "configured": dev is not None,
            "exists": dev_exists,
            "is_git_repo": dev_exists and (Path(dev) / ".git").exists(),
            "name": Path(dev).name if dev else None,
        },
        "notes": {
            "configured": notes is not None,
            "exists": notes_exists,
            "indexed_count": indexed,
            "name": Path(notes).name if notes else None,
        },
    }


def _site_status(conn: Any, *, cdp_up: bool, site_probe: Any = None) -> list[dict[str, Any]]:
    """Per site: "reachable and signed in", "signed out" or "Chrome not open" (spec section 8).

    Best effort and offline: without a probe it reports the last collect's result for the site (doctor
    never opens a page itself). No site is listed until the student adds one."""
    from secretary.collectors import sites as site_profiles

    try:
        stored = repo.list_sites(conn)
    except Exception:  # noqa: BLE001 - table missing on an odd database: report none
        stored = []
    rows = stored or list(site_profiles.DEFAULT_SITES)
    out = []
    for site in rows:
        if not site.enabled:
            state = "off"
        elif not cdp_up:
            state = "Chrome not open"
        elif site_probe is not None:
            state = str(site_probe(site))
        elif site.last_status == "signed_out":
            state = "signed out"
        elif site.last_status in ("ok", "partial"):
            state = "reachable and signed in (last collect)"
        elif site.last_status == "not_built":
            state = "reader not built yet"
        elif site.last_status:
            state = f"last collect: {site.last_status}"
        else:
            state = "not checked yet (no collect has run)"
        out.append({"name": site.name, "kind": site.kind, "host": site.host, "enabled": site.enabled,
                    "stored": bool(stored), "state": state, "last_run": site.last_run})
    return out


def run_doctor(
    settings: Settings,
    *,
    tcp_probe: Any = _tcp_open,
    gpu_probe: Any = _query_gpu_vram,
    env_path: Path = Path(".env"),
    gitignore_path: Path = Path(".gitignore"),
    site_probe: Any = None,
) -> dict[str, Any]:
    """Run offline-safe local diagnostics across the local model, VRAM, Chrome CDP, .env, and SQLite."""
    llm_host, llm_port = _parse_host_port(settings.llm_base_url, 8080)
    cdp_host, cdp_port = _parse_host_port(settings.chrome_cdp_url, 9333)

    model_local = is_local(settings.llm_base_url)
    model_up = tcp_probe(llm_host, llm_port) if model_local else False
    cdp_up = tcp_probe(cdp_host, cdp_port)
    gpu = gpu_probe()

    in_git_repo = (gitignore_path.parent / ".git").exists()
    if gitignore_path.exists():
        gi_text = gitignore_path.read_text(encoding="utf-8")
        env_ignored = ".env" in gi_text
    else:
        # Outside a git repo (e.g. an installed app in %APPDATA%), there is no repo to leak .env into.
        env_ignored = not in_git_repo
    env_exists = env_path.exists()

    conn = connect(settings.db_path)
    try:
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        chain_ok, chain_n = repo.verify_audit_chain(conn)
        has_fts = "item_fts" in tables
        has_revisions = "item_revision" in tables
        cortex = _private_cortex_status(settings, conn)
        site_rows = _site_status(conn, cdp_up=cdp_up, site_probe=site_probe)
    finally:
        conn.close()

    return {
        "model_server": {
            "local_only": model_local,
            "reachable": model_up,
            "endpoint": settings.llm_base_url,
            "model": settings.llm_model,
        },
        "gpu": gpu,
        "chrome_cdp": {"reachable": cdp_up, "endpoint": settings.chrome_cdp_url},
        "env_safety": {"env_exists": env_exists, "env_gitignored": env_ignored},
        "sqlite": {
            "path": str(settings.db_path),
            "schema_ok": {"source", "raw_item", "item", "audit", "audit_chain", "item_revision"}.issubset(tables),
            "fts5_ok": has_fts,
            "revisions_ok": has_revisions,
            "audit_chain_ok": chain_ok,
            "audit_chain_entries": chain_n,
        },
        "private_cortex": cortex,
        "sites": site_rows,
    }


def format_doctor_report(rep: dict[str, Any]) -> str:
    st = rep["model_server"]
    gpu = rep["gpu"]
    cdp = rep["chrome_cdp"]
    env = rep["env_safety"]
    sq = rep["sqlite"]
    pc = rep.get("private_cortex")
    gpu_str = (
        f"{gpu['gpu']} ({gpu['used_mb']}/{gpu['total_mb']} MB)"
        if gpu.get("available")
        else gpu.get("detail", "unavailable")
    )
    lines = [
        "=== Deskside Doctor ===",
        f"[{'OK' if st['local_only'] else 'FAIL'}] Local-Only LLM Guard: {st['endpoint']} (model={st['model']})",
        f"[{'UP' if st['reachable'] else 'WARN'}] Local model: {'reachable' if st['reachable'] else 'offline'}",
        f"[{'OK' if gpu.get('available') else 'INFO'}] GPU VRAM: {gpu_str}",
        f"[{'UP' if cdp['reachable'] else 'INFO'}] Chrome CDP (9333): {'reachable' if cdp['reachable'] else 'closed'} ({cdp['endpoint']})",
        f"[{'OK' if env['env_gitignored'] else 'FAIL'}] .env Gitignore Guard: gitignored={env['env_gitignored']} exists={env['env_exists']}",
        f"[{'OK' if sq['schema_ok'] and sq['fts5_ok'] and sq['audit_chain_ok'] else 'FAIL'}] "
        f"SQLite Schema/FTS5/AuditChain: schema={sq['schema_ok']} fts5={sq['fts5_ok']} chain={sq['audit_chain_ok']} ({sq['audit_chain_entries']} rows)",
    ]
    if pc:
        dv, nt = pc["dev_repo"], pc["notes"]
        lines.append(
            f"[{'OK' if not dv['configured'] or dv['is_git_repo'] else 'WARN'}] Private Cortex dev repo: "
            f"configured={dv['configured']} exists={dv['exists']} git={dv['is_git_repo']}")
        lines.append(
            f"[{'OK' if not nt['configured'] or nt['exists'] else 'WARN'}] Private Cortex notes: "
            f"configured={nt['configured']} exists={nt['exists']} indexed={nt['indexed_count']}")
    for site in rep.get("sites") or []:
        ok = site["state"].startswith("reachable") or site["state"] == "off"
        lines.append(f"[{'OK' if ok else 'INFO'}] Site {site['name']} ({site['kind']}, {site['host']}): {site['state']}"
                     + ("" if site["stored"] else " [default, added on first collect]"))
    return "\n".join(lines)


def run_it_sheet(settings: Settings, *, now: datetime, out: str | None) -> int:
    """Print the security page for university IT (docs/LOYAL_UPGRADES_SPEC.md A2); --out saves .md or .html."""
    from secretary import it_sheet

    conn = connect(settings.db_path)
    try:
        sheet = it_sheet.build_it_sheet(conn, settings, now=now)
    finally:
        conn.close()
    text = it_sheet.render_markdown(sheet)
    print(text)
    if out:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(it_sheet.render_html(sheet) if path.suffix.lower() in (".html", ".htm") else text,
                        encoding="utf-8")
        print(f"Saved to {path}")
    return 0


def run_privacy_report(settings: Settings, *, now: datetime, days: int, selftest: bool) -> int:
    """Print the privacy report and save it as Markdown in data/ (never in eval/)."""
    from secretary import privacy_report
    from secretary.safety import egress

    conn = connect(settings.db_path)
    try:
        egress.flush(conn, now)  # this process's own counts first
        report = privacy_report.build_privacy_report(conn, settings, now=now, run_selftest=selftest, days=days)
    finally:
        conn.close()
    text = privacy_report.render_markdown(report)
    print(text)
    out = settings.db_path.parent / f"privacy-report-{now.date().isoformat()}.md"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"Saved to {out}")
    except OSError as exc:
        print(f"Could not save the report: {type(exc).__name__}", file=sys.stderr)
    failed = [c for c in report["static_checks"] if c["status"] == "FAIL"]
    return 1 if failed else 0


def run_restore(settings: Settings, file: str | None, now: datetime, *, ask: Any = input,
                ask_password: Any = None) -> int:
    """`secretary restore FILE`: show what the file holds and restore it after the typed word RESTORE."""
    from secretary import mydata
    from secretary.store import finance_db

    if not file:
        print("Usage: secretary restore FILE   (a My data export: .json, .zip or .secretary-export)", file=sys.stderr)
        return 2
    path = Path(file)
    if not path.is_file():
        print(f"No such file: {path.name}", file=sys.stderr)
        return 2
    locks: list[Any] = []
    try:
        # holding both locks proves neither the dashboard nor the bot is running on this database
        for role in ("dashboard", "bot"):
            locks.append(acquire_db_lock(settings.db_path, role=role))
    except DatabaseInUse as exc:
        for lk in locks:
            lk.release()
        print(f"Cannot restore: {exc}", file=sys.stderr)
        return 3
    try:
        return _restore_locked(settings, path, now, ask, ask_password)
    finally:
        for lk in locks:
            lk.release()


def _restore_locked(settings: Settings, path: Path, now: datetime, ask: Any, ask_password: Any = None) -> int:
    import getpass

    from secretary import mydata
    from secretary.store import finance_db

    data = path.read_bytes()
    conn = connect(settings.db_path)
    try:
        try:
            vault = finance_db.connect(settings.finance_db_path)
        except Exception:  # noqa: BLE001 - restore the campus data even when the vault cannot be opened
            vault = None
        try:
            password = None
            if mydata.is_encrypted_export(data):
                # asked without echo; it is held in memory for this run only and never printed or stored
                password = (ask_password or getpass.getpass)("Password for this file: ")
            try:
                plan = mydata.plan_restore(conn, data, vault=vault, password=password)
            except mydata.RestoreError as exc:
                print(f"Not restored: {exc}", file=sys.stderr)
                return 1
            print(f"File: {path.name}  sha256 {plan.sha256}")
            print(f"Exported at: {plan.exported_at or 'unknown'}   Data: {plan.data_label or 'unknown'}")
            print(f"Will restore: {plan.counts_line()}" + ("  (password-protected file)" if plan.encrypted else ""))
            if plan.vault and not plan.vault_available:
                print("The private vault could not be opened, so its rows will be skipped.")
            if plan.ignored_tables:
                print("Ignored (not tables this app restores): " + ", ".join(plan.ignored_tables))
            for t, cols in plan.dropped_columns.items():
                print(f"Ignored columns in {t}: {', '.join(cols)}")
            if plan.notes_skipped:
                print(f"The notes index ({plan.notes_skipped} entries) is not restored; collect rebuilds it.")
            if ask(f"Type {mydata.RESTORE_WORD} to restore: ").strip() != mydata.RESTORE_WORD:
                print("Cancelled. Nothing was restored.")
                return 1
            try:
                out = mydata.execute_restore(conn, vault, data, expected_sha256=plan.sha256, now=now,
                                             password=password)
            except mydata.RestoreError as exc:
                print(f"Not restored: {exc}", file=sys.stderr)
                return 1
            print(out["message"])
            return 0
        finally:
            if vault is not None:
                vault.close()
    finally:
        conn.close()


def run_transcribe(settings: Settings, *, language: str | None, force: bool) -> int:
    """`secretary transcribe`: recordings in the notes folder -> timestamped transcripts beside them (spec C2)."""
    from secretary import transcribe

    code, message = transcribe.run_for_settings(settings, language=language, force=force)
    print(message)
    return code


def run_vaults(settings: Settings, action: str | None, *, now: datetime, dry_run: bool, account: str | None,
               confirm: bool) -> int:
    """`secretary vaults list|migrate|rollback|forget` (docs/LOYAL_UPGRADES_SPEC.md B4)."""
    from secretary.store import account_vault

    action = (action or "list").strip().lower()
    locks: list[Any] = []
    if action in ("migrate", "rollback", "forget") and not (action == "migrate" and dry_run):
        try:  # holding both locks proves neither the dashboard nor the bot is writing to this database now
            for role in ("dashboard", "bot"):
                locks.append(acquire_db_lock(settings.db_path, role=role))
        except DatabaseInUse as exc:
            for lk in locks:
                lk.release()
            print(f"Close the dashboard and the bot first: {exc}", file=sys.stderr)
            return 3
    conn = connect(settings.db_path)
    try:
        if action == "list":
            rows = account_vault.list_accounts(conn, mail_address=settings.gmail_address)
            print(f"Account vaults: {'on' if settings.account_vaults else 'off'} (ACCOUNT_VAULTS), "
                  f"encryption {'SQLCipher' if account_vault.encrypted() else 'NOT available (install the vault extra)'}")
            if not rows:
                print("No account vaults yet.")
            for r in rows:
                print(f"- {r['account']}: {r['label']}, {r['bodies']} message(s), {r['size_bytes'] // 1024} KB, "
                      f"{r['state']}, key {r['key']}, last move {r['last_moved_at'] or '-'}")
            return 0
        if action == "migrate":
            res = account_vault.move_processed(conn, now=now, mail_address=settings.gmail_address, dry_run=dry_run,
                                               backup=not dry_run)
            verb = "Would move" if dry_run else "Moved"
            print(f"{verb} {res.total} message bod{'y' if res.total == 1 else 'ies'} into account vaults.")
            for acc, n in sorted(res.per_account.items()):
                print(f"- {acc}: {n}")
            if res.backup:
                print(f"Backup of the main database first: data/backup/{res.backup}")
            if not dry_run and not settings.account_vaults:
                print("Set ACCOUNT_VAULTS=true in .env so new mail moves after each collect.")
            return 0
        if action == "rollback":
            r = account_vault.rollback(conn, now=now)
            print(f"Put back {r['restored']} message bod{'y' if r['restored'] == 1 else 'ies'}; "
                  f"{r['missing']} could not be found; deleted {r['deleted_vaults']} vault file(s).")
            if r["missing"]:
                print("Vault files were kept because some bodies were missing. Nothing else was changed.")
                return 1
            print("Set ACCOUNT_VAULTS=false in .env so nothing moves again.")
            return 0
        if action == "forget":
            if not account:
                print("Give the account: secretary vaults forget --account mail-1a2b3c4d (see `secretary vaults list`)")
                return 2
            r = account_vault.forget_account(conn, account, now=now, mail_address=settings.gmail_address,
                                             confirm=confirm)
            if not r["ok"]:
                print(r["message"])
                return 1
            counts = ", ".join(f"{v} {k}" for k, v in r["counts"].items() if v) or "no stored rows"
            if r.get("confirm_needed"):
                print(f"This would forget {r['label']}: {counts}, and delete its vault file and key. "
                      "It cannot be undone. Run again with --confirm to do it.")
                return 0
            print(r["message"] + f" ({counts})")
            return 0
        print("Use: secretary vaults list | migrate [--dry-run] | rollback | forget --account NAME [--confirm]")
        return 2
    finally:
        conn.close()
        for lk in locks:
            lk.release()


def run_pairing(settings: Settings, action: str, value: str | None, *, out: Any = print) -> int:
    """`secretary pairing list | approve CODE | revoke USER_ID | clear` (secretary/bot/pairing.py).
    Approving happens here or in the dashboard only, never from Discord."""
    from secretary.bot.pairing import PairingStore

    store = PairingStore.for_settings(settings)
    if action == "list":
        approved = store.list_approved()
        pending = store.list_pending()
        out(f"Owner from DISCORD_OWNER_ID: {settings.discord_owner_id or 'not set'}")
        out(f"Approved accounts ({len(approved)}):")
        for a in approved:
            out(f"  {a.user_id}  {a.name or '(no name)'}  approved {a.approved_at}  last seen {a.last_seen or '-'}")
        out(f"Waiting for approval ({len(pending)}):")
        for p in pending:
            out(f"  {p.user_id}  {p.name or '(no name)'}  asked {p.created_at}  expires {p.expires_at}")
        locked = store.locked_until()
        if locked:
            out(f"Approval is locked after too many wrong codes until {locked.isoformat(timespec='minutes')}")
        return 0
    if action == "approve":
        if not value:
            out("Usage: secretary pairing approve CODE")
            return 2
        got = store.approve(value)
        if got is None:
            out("That code is wrong, expired or approval is locked for now. Nothing changed.")
            return 1
        out(f"Approved Discord account {got.user_id} ({got.name or 'no name'}). It can now use the bot.")
        return 0
    if action == "revoke":
        if not value or not value.isdigit():
            out("Usage: secretary pairing revoke DISCORD_USER_ID   (see: secretary pairing list)")
            return 2
        out("Removed." if store.revoke(int(value)) else "That account was not approved. Any code it held is dropped.")
        return 0
    if action == "clear":
        out(f"Cleared {store.clear_pending()} waiting code(s).")
        return 0
    out("Usage: secretary pairing list | approve CODE | revoke USER_ID | clear")
    return 2


def format_plain_status(settings: Settings, *, tcp_probe: Any = _tcp_open) -> str:
    """Stable key=value status lines for `secretary status --plain` (U4.1). Never emits secrets or mail bodies."""
    model_host, model_port = _parse_host_port(settings.llm_base_url, 8080)
    cdp_host, cdp_port = _parse_host_port(settings.chrome_cdp_url, 9333)
    model_up = bool(tcp_probe(model_host, model_port)) if is_local(settings.llm_base_url) else False
    chrome_up = bool(tcp_probe(cdp_host, cdp_port))
    pending_approvals = 0
    notes_indexed = 0
    last_collect = "none"
    if Path(settings.db_path).is_file():
        conn = connect(settings.db_path)
        try:
            try:
                row = conn.execute("SELECT COUNT(*) FROM pending_action WHERE status = 'pending'").fetchone()
                pending_approvals = int(row[0]) if row else 0
            except Exception:  # noqa: BLE001
                pending_approvals = 0
            try:
                row = conn.execute("SELECT COUNT(*) FROM note_meta").fetchone()
                notes_indexed = int(row[0]) if row else 0
            except Exception:  # noqa: BLE001
                notes_indexed = 0
            try:
                row = conn.execute("SELECT MAX(fetched_at) FROM raw_item").fetchone()
                if row and row[0]:
                    last_collect = str(row[0])
            except Exception:  # noqa: BLE001
                last_collect = "none"
        finally:
            conn.close()
    lines = [
        "app=Deskside",
        f"model_local_only={'true' if is_local(settings.llm_base_url) else 'false'}",
        f"model_server_up={'true' if model_up else 'false'}",
        f"chrome_cdp_up={'true' if chrome_up else 'false'}",
        f"egress_enforce={'true' if settings.egress_enforce else 'false'}",
        f"offline_mode={'true' if settings.offline_mode else 'false'}",
        f"pending_approvals={pending_approvals}",
        f"notes_indexed={notes_indexed}",
        f"last_collect_at={last_collect}",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    parser = argparse.ArgumentParser(prog="secretary")
    parser.add_argument("--now", help="ISO time to use instead of the clock (naive = local timezone)")
    parser.add_argument("command", choices=["collect", "digest", "bot", "eval", "doctor", "status", "dashboard", "privacy-report",
                                            "restore", "chrome", "it-sheet", "vaults", "transcribe", "pairing",
                                            "portal-capture", "portal-check", "background", "background-worker"])
    parser.add_argument("file", nargs="?", help="restore: the My data export (.json, .zip or .secretary-export) to "
                        "restore; pairing: list | approve | revoke | clear; vaults: list, migrate, rollback or forget")
    parser.add_argument("value", nargs="?", help="pairing approve: the code; pairing revoke: the Discord user id")
    parser.add_argument("--dry-run", action="store_true", help="vaults migrate: count only, change nothing")
    parser.add_argument("--account", help="vaults forget: the account name from `secretary vaults list`")
    parser.add_argument("--confirm", action="store_true", help="vaults forget: really delete")
    parser.add_argument("--language", help="transcribe: language code, e.g. yue, zh or en (default: detect)")
    parser.add_argument("--force", action="store_true", help="transcribe: redo recordings that have a transcript")
    parser.add_argument("--name", help="portal-capture: a short name for the saved page, e.g. gpa")
    parser.add_argument("--redact", help="portal-capture: extra words to hide, comma separated (your name)")
    parser.add_argument("--scramble-numbers", action="store_true",
                        help="portal-capture: also change every digit in the page text, keeping the format")
    parser.add_argument("--runs", type=int, default=5, help="eval: repeat runs for the stability check")
    parser.add_argument("--offline", action="store_true", help="eval and digest: skip everything that needs the LLM")
    parser.add_argument("--host", default="127.0.0.1", help="dashboard: bind host (loopback only)")
    parser.add_argument("--port", type=int, default=8765, help="dashboard: bind port")
    parser.add_argument("--selftest", action="store_true",
                        help="privacy-report: also run the offline self-test on simulated data")
    parser.add_argument("--days", type=int, default=7, help="privacy-report: days of the network ledger to show")
    parser.add_argument("--out", help="it-sheet: also save the page here (.md or .html)")
    parser.add_argument("--autostart", action="store_true",
                        help="chrome / background: also start it when you sign in to Windows")
    parser.add_argument("--remove-autostart", action="store_true",
                        help="chrome / background: stop starting it at Windows sign-in")
    parser.add_argument("--plain", action="store_true",
                        help="status: output concise key=value lines with no secrets or message text")
    args = parser.parse_args(argv)

    settings = Settings()
    from secretary import settings_edit

    settings_edit.apply_overrides_from_db(settings)  # setting changes made by chat sit on top of .env
    from secretary import secret_store

    secret_store.apply(settings)  # a bot token pasted in Settings -> Discord bot wins over .env
    now = _now(args.now, settings)

    if args.command == "chrome":
        from secretary import chrome_launcher

        return chrome_launcher.run(settings, autostart=args.autostart, remove_autostart=args.remove_autostart,
                                   tcp_probe=_tcp_open)
    if args.command == "background":
        # Used by the Startup file: starts the bot as its own process, so Settings can show and stop it.
        from secretary.bot import process as bot_process

        if args.autostart or args.remove_autostart:
            code, msg = bot_process.set_autostart(not args.remove_autostart)
        elif settings.offline_mode:
            code, msg = 2, "Offline mode is on, so the background part does not start."
        else:
            code, msg = bot_process.start(settings)
        print(msg)
        return code
    if args.command == "pairing":
        return run_pairing(settings, args.file or "list", args.value)
    if args.command == "status":
        print(format_plain_status(settings))
        return 0
    if args.command == "doctor":
        rep = run_doctor(settings)
        print(format_doctor_report(rep))
        ok = rep["model_server"]["local_only"] and rep["env_safety"]["env_gitignored"] and rep["sqlite"]["schema_ok"]
        return 0 if ok else 1
    if args.command in ("collect", "bot", "background-worker", "dashboard", "eval", "privacy-report"):
        # Count every socket this process opens (and block unexpected destinations). Never installed on import.
        from secretary.safety import egress

        egress.install(settings, process="bot" if args.command == "background-worker" else args.command)
    if args.command == "background-worker":  # the background part for an owner with no Discord bot
        from secretary import background_worker

        return background_worker.run_worker(settings)
    if args.command == "it-sheet":
        return run_it_sheet(settings, now=now, out=args.out)
    if args.command in ("portal-capture", "portal-check"):
        from secretary.collectors.portal import fixtures

        if args.command == "portal-check":
            return fixtures.run_check()
        return fixtures.run_capture(settings, name=args.name or "", redact=args.redact,
                                    scramble_numbers=args.scramble_numbers)
    if args.command == "transcribe":
        return run_transcribe(settings, language=args.language, force=args.force)
    if args.command == "vaults":
        return run_vaults(settings, args.file, now=now, dry_run=args.dry_run, account=args.account,
                          confirm=args.confirm)
    if args.command == "privacy-report":
        return run_privacy_report(settings, now=now, days=args.days, selftest=args.selftest)
    if args.command == "restore":
        return run_restore(settings, args.file, now)
    if args.command in ("dashboard", "bot"):
        # One backend per database: a second copy would race the first on the same SQLite file.
        try:
            _db_lock = acquire_db_lock(settings.db_path, role=args.command)
        except DatabaseInUse as exc:
            print(f"Cannot start the {args.command}: {exc}", file=sys.stderr)
            return 3
        if Path(settings.db_path).is_file():  # the hidden privacy decoys exist from the first start
            from secretary.safety import outbound

            outbound.ensure_planted(settings.db_path)
    if args.command == "dashboard":
        from secretary.dashboard.app import serve_dashboard

        # chat routing uses the local model; if it is down it falls back to the keyword router
        serve_dashboard(settings.db_path, host=args.host, port=args.port, settings=settings,
                        llm=make_llm(settings))
        return 0

    if args.command == "collect":
        print(collect_all(settings, make_llm(settings), now=now, live=True))
    elif args.command == "digest":
        conn = connect(settings.db_path)
        try:
            print(cmd_digest(conn, settings, now=now, llm=None if args.offline else make_llm(settings)))
        finally:
            conn.close()
    elif args.command == "eval":
        if frozen():
            print("The evaluation runs from the source code only, not from the installed app.", file=sys.stderr)
            return 2
        from eval.runner import run_eval_suite  # eval/ lives at the repo root, next to secretary/

        out = run_eval_suite(None if args.offline else make_llm(settings, record=False), settings, runs=args.runs,
                             progress=lambda msg: print(msg, file=sys.stderr))
        for m in out["metrics"]:
            print(f"{m.name}: {m.fmt(m.value)} ({'PASS' if m.passed else 'NOT RUN' if m.passed is None else 'FAIL'})")
        print("Report written to eval/report.md")
    else:
        if settings.offline_mode:
            print("Offline mode is on, so the Discord bot does not start. Turn it off in Settings or by chat "
                  "(\"turn offline mode off\"), then start the bot again.", file=sys.stderr)
            return 2
        run_bot(settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
