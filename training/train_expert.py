"""Train one campus LoRA expert on Nanbeige 4.3 3B (priority: agent > apps > mail > chat).

Own script on purpose: Nanbeige 4.3 3B is a looped transformer (`num_loops == 2`) with custom model
code (`trust_remote_code=True`). Loss is on the assistant reply only (for `apps`, starting after the
fixed opening words sent by `short_reply`), thinking is turned off, examples longer than `max_len`
are dropped and counted (never cut), and batches are grouped by length.

Supports:
- `--print-prompts`: inspect rendered train prompt vs. completion on the PC (no GPU required)
- `--speed-test`: 20-step speed test printing tok/s, estimated full-run hours, and USD cost
- `--max-hours 9` per run and `--max-usd-total 100` across all runs via saved card-hours ledger
- `--resume`: save checkpoint before stopping and resume from latest checkpoint
- Fingerprint and snapshot verification before live training
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent
for _p in (str(ROOT), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

CONFIG_PATH = ROOT / "configs" / "experts_nanbeige.json"
CARD_HOURS_LEDGER_PATH = ROOT / "outputs" / "card_hours_ledger.json"
SMOKE_RECORDS = 50
SMOKE_STEPS = 20
IGNORE = -100
ALL_EXPERT_CHOICES = ("agent", "apps", "mail", "chat", "deadline", "triage", "eligibility")


def load_config(expert: str, path: Path = CONFIG_PATH) -> dict[str, Any]:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if expert not in cfg["experts"]:
        raise SystemExit(f"Unknown expert {expert!r}; known: {sorted(cfg['experts'])}")
    merged = dict(cfg["defaults"])
    merged.update(cfg["experts"][expert])
    return merged


def get_llama_cpp_tag(path: Path = CONFIG_PATH) -> str:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    return str(cfg.get("defaults", {}).get("llama_cpp_tag", "b13435"))


def check_gguf_num_loops(model_dir_or_config: Path) -> int:
    """Stop with a clear message if Nanbeige's `num_loops` is missing or not 2."""
    cfg_path = model_dir_or_config / "config.json" if model_dir_or_config.is_dir() else model_dir_or_config
    if not cfg_path.exists():
        raise ValueError(f"GGUF check failed: base model config.json not found at {cfg_path}")
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    num_loops = data.get("num_loops")
    if num_loops != 2:
        raise ValueError(
            f"GGUF check failed: expected `num_loops == 2` in {cfg_path}, got {num_loops!r}. "
            "Refusing to convert LoRA to GGUF for a mismatched Nanbeige base config."
        )
    return 2


def verify_dataset_fingerprints(data_dir: Path) -> None:
    """Stop and name the changed steps when `manifest.json` fingerprints differ from live code."""
    manifest_path = data_dir / "manifest.json"
    if not manifest_path.exists():
        return
    saved = json.loads(manifest_path.read_text(encoding="utf-8")).get("fingerprints")
    if not isinstance(saved, dict):
        return
    from eval.expert_holdout.fingerprint import compute_fingerprints

    current = compute_fingerprints()
    changed = sorted(k for k in set(saved) | set(current) if saved.get(k) != current.get(k))
    if changed:
        raise RuntimeError(
            f"Fingerprint mismatch in {manifest_path}: changed steps = {changed}. "
            "Regenerate data with training/make_examples.py before training."
        )


def read_records(path: Path, limit: int = 0) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("label", "simulated") != "simulated":
                raise ValueError(f"{path}: refusing a record labelled {row.get('label')!r}")
            rows.append(row)
            if limit and len(rows) >= limit:
                break
    return rows


def normalize_messages(row: dict[str, Any]) -> tuple[list[dict[str, str]], str]:
    """Return `(full_messages_ending_with_assistant, begin_prefix)` for either model-neutral or chat format."""
    msgs = [dict(m) for m in (row.get("messages") or [])]
    begin = str(row.get("begin") or "")
    if "assistant" in row and (not msgs or msgs[-1].get("role") != "assistant"):
        ans = str(row["assistant"])
        if begin and not ans.startswith(begin):
            ans = f"{begin}{ans}"
        msgs.append({"role": "assistant", "content": ans})
    return msgs, begin


