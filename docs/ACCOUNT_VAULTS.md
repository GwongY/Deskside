# Per-account vaults: how to test them on your PC

Spec: `docs/LOYAL_UPGRADES_SPEC.md` B4. Code: `secretary/store/account_vault.py`.

## What changes

After a message has been processed, its full text moves out of `data/secretary.db` into `data/accounts/<account>.db`.
There is one file per mailbox (`mail-xxxxxxxx`), one per LMS (`canvas`, `blackboard`, `moodle`) and one per portal
site (`site-<name>`). Each file is SQLCipher-encrypted with its own random key in `data/accounts/<account>.key`,
sealed with DPAPI on Windows. Titles, items, evidence quotes and mail meta stay in the main database.

The main database keeps a marker, `[IN_ACCOUNT_VAULT:<account>]`, in place of the text. Every place that reads old
text (Explain, Check this, what the model read, skipped mail, lessons, export) reads it back through the vault.
Retention and "Delete my data" delete the vault copy too. **Forget this account** deletes the account's messages,
items and opportunities, then its vault file and key, so its text can't be brought back.

## Test run (Windows, about 10 minutes)

Run each step from the repo folder in PowerShell. Close the dashboard and the Discord bot first: `migrate`,
`rollback` and `forget` refuse to run while either is open.

1. Update and check the tests:
   ```powershell
   git pull
   .venv\Scripts\python -m pip install -e ".[dev,vault]"
   .venv\Scripts\python -m pytest tests/test_account_vault.py -q
   ```
2. See what would move. Nothing changes:
   ```powershell
   .venv\Scripts\python -m secretary vaults migrate --dry-run
   ```
3. Move it. A backup of the main database is written first to `data\backup\secretary-before-vaults-<time>.db`:
   ```powershell
   .venv\Scripts\python -m secretary vaults migrate
   .venv\Scripts\python -m secretary vaults list
   ```
   `list` should show `encrypted` and `key dpapi` for each account. `key plain_file` means DPAPI was off
   (`FINANCE_DB_DPAPI=0`).
4. Start the dashboard and check that old mail still reads the same: open a deadline's source details, its
   **What the model saw** view, and **Skipped mail — was this right?** in Settings. Open **My data** > **Account vaults** to see the
   accounts and their sizes.
5. Turn on moving after each collect: add `ACCOUNT_VAULTS=true` to `.env`, run
   `.venv\Scripts\python -m secretary collect`, then `vaults list` again. The new mail's account count goes up.
6. Optional, on simulated data only: try **Forget this account** on a test account. It shows the counts first and
   asks again before it deletes anything.

When you're happy with it, delete the backup in `data\backup\`: it still holds the text in the clear.

## Going back

```powershell
.venv\Scripts\python -m secretary vaults rollback
```

This puts every message text back into the main database. It deletes the vault files only after every text was put
back; if any text is missing it keeps the files and changes nothing else. Then set `ACCOUNT_VAULTS=false` in `.env`.
If something goes wrong in a way rollback can't fix, copy the backup from `data\backup\` over `data\secretary.db`
(with the dashboard and bot closed).

## Limits

- Text waiting to be processed stays in the main database until the next collect processes it.
- `FINANCE_DB_KEY` is never used for account keys, so every account has its own key.
- Without the `vault` extra (`sqlcipher3`), the files are plain SQLite and `list` says `plain`.

No terminal needed: Settings → **Account vaults** has **Turn on** / **Turn off** (a settings card), **Preview the move** (the dry run), **Move old mail** (backup first) and **Put back** (the rollback). The move and put back wait until the Discord bot is closed.
