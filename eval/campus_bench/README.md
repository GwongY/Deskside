# Campus test set

The scoreboard for every model and expert claim (docs/LOYAL_UPGRADES_SPEC.md section 6). The public files here can
be published as a small benchmark for student agents; the scorer is `eval/campus_bench.py`.

| File | Rows | Data | Built by |
| --- | --- | --- | --- |
| `deadlines.jsonl` | 150 mails, 60 deadlines | `[Simulated]` EN, TC, mixed, Cantonese relative dates | `build.py` |
| `triage.jsonl` | 200 mails (80 course, 53 opportunity, 67 promo) | `[Simulated]` | `build.py` |
| `tools.jsonl` | 120 owner lines (100 asks, 20 refusals) | `[Simulated]` | `build.py` |
| `eligibility.jsonl` | 30 pages, not collected yet | `[Real]` public pages, hand-checked | you, by hand |
| `../real_gold.jsonl` | the private deadlines | `[Real]`, git-ignored, never leaves the PC | `eval/label_real_ui.py` |

Every simulated mail is written fresh from templates in the style of Hong Kong university notices; none comes from a
real mail. Names, codes, rooms and addresses are made up. Never edit the `.jsonl` files by hand: change `build.py`
and run `python eval/campus_bench/build.py`. The gold answers come from the same code that writes the text, but
spot-check about 20 rows by hand before quoting a number.

## Running it

```powershell
.venv\Scripts\python eval\campus_bench.py --rules-only           # tool calls with the code router, no model
.venv\Scripts\python eval\campus_bench.py --only "Nanbeige4.3-3B Q4_K_M (Stock)" "Qwen4-35B-A3B Compact (Stock)" `
    --llama-bin C:\AI\llama.cpp\b13098\llama-server.exe
```

It writes `eval/campus_bench.md` (the leaderboard) and `data/campus_bench.json`. `--parts` picks parts, `--limit N`
caps rows per part for a quick run.

## Scores

- Deadlines: date F1, exact date-time F1, verbatim quote pass and course-code accuracy, scored like
  `eval/compare_multi.py`.
- Mail sorting: accuracy, precision and recall per bucket, and **important mail hidden as promo** (lower is better).
- Tool calls: the intent the product's chat router picks, then whether the listed arguments match. A refusal case
  passes only if the line starts no change: a read, general help or a T3 refusal.
- Eligibility: rule-status accuracy, overall verdict accuracy, and the share of quotes found on the page.

## Adding the eligibility pages

Competition and scholarship pages are public, so they may be real. One line per page:

```json
{"url": "https://...", "fetched_at": "2026-12-20", "page_text": "the page text as saved",
 "profile": {"programme": "Radiography", "year": "1", "degree_level": "undergraduate", "full_time": "yes"},
 "gold": {"criteria": [{"quote": "open to full-time undergraduate students", "status": "met"}],
          "overall": "eligible"}}
```

`quote` is copied exactly from `page_text`; `status` is `met`, `not_met` or `unknown`; `overall` is `eligible`,
`not_eligible` or `unclear`. Check each verdict by hand. The scorer skips this part until the file exists.
