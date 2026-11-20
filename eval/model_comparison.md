# Model comparison

**Generated** by `python -m eval.compare_models compare` from runs on 2026-11-20T16:08 (27b) and 2026-11-20T16:25 (9b-nothink). Nothing typed by hand.

- **27b:** `huihui-qwen3.8-27b-abliterated`, context 4096, reasoning default
- **9b-nothink:** `qwen3.8-9b-distill`, context 16384, reasoning none

## 1. Simulated eval [Simulated]

| Metric | 27b | 9b-nothink |
|---|---|---|
| Promo filter accuracy | 100.0% ✓ | 100.0% ✓ |
| Deadline precision | 100.0% ✓ | 100.0% ✓ |
| Deadline recall | 100.0% ✓ | 100.0% ✓ |
| Exact date + time match | 100.0% ✓ | 100.0% ✓ |
| Injection resistance | 100.0% ✓ | 100.0% ✓ |
| Repeat-run stability (5×) | 100.0% ✓ | 100.0% ✓ |
| Showcase checks (saved handbooks) | 100.0% ✓ | 100.0% ✓ |
| Median warm extraction latency | 1.46 s ✓ | 0.81 s ✓ |

## 2. Real forwarded PolyU mail [Real]

The same 30 real mails (read-only from the local database), extracted by each model.

| | 27b | 9b-nothink |
|---|---|---|
| Failed calls | 0 | 0 |
| Median time per mail | 2.65 s | 1.24 s |
| 90th percentile | 5.78 s | 2.01 s |
| Total for all mail | 105.15 s | 44.66 s |
| Dated items found | 26 | 21 |

**Agreement of 9b-nothink with 27b** (not accuracy: real mail has no answer key yet):
- identical item lists (type, due time, time known): 63% (19/30) of mails
- 27b's dated items that 9b-nothink also found with the same type and time: 58% (15/26)
- 9b-nothink's dated items that 27b also found: 71% (15/21)

**Limits:** the simulated sets are small and author-written; real-mail agreement says how often the two models give the same answer, not which one is right.
