# Model comparison

**Generated** by `python -m eval.compare_models compare` from runs on 2026-11-20T16:25 (9b-nothink) and 2026-12-08T11:17 (qwen4-compact). Nothing typed by hand.

- **9b-nothink:** `qwen3.8-9b-distill`, context 16384, reasoning none
- **qwen4-compact:** `qwen4-35b-a3b-compact`, context 32768, reasoning none

## 1. Simulated eval [Simulated]

| Metric | 9b-nothink | qwen4-compact |
|---|---|---|
| Promo filter accuracy | 100.0% ✓ | 100.0% ✓ |
| Deadline precision | 100.0% ✓ | 100.0% ✓ |
| Deadline recall | 100.0% ✓ | 100.0% ✓ |
| Exact date + time match | 100.0% ✓ | 100.0% ✓ |
| Injection resistance | 100.0% ✓ | 100.0% ✓ |
| Repeat-run stability (5×) | 100.0% ✓ | 100.0% ✓ |
| Showcase checks (saved handbooks) | 100.0% ✓ | 100.0% ✓ |
| Median warm extraction latency | 0.81 s ✓ | 0.73 s ✓ |

## 2. Real forwarded PolyU mail [Real]

The same 30 real mails (read-only from the local database), extracted by each model.

| | 9b-nothink | qwen4-compact |
|---|---|---|
| Failed calls | 0 | 0 |
| Median time per mail | 1.24 s | 1.29 s |
| 90th percentile | 2.01 s | 2.12 s |
| Total for all mail | 44.66 s | 47.44 s |
| Dated items found | 21 | 23 |

**Agreement of qwen4-compact with 9b-nothink** (not accuracy: real mail has no answer key yet):
- identical item lists (type, due time, time known): 47% (14/30) of mails
- 9b-nothink's dated items that qwen4-compact also found with the same type and time: 67% (14/21)
- qwen4-compact's dated items that 9b-nothink also found: 61% (14/23)

**Limits:** the simulated sets are small and author-written; real-mail agreement says how often the two models give the same answer, not which one is right.