def render_pair(
    tokenizer: Any,
    messages: list[dict[str, str]],
    *,
    begin: str = "",
) -> tuple[str, str]:
    """Return `(prompt_text, completion_text)` matching llama-server's chat template with thinking off.

    Handles multi-turn conversations. When `begin` is provided (e.g. `apps` opening words from
    `short_reply`), `begin` is appended to `prompt` and removed from the start of `completion`
    so loss is computed strictly on the reply after those fixed opening words.
    """
    if len(messages) < 2 or messages[-1].get("role") != "assistant":
        raise ValueError("render_pair requires at least 2 messages ending with an assistant turn")
    kwargs = {"tokenize": False, "enable_thinking": False}
    prompt = tokenizer.apply_chat_template(messages[:-1], add_generation_prompt=True, **kwargs)
    full = tokenizer.apply_chat_template(messages, add_generation_prompt=False, **kwargs)
    if not full.startswith(prompt):
        raise ValueError(
            "Chat template: the full conversation does not start with the generation prompt. "
            "Check the template's thinking handling before training."
        )
    completion = full[len(prompt):]
    expected_ans = str(messages[-1]["content"])
    if expected_ans not in completion:
        raise ValueError("Chat template: the assistant answer is not in the rendered completion")
    if begin:
        # Place fixed opening words at the end of prompt (masked out of loss), matching short_reply
        if completion.startswith(begin):
            prompt = prompt + begin
            completion = completion[len(begin):]
        else:
            idx = completion.find(begin)
            if idx != -1:
                prompt = prompt + completion[: idx + len(begin)]
                completion = completion[idx + len(begin):]
            else:
                prompt = prompt + begin
    return prompt, completion


def encode(
    tokenizer: Any,
    messages: list[dict[str, str]],
    max_len: int,
    *,
    begin: str = "",
) -> dict[str, list[int]] | None:
    """Encode one example with loss on completion only; return None if longer than max_len (never cut)."""
    prompt, completion = render_pair(tokenizer, messages, begin=begin)
    p_ids = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    c_ids = tokenizer(completion, add_special_tokens=False)["input_ids"]
    if len(p_ids) + len(c_ids) > max_len:
        return None
    return {"input_ids": p_ids + c_ids, "labels": [IGNORE] * len(p_ids) + c_ids}


def encode_dataset(
    tokenizer: Any,
    rows: list[dict[str, Any]],
    max_len: int,
) -> tuple[list[dict[str, list[int]]], int]:
    """Encode all rows, dropping and counting any exceeding `max_len` (never truncating)."""
    encoded: list[dict[str, list[int]]] = []
    dropped = 0
    for r in rows:
        msgs, begin = normalize_messages(r)
        item = encode(tokenizer, msgs, max_len, begin=begin)
        if item is None:
            dropped += 1
        else:
            encoded.append(item)
    return encoded, dropped


def batch_by_length(encoded: list[dict[str, list[int]]], batch_size: int) -> list[list[dict[str, list[int]]]]:
    """Group encoded examples by sequence length to minimize padding waste."""
    ordered = sorted(encoded, key=lambda x: len(x["input_ids"]))
    return [ordered[i : i + batch_size] for i in range(0, len(ordered), max(1, batch_size))]


def estimate_speed_and_cost(
    *,
    step_tokens: int,
    elapsed_seconds: float,
    total_train_tokens: int,
    epochs: float,
    usd_per_card_hour: float = 2.5,
    num_cards: int = 1,
) -> dict[str, float]:
    """Compute tokens/sec, estimated full-run hours, and estimated US$ from a 20-step speed test."""
    secs = max(elapsed_seconds, 1e-6)
    tok_per_sec = step_tokens / secs
    total_tokens = max(1.0, total_train_tokens * epochs)
    est_hours = (total_tokens / tok_per_sec) / 3600.0
    est_card_hours = est_hours * max(1, num_cards)
    est_usd = est_card_hours * usd_per_card_hour
    return {
        "tokens_per_sec": round(tok_per_sec, 1),
        "est_hours": round(est_hours, 3),
        "est_card_hours": round(est_card_hours, 3),
        "est_usd": round(est_usd, 2),
        "usd_per_card_hour": usd_per_card_hour,
        "num_cards": int(num_cards),
    }


