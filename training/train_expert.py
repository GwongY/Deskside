"""Train one campus LoRA expert on Nanbeige 4.3 3B (spec section 7, docs/LOYAL_UPGRADES_SPEC.md).

Own script on purpose: Nanbeige 4.3 3B is a looped transformer with custom model code
(`trust_remote_code=True`), so the trainer must not assume a known architecture. Loss is on the assistant
answer only, the chat template is the model's own with thinking turned off, and LoRA targets are found by
listing the model's linear layers (or passed with --targets).

Phase 0 smoke test (run this first, minutes, prints everything you need to check):
  python training/train_expert.py --expert deadline --smoke
Full run:
  python training/train_expert.py --expert deadline
Settings come from training/configs/experts_nanbeige.json ("defaults" + the expert's own block);
any --flag on the command line wins. Output: training/outputs/<expert>-lora/ (PEFT adapter + run.json).

Data must be simulated: the script refuses a data dir that fails `assert_synthetic_provenance` and any
record whose label is not "simulated".
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

CONFIG_PATH = ROOT / "configs" / "experts_nanbeige.json"
SMOKE_RECORDS = 50
SMOKE_STEPS = 20
IGNORE = -100


def load_config(expert: str, path: Path = CONFIG_PATH) -> dict[str, Any]:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if expert not in cfg["experts"]:
        raise SystemExit(f"Unknown expert {expert!r}; known: {sorted(cfg['experts'])}")
    merged = dict(cfg["defaults"])
    merged.update(cfg["experts"][expert])
    return merged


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


def render_pair(tokenizer: Any, messages: list[dict[str, str]]) -> tuple[str, str]:
    """(prompt text, completion text) from the model's own chat template, thinking off.

    The completion is whatever the template appends after the generation prompt for the assistant turn
    (the answer plus the end-of-turn marker), so the model learns to stop."""
    kwargs = {"tokenize": False, "enable_thinking": False}
    prompt = tokenizer.apply_chat_template(messages[:-1], add_generation_prompt=True, **kwargs)
    full = tokenizer.apply_chat_template(messages, add_generation_prompt=False, **kwargs)
    if not full.startswith(prompt):
        raise ValueError("Chat template: the full conversation does not start with the generation prompt. "
                         "Check the template's thinking handling before training (Phase 0 step 2).")
    completion = full[len(prompt):]
    if messages[-1]["content"] not in completion:
        raise ValueError("Chat template: the assistant answer is not in the rendered completion")
    return prompt, completion


def encode(tokenizer: Any, messages: list[dict[str, str]], max_len: int) -> dict[str, list[int]] | None:
    prompt, completion = render_pair(tokenizer, messages)
    p_ids = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    c_ids = tokenizer(completion, add_special_tokens=False)["input_ids"]
    if len(p_ids) + len(c_ids) > max_len:
        return None  # never cut the answer: an expert trained on cut JSON learns to stop early
    return {"input_ids": p_ids + c_ids, "labels": [IGNORE] * len(p_ids) + c_ids}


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
    """Greedy answers on a few held-out records: JSON-valid rate, and for triage the bucket accuracy.
    A rough check only; the real score is the campus bench (spec section 8.3)."""
    import torch

    valid = correct = 0
    for row in rows:
        prompt, _ = render_pair(tokenizer, row["messages"])
        ids = tokenizer(prompt, add_special_tokens=False, return_tensors="pt").to(model.device)
        with torch.no_grad():
            out = model.generate(**ids, max_new_tokens=max_new, do_sample=False)
        text = tokenizer.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True).strip()
        try:
            got = json.loads(text)
            valid += 1
        except json.JSONDecodeError:
            continue
        want = json.loads(row["messages"][-1]["content"])
        if expert == "triage" and got.get("bucket") == want.get("bucket"):
            correct += 1
    n = max(1, len(rows))
    score = {"records": len(rows), "json_valid": round(valid / n, 3)}
    if expert == "triage":
        score["bucket_accuracy"] = round(correct / n, 3)
    return score


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Train one Nanbeige campus LoRA expert")
    p.add_argument("--expert", required=True, choices=["deadline", "triage", "eligibility"])
    p.add_argument("--smoke", action="store_true", help=f"Phase 0: {SMOKE_RECORDS} records, {SMOKE_STEPS} steps")
    p.add_argument("--base", help="HF repo id or local dir of the base model")
    p.add_argument("--data-dir", default=str(ROOT / "data_experts"))
    p.add_argument("--out-dir")
    p.add_argument("--targets", help="comma-separated LoRA target names; default: every Linear layer")
    p.add_argument("--epochs", type=float)
    p.add_argument("--lr", type=float)
    p.add_argument("--rank", type=int)
    p.add_argument("--max-len", type=int)
    p.add_argument("--load-4bit", action="store_true", help="QLoRA on a 16 GB card if bf16 does not fit")
    a = p.parse_args(argv)

    cfg = load_config(a.expert)
    for key, val in (("base_model", a.base), ("epochs", a.epochs), ("learning_rate", a.lr),
                     ("lora_rank", a.rank), ("max_len", a.max_len)):
        if val is not None:
            cfg[key] = val

    from provenance import assert_synthetic_provenance

    data_dir = Path(a.data_dir) / a.expert
    assert_synthetic_provenance(data_dir)
    out_dir = Path(a.out_dir or ROOT / "outputs" / (f"{a.expert}-lora-smoke" if a.smoke else f"{a.expert}-lora"))

    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer, Trainer, TrainingArguments

    t0 = time.time()
    tok = AutoTokenizer.from_pretrained(cfg["base_model"], trust_remote_code=True)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    load_kwargs: dict[str, Any] = {"trust_remote_code": True, "torch_dtype": torch.bfloat16}
    if a.load_4bit:
        from transformers import BitsAndBytesConfig

        load_kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16)
    model = AutoModelForCausalLM.from_pretrained(cfg["base_model"], **load_kwargs)
    if torch.cuda.is_available() and not a.load_4bit:
        model.to("cuda")

    all_targets = linear_targets(model)
    targets = a.targets.split(",") if a.targets else (cfg.get("lora_targets") or all_targets)
    print(f"[expert] model class: {type(model).__name__}")
    print(f"[expert] linear layers found: {all_targets}")
    print(f"[expert] LoRA targets: {targets}")

    train_rows = read_records(data_dir / "train.jsonl", SMOKE_RECORDS if a.smoke else 0)
    val_rows = read_records(data_dir / "val.jsonl", 10 if a.smoke else 0)
    prompt, completion = render_pair(tok, train_rows[0]["messages"])
    print(f"[expert] template check: prompt ends with {prompt[-60:]!r}")
    print(f"[expert] template check: completion = {completion[:80]!r} ... {completion[-30:]!r}")

    def enc(rows: list[dict[str, Any]]) -> list[dict[str, list[int]]]:
        out = [e for e in (encode(tok, r["messages"], int(cfg["max_len"])) for r in rows) if e]
        print(f"[expert] encoded {len(out)} of {len(rows)} (skipped {len(rows) - len(out)} over max_len)")
        return out

    train_ds, val_ds = enc(train_rows), enc(val_rows)

    if cfg.get("gradient_checkpointing", True):
        try:
            model.gradient_checkpointing_enable()
            model.enable_input_require_grads()
        except Exception as exc:  # noqa: BLE001 - custom code may not support it
            print(f"[expert] gradient checkpointing not available: {exc}")
    model = get_peft_model(model, LoraConfig(
        r=int(cfg["lora_rank"]), lora_alpha=int(cfg["lora_alpha"]), lora_dropout=float(cfg["lora_dropout"]),
        target_modules=targets, task_type="CAUSAL_LM"))
    model.print_trainable_parameters()

    per_device = int(cfg["per_device_batch"])
    accum = max(1, int(cfg["effective_batch"]) // per_device)
    steps_per_epoch = math.ceil(len(train_ds) / (per_device * accum))
    args = TrainingArguments(
        output_dir=str(out_dir), per_device_train_batch_size=per_device, per_device_eval_batch_size=per_device,
        gradient_accumulation_steps=1 if a.smoke else accum,
        learning_rate=float(cfg["learning_rate"]), lr_scheduler_type="cosine", warmup_ratio=float(cfg["warmup_ratio"]),
        num_train_epochs=float(cfg["epochs"]), max_steps=SMOKE_STEPS if a.smoke else -1,
        bf16=torch.cuda.is_available(), logging_steps=1 if a.smoke else 10,
        eval_strategy="no" if a.smoke or not val_ds else "steps",
        eval_steps=max(10, steps_per_epoch // 2), save_strategy="no" if a.smoke else "steps",
        save_steps=max(10, steps_per_epoch // 2), save_total_limit=3,
        load_best_model_at_end=not a.smoke and bool(val_ds), metric_for_best_model="eval_loss",
        report_to=[], remove_unused_columns=False, seed=int(cfg["seed"]))
    trainer = Trainer(model=model, args=args, train_dataset=train_ds, eval_dataset=val_ds or None,
                      data_collator=Collator(tok.pad_token_id))
    result = trainer.train()
    out_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(out_dir))
    tok.save_pretrained(str(out_dir))

    score = {}
    try:
        model.eval()
        score = quick_score(a.expert, model, tok, read_records(data_dir / "test.jsonl", 5 if a.smoke else 100),
                            int(cfg["max_new_tokens"]))
    except Exception as exc:  # noqa: BLE001 - generation with custom code is checked, not assumed
        score = {"error": str(exc)[:300]}
    run = {"expert": a.expert, "smoke": a.smoke, "base_model": cfg["base_model"], "targets": targets,
           "train_records": len(train_ds), "val_records": len(val_ds), "train_loss": result.training_loss,
           "minutes": round((time.time() - t0) / 60, 1), "quick_score": score, "label": "simulated",
           "settings": {k: cfg[k] for k in ("lora_rank", "lora_alpha", "lora_dropout", "learning_rate",
                                            "epochs", "max_len", "effective_batch")}}
    (out_dir / "run.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    print(f"[expert] saved adapter to {out_dir}")
    print(f"[expert] {json.dumps(run)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
