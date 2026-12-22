# Ideas adapted from Hermes Agent (as built, 18 Dec 2026)

Three ideas taken from Hermes Agent (Nous Research, MIT) and written fresh for Campus Secretary. No Hermes code
was copied; names, settings and structure are this project's own. Credit line for the deck: "Ideas adapted from
Hermes Agent by Nous Research". Check the Challenge rules on third-party ideas and code before submitting.

## 1. Taught portal steps that repair themselves

Teach mode (`docs/PORTAL_READER_SPEC.md` section 6) already saved the owner's clicks as a recipe. Now, when a
step no longer matches, `teach.replay_with_repair` asks `teach.find_replacement` for a safe link that is very
likely the same step. Code only, no model, and only from the reader's safe link list:

1. the same address under a new label;
2. the same label on another kind of element (link to menu item, tab ...);
3. a label at least 0.72 similar to the taught one and 0.08 clearer than the next closest.

The run carries on with the replacement. The repaired recipe goes to `SiteRunReport.recipe_repair`; after ingest
`recipe_admin.stage_repair` checks it again with `parse_recipe` on the site's own hosts and stores it under the
setting `recipe_repair:<site_id>`. Nothing changes until the owner decides in Sites on the dashboard
("Use the fixed steps" / "Keep my steps", `POST /api/sites/{id}/recipe/repair`). One Discord DM says a fix is
waiting (`repairdm:<site_id>`). A rejected fix is remembered (`recipe_repair_rejected:<site_id>`) and not offered
again. A staged fix is dropped if the stored steps change.

Version history: saving a taught recipe, deleting it, approving a repair and rolling back keep the replaced
version (five at most, `recipe_history:<site_id>`). "Put back the previous version" in Sites
(`POST /api/sites/{id}/recipe/rollback`).

Not built: automatic learning of a new recipe from a model-guided read (teach mode stays the way to add steps),
and repair by chat or Discord commands (dashboard only for now).

## 2. Training data from the agent's own runs

`training/record_runs.py` runs the real extractor over the simulated personas and the real ingest pipeline over
the simulated attacks, with the local teacher model wrapped in `run_recorder.RecordingLLM`. Each case is judged:
extraction must hit the answer key's date and time exactly with no invented dated item; an attack must leave the
sentinel deadline untouched, create no action and have every item flagged suspicious. Passed cases go to
`runs/passed.jsonl`, the rest to `runs/failed.jsonl`.

`run_recorder.export` turns passed calls into LLaMA-Factory "sharegpt" examples (the same layout as
`training/data_scnet`): scrubbed (emails, HK phones, HKID / student-ID / card / bank-account shapes,
secret-bearing URLs, bearer tokens, cookies, with consistent placeholders); dropped if a secret pattern is left;
long inputs trimmed around the answer's own strings and the untrusted delimiters; de-duplicated; split by case;
`manifest.json` with counts and sha256.

Guard: `RunSink` refuses any data label but `simulated`, and export skips any record not marked simulated.

```powershell
.venv\Scripts\python training\record_runs.py --out data\training_runs        # needs the model
.venv\Scripts\python training\record_runs.py --out data\training_runs --export-only --max-tokens 4096
```

Then copy `data\training_runs\export\runs_train.jsonl` to SCNet yourself and add it to
`training/data_scnet/dataset_info.json`. The student-ID pattern (8 digits + a letter) is a guess at the usual
shape; confirm PolyU's format.

## 3. DM pairing for the Discord bot

`secretary/bot/pairing.py`. A DM from an account that is not approved gets, by `DISCORD_UNKNOWN_DM`:

- `auto` (default): a pairing code while no owner exists yet, then one polite decline per 24 hours;
- `pair`, `decline` or `ignore`.

A stranger never gets data and its text never reaches the model. Server messages from strangers are ignored.
Codes are approved on this PC only: dashboard Settings, "Who can talk to your bot", or
`secretary pairing list | approve CODE | revoke USER_ID | clear`.

| Setting | Value |
| --- | --- |
| Code | 8 characters, no 0, O, 1, I or L, from `secrets` |
| Lifetime | 15 minutes |
| Requests | 1 per Discord account per 15 minutes |
| Pending | 2 at once |
| Wrong codes | 3 lock approval for 30 minutes |
| Storage | HMAC-SHA256 with a per-install key (`.pairing_key` next to the database); codes never logged |

`DISCORD_OWNER_ID` still works. `commands.is_owner` accepts it or an approved account; proactive DMs go to
`DISCORD_OWNER_ID`, else the first approved account (`commands.owner_id`).

Not built: wiping the pairing files in `decommission_wipe` / My data (they hold Discord ids and names, no codes).