@dataclass
class CardHoursLedger:
    """Persistent cumulative card-hours and USD spend ledger across all SCNet training runs."""

    path: Path = CARD_HOURS_LEDGER_PATH
    max_usd_total: float = 100.0
    usd_per_card_hour: float = 2.5
    card_hours_used: float = 0.0
    usd_spent: float = 0.0
    runs: list[dict[str, Any]] | None = None

    def load(self) -> None:
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.card_hours_used = float(data.get("card_hours_used", 0.0))
            self.usd_spent = float(data.get("usd_spent", 0.0))
            self.runs = list(data.get("runs", []))
        elif self.runs is None:
            self.runs = []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "card_hours_used": round(self.card_hours_used, 6),
                    "usd_spent": round(self.usd_spent, 4),
                    "max_usd_total": self.max_usd_total,
                    "usd_per_card_hour": self.usd_per_card_hour,
                    "runs": self.runs or [],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def remaining_usd(self) -> float:
        return max(0.0, self.max_usd_total - self.usd_spent)

    def check_budget(self, projected_usd: float = 0.0) -> None:
        if self.usd_spent + projected_usd > self.max_usd_total:
            raise RuntimeError(
                f"SCNet training budget exceeded: spent ${self.usd_spent:.2f} + projected ${projected_usd:.2f} "
                f"> max_usd_total ${self.max_usd_total:.2f}."
            )

    def record(self, *, expert: str, hours: float, num_cards: int = 1, usd_per_card_hour: float | None = None) -> float:
        rate = self.usd_per_card_hour if usd_per_card_hour is None else usd_per_card_hour
        ch = max(0.0, hours) * max(1, num_cards)
        cost = ch * rate
        self.card_hours_used += ch
        self.usd_spent += cost
        if self.runs is None:
            self.runs = []
        self.runs.append(
            {
                "expert": expert,
                "hours": round(hours, 4),
                "num_cards": num_cards,
                "card_hours": round(ch, 4),
                "usd": round(cost, 4),
                "ts": int(time.time()),
            }
        )
        self.save()
        return cost


def compute_adapter_checksums(out_dir: Path) -> dict[str, str]:
    """Compute SHA-256 checksums for all saved adapter files in `out_dir`."""
    sums: dict[str, str] = {}
    if not out_dir.exists():
        return sums
    for p in sorted(out_dir.iterdir()):
        if p.is_file() and p.name != "run.json":
            h = hashlib.sha256()
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            sums[p.name] = h.hexdigest()
    return sums


def linear_targets(model: Any) -> list[str]:
    """Unique leaf names of every Linear layer except the output head (e.g. q_proj, up_proj)."""
    import torch.nn as nn

    names: set[str] = set()
    for full, module in model.named_modules():
        if isinstance(module, nn.Linear):
            leaf = full.rsplit(".", 1)[-1]
            if leaf not in ("lm_head", "embed_out", "output"):
                names.add(leaf)
    return sorted(names)


class Collator:
    def __init__(self, pad_id: int) -> None:
        self.pad_id = pad_id

    def __call__(self, batch: list[dict[str, list[int]]]) -> dict[str, Any]:
        import torch

        width = max(len(b["input_ids"]) for b in batch)
        ids, labels, mask = [], [], []
        for b in batch:
            pad = width - len(b["input_ids"])
            ids.append(b["input_ids"] + [self.pad_id] * pad)
            labels.append(b["labels"] + [IGNORE] * pad)
            mask.append([1] * len(b["input_ids"]) + [0] * pad)
        return {"input_ids": torch.tensor(ids), "labels": torch.tensor(labels), "attention_mask": torch.tensor(mask)}


def quick_score(expert: str, model: Any, tokenizer: Any, rows: list[dict[str, Any]], max_new: int) -> dict[str, Any]:
    """Greedy answers on a few held-out records: JSON-valid rate, and for triage the bucket accuracy."""
    import torch

    valid = correct = 0
    for row in rows:
        msgs, begin = normalize_messages(row)
        prompt, _ = render_pair(tokenizer, msgs, begin=begin)
        ids = tokenizer(prompt, add_special_tokens=False, return_tensors="pt").to(model.device)
        with torch.no_grad():
            out = model.generate(**ids, max_new_tokens=max_new, do_sample=False)
        text = tokenizer.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True).strip()
        if expert == "apps":
            if text:
                valid += 1
            continue
        try:
            got = json.loads(text)
            valid += 1
        except json.JSONDecodeError:
            continue
        want = json.loads(msgs[-1]["content"])
        if expert == "triage" and got.get("bucket") == want.get("bucket"):
            correct += 1
    n = max(1, len(rows))
    score = {"records": len(rows), "json_valid": round(valid / n, 3)}
    if expert == "triage":
        score["bucket_accuracy"] = round(correct / n, 3)
    return score


def _load_val_rows(data_dir: Path, limit: int = 0) -> list[dict[str, Any]]:
    for name in ("dev.jsonl", "val.jsonl"):
        p = data_dir / name
        if p.exists():
            return read_records(p, limit)
    return []


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Train one Nanbeige 4.3 3B LoRA expert")
    p.add_argument("--expert", required=True, choices=list(ALL_EXPERT_CHOICES))
    p.add_argument("--smoke", action="store_true", help=f"Phase 0: {SMOKE_RECORDS} records, {SMOKE_STEPS} steps")
    p.add_argument("--speed-test", action="store_true", help=f"Run {SMOKE_STEPS}-step speed test and print tok/s, hours & USD")
    p.add_argument("--print-prompts", action="store_true", help="Print rendered training prompt & completion on the PC and exit")
    p.add_argument("--base", help="HF repo id or local dir of the base model")
    p.add_argument("--data-dir", default=str(ROOT / "data_experts"))
    p.add_argument("--out-dir")
    p.add_argument("--targets", help="comma-separated LoRA target names; default: every Linear layer")
    p.add_argument("--epochs", type=float)
    p.add_argument("--lr", type=float)
    p.add_argument("--rank", type=int)
    p.add_argument("--max-len", type=int)
    p.add_argument("--max-hours", type=float, default=9.0, help="Stop & save checkpoint after this many wall hours")
    p.add_argument("--max-usd-total", type=float, default=100.0, help="Cumulative USD cap across all training runs")
    p.add_argument("--usd-per-card-hour", type=float, default=2.5, help="Card price in USD per card-hour (default 2.50)")
    p.add_argument("--num-cards", type=int, default=1, help="Number of GPU/DCU cards used")
    p.add_argument("--resume", action="store_true", help="Resume from latest checkpoint in out-dir")
    p.add_argument("--load-4bit", action="store_true", help="QLoRA on a 16 GB card if bf16 does not fit")
    a = p.parse_args(argv)

    cfg = load_config(a.expert)
    for key, val in (
        ("base_model", a.base),
        ("epochs", a.epochs),
        ("learning_rate", a.lr),
        ("lora_rank", a.rank),
        ("max_len", a.max_len),
    ):
        if val is not None:
            cfg[key] = val

    from provenance import assert_synthetic_provenance

    data_dir = Path(a.data_dir) / a.expert
    assert_synthetic_provenance(data_dir)
    verify_dataset_fingerprints(data_dir)

    if a.print_prompts:
        from transformers import AutoTokenizer

        tok = AutoTokenizer.from_pretrained(cfg["base_model"], trust_remote_code=True)
        rows = read_records(data_dir / "train.jsonl", limit=1)
        msgs, begin = normalize_messages(rows[0])
        prompt, completion = render_pair(tok, msgs, begin=begin)
        print("=== RENDERED TRAIN PROMPT (thinking=False) ===")
        print(prompt)
        print("=== RENDERED COMPLETION (loss region) ===")
        print(completion)
        return 0

    from training.snapshot import verify_snapshot_for_live_run

    verify_snapshot_for_live_run()

    base_path = Path(str(cfg["base_model"]))
    if base_path.exists():
        check_gguf_num_loops(base_path)

    ledger = CardHoursLedger(
        path=CARD_HOURS_LEDGER_PATH,
        max_usd_total=a.max_usd_total,
        usd_per_card_hour=a.usd_per_card_hour,
    )
    ledger.load()
    ledger.check_budget(0.0)

    is_short = bool(a.smoke or a.speed_test)
    suffix = "-lora-smoke" if a.smoke else ("-lora-speed" if a.speed_test else "-lora")
    out_dir = Path(a.out_dir or ROOT / "outputs" / f"{a.expert}{suffix}")

    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer, Trainer, TrainerCallback, TrainingArguments

    t0 = time.time()
    tok = AutoTokenizer.from_pretrained(cfg["base_model"], trust_remote_code=True)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    load_kwargs: dict[str, Any] = {"trust_remote_code": True, "torch_dtype": torch.bfloat16}
    if a.load_4bit:
        from transformers import BitsAndBytesConfig

        load_kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16
        )
    model = AutoModelForCausalLM.from_pretrained(cfg["base_model"], **load_kwargs)
    if torch.cuda.is_available() and not a.load_4bit:
        model.to("cuda")

    all_targets = linear_targets(model)
    targets = a.targets.split(",") if a.targets else (cfg.get("lora_targets") or all_targets)
    print(f"[expert] model class: {type(model).__name__} | targets: {targets}")

    train_rows = read_records(data_dir / "train.jsonl", SMOKE_RECORDS if is_short else 0)
    val_rows = _load_val_rows(data_dir, 10 if is_short else 0)
    m0, b0 = normalize_messages(train_rows[0])
    prompt, completion = render_pair(tok, m0, begin=b0)
    print(f"[expert] template check: prompt ends with {prompt[-60:]!r}")
    print(f"[expert] template check: completion = {completion[:80]!r} ... {completion[-30:]!r}")

    train_ds, train_dropped = encode_dataset(tok, train_rows, int(cfg["max_len"]))
    val_ds, val_dropped = encode_dataset(tok, val_rows, int(cfg["max_len"]))
    print(f"[expert] encoded train {len(train_ds)}/{len(train_rows)} (dropped {train_dropped} over max_len={cfg['max_len']})")
    print(f"[expert] encoded val   {len(val_ds)}/{len(val_rows)} (dropped {val_dropped} over max_len={cfg['max_len']})")

    if cfg.get("gradient_checkpointing", True):
        try:
            model.gradient_checkpointing_enable()
            model.enable_input_require_grads()
        except Exception as exc:  # noqa: BLE001
            print(f"[expert] gradient checkpointing not available: {exc}")
    model = get_peft_model(
        model,
        LoraConfig(
            r=int(cfg["lora_rank"]),
            lora_alpha=int(cfg["lora_alpha"]),
            lora_dropout=float(cfg["lora_dropout"]),
            target_modules=targets,
            task_type="CAUSAL_LM",
        ),
    )
    model.print_trainable_parameters()

    class _BudgetTimeStopCallback(TrainerCallback):
        def on_step_end(self, args, state, control, **kwargs):
            elapsed_h = (time.time() - t0) / 3600.0
            run_usd = elapsed_h * max(1, a.num_cards) * a.usd_per_card_hour
            if elapsed_h >= a.max_hours or (ledger.usd_spent + run_usd) >= a.max_usd_total:
                print(
                    f"[expert] stopping gracefully at step {state.global_step}: "
                    f"elapsed={elapsed_h:.2f}h (max {a.max_hours}h), total_usd=${ledger.usd_spent + run_usd:.2f}"
                )
                control.should_save = True
                control.should_training_stop = True
            return control

    per_device = int(cfg["per_device_batch"])
    accum = max(1, int(cfg["effective_batch"]) // per_device)
    steps_per_epoch = max(1, math.ceil(len(train_ds) / (per_device * accum)))
    t_args = TrainingArguments(
        output_dir=str(out_dir),
        per_device_train_batch_size=per_device,
        per_device_eval_batch_size=per_device,
        gradient_accumulation_steps=1 if is_short else accum,
        learning_rate=float(cfg["learning_rate"]),
        lr_scheduler_type="cosine",
        warmup_ratio=float(cfg["warmup_ratio"]),
        num_train_epochs=float(cfg["epochs"]),
        max_steps=SMOKE_STEPS if is_short else -1,
        bf16=torch.cuda.is_available(),
        group_by_length=bool(cfg.get("group_by_length", True)),
        logging_steps=1 if is_short else 10,
        eval_strategy="no" if is_short or not val_ds else "steps",
        eval_steps=max(10, steps_per_epoch // 2),
        save_strategy="no" if is_short else "steps",
        save_steps=max(10, steps_per_epoch // 2),
        save_total_limit=3,
        load_best_model_at_end=not is_short and bool(val_ds),
        metric_for_best_model="eval_loss",
        report_to=[],
        remove_unused_columns=False,
        seed=int(cfg["seed"]),
    )
    trainer = Trainer(
        model=model,
        args=t_args,
        train_dataset=train_ds,
        eval_dataset=val_ds or None,
        data_collator=Collator(tok.pad_token_id),
        callbacks=[_BudgetTimeStopCallback()],
    )
    t_train0 = time.time()
    result = trainer.train(resume_from_checkpoint=True if a.resume else None)
    elapsed_train_s = time.time() - t_train0
    elapsed_hours = (time.time() - t0) / 3600.0
    ledger.record(expert=a.expert, hours=elapsed_hours, num_cards=a.num_cards, usd_per_card_hour=a.usd_per_card_hour)

    if a.speed_test:
        all_train_rows = read_records(data_dir / "train.jsonl")
        full_ds, _ = encode_dataset(tok, all_train_rows, int(cfg["max_len"]))
        total_toks = sum(len(x["input_ids"]) for x in full_ds)
        step_toks = sum(len(x["input_ids"]) for x in train_ds[: min(len(train_ds), SMOKE_STEPS * per_device)])
        est = estimate_speed_and_cost(
            step_tokens=max(1, step_toks),
            elapsed_seconds=elapsed_train_s,
            total_train_tokens=total_toks,
            epochs=float(cfg["epochs"]),
            usd_per_card_hour=a.usd_per_card_hour,
            num_cards=a.num_cards,
        )
        print(f"[speed-test] {json.dumps(est)}")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(out_dir))
    tok.save_pretrained(str(out_dir))
    checksums = compute_adapter_checksums(out_dir)

    run = {
        "expert": a.expert,
        "smoke": a.smoke,
        "base_model": cfg["base_model"],
        "llama_cpp_tag": get_llama_cpp_tag(),
        "targets": targets,
        "train_records": len(train_ds),
        "train_dropped_over_max_len": train_dropped,
        "val_records": len(val_ds),
        "val_dropped_over_max_len": val_dropped,
        "train_loss": result.training_loss,
        "minutes": round((time.time() - t0) / 60, 1),
        "adapter_checksums": checksums,
        "label": "simulated",
        "settings": {
            k: cfg[k]
            for k in ("lora_rank", "lora_alpha", "lora_dropout", "learning_rate", "epochs", "max_len", "effective_batch", "seed")
        },
    }
    (out_dir / "run.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    print(f"[expert] saved adapter to {out_dir}")
    print(f"[expert] {json.dumps(run)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
