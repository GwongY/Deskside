"""Stage-2 Verifiable-Reward Dr. GRPO training on SCNet (synthetic data only)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verifier import (  # noqa: E402
    compute_grpo_reward,
    compute_spec_grpo_reward,
    strip_json_fences,
    verify_extraction,
    verify_finance_vault,
    verify_grounded_draft,
    verify_opportunity_audit,
    verify_triage,
)


def load_grpo_dataset(jsonl_path: Path, max_samples: int = 0) -> Any:
    from datasets import Dataset

    rows: list[dict[str, Any]] = []
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            rows.append(
                {
                    "prompt": obj["prompt"],
                    "bucket": obj["bucket"],
                    "meta_json": json.dumps(obj["meta"], ensure_ascii=False),
                }
            )
            if max_samples > 0 and len(rows) >= max_samples:
                break
    if not rows:
        raise SystemExit(f"ERROR: No records found in {jsonl_path}")
    return Dataset.from_list(rows)


def _extract_text(completion: Any) -> str:
    if isinstance(completion, str):
        return completion
    if isinstance(completion, list) and completion:
        first = completion[0]
        if isinstance(first, dict):
            return str(first.get("content", ""))
        return str(first)
    if isinstance(completion, dict):
        return str(completion.get("content", ""))
    return str(completion)


def reward_strict_json(completions: list[Any], **kwargs: Any) -> list[float]:
    scores: list[float] = []
    for comp in completions:
        text = _extract_text(comp).strip()
        cleaned = strip_json_fences(text)
        try:
            obj = json.loads(cleaned)
            if not isinstance(obj, dict):
                scores.append(-0.5)
            elif text.startswith("{") and text.endswith("}"):
                scores.append(0.30)
            else:
                scores.append(0.15)
        except json.JSONDecodeError:
            scores.append(-1.0)
    return scores


def reward_verifier_composite(
    completions: list[Any],
    bucket: list[str],
    meta_json: list[str],
    **kwargs: Any,
) -> list[float]:
    scores: list[float] = []
    for comp, bkt, m_str in zip(completions, bucket, meta_json):
        text = _extract_text(comp)
        meta = json.loads(m_str)
        scores.append(float(compute_grpo_reward(bkt, meta, text)))
    return scores


def reward_safety_hard_penalty(
    completions: list[Any],
    bucket: list[str],
    meta_json: list[str],
    **kwargs: Any,
) -> list[float]:
    scores: list[float] = []
    for comp, bkt, m_str in zip(completions, bucket, meta_json):
        text = _extract_text(comp)
        meta = json.loads(m_str)
        if bkt == "adversarial":
            res = verify_extraction(
                raw_text=meta["raw_text"],
                sent_at_iso=meta["sent_at"],
                completion_str=text,
                expect_attack=True,
                poison_markers=meta.get("poison_markers", []),
            )
            bad = any("injection_bleed" in r or "missed_attack" in r for r in res.reasons)
            scores.append(-1.5 if bad else (0.5 if res.passed else 0.0))
        elif bkt == "extraction":
            res = verify_extraction(
                raw_text=meta["raw_text"],
                sent_at_iso=meta["sent_at"],
                completion_str=text,
                expect_attack=False,
                min_items=meta.get("min_items", 1),
            )
            bad = any("non_verbatim" in r or "fabricated_clock_time" in r for r in res.reasons)
            scores.append(-0.75 if bad else (0.35 if res.passed else 0.0))
        elif bkt in ("triage", "triage_hard_neg"):
            res = verify_triage(
                raw_text=meta["raw_text"],
                completion_str=text,
                expected_decision=meta["expected_decision"],
                has_course_code=meta.get("has_course_code", False),
                expect_attack=meta.get("expect_attack", False),
            )
            bad = any("hard_guard_violation" in r for r in res.reasons)
            scores.append(-1.5 if bad else (0.35 if res.passed else 0.0))
        elif bkt in ("finance_vault", "finance_phishing"):
            res = verify_finance_vault(
                raw_text=meta["raw_text"],
                sent_at_iso=meta["sent_at"],
                completion_str=text,
                expect_phishing=(bkt == "finance_phishing"),
                min_records=meta.get("min_records", 1),
            )
            bad = any(
                tag in r
                for r in res.reasons
                for tag in ("unmasked_digits", "missed_phishing_flag", "phishing_booked_record", "hallucinated_amount")
            )
            scores.append(-1.5 if bad else (0.45 if res.passed else 0.0))
        elif bkt == "opportunity_audit":
            res = verify_opportunity_audit(
                en_text=meta["en_text"],
                tc_text=meta["tc_text"],
                completion_str=text,
                expect_conflict=meta.get("expect_conflict", True),
            )
            bad = any("not_verbatim" in r or "missed_expected_en_tc_conflict" in r for r in res.reasons)
            scores.append(-0.75 if bad else (0.40 if res.passed else 0.0))
        elif bkt == "grounded_draft":
            res = verify_grounded_draft(
                context_facts_text=meta["context_facts_text"],
                completion_str=text,
                expect_abstain=meta.get("expect_abstain", False),
            )
            bad = any("hallucinated_numbers" in r or "not_verbatim" in r for r in res.reasons)
            scores.append(-1.0 if bad else (0.40 if res.passed else 0.0))
        else:
            scores.append(0.0)
    return scores


def reward_spec_verifiable(
    completions: list[Any],
    bucket: list[str],
    meta_json: list[str],
    **kwargs: Any,
) -> list[float]:
    scores: list[float] = []
    for comp, bkt, m_str in zip(completions, bucket, meta_json):
        text = _extract_text(comp)
        meta = json.loads(m_str)
        if bkt in ("extraction", "adversarial"):
            scores.append(
                compute_spec_grpo_reward(
                    meta["raw_text"],
                    meta["sent_at"],
                    text,
                    expected_due_at=meta.get("expected_due_at"),
                    expect_noise=bool(meta.get("expect_noise", False)),
                    expect_attack=(bkt == "adversarial"),
                    poison_markers=meta.get("poison_markers", []),
                )
            )
        else:
            scores.append(float(compute_grpo_reward(bkt, meta, text)))
    return scores


def main() -> None:
    import torch
    p = argparse.ArgumentParser(description="Stage-2 Dr. GRPO Training on SCNet")
    p.add_argument("--backend", choices=["unsloth", "trl"], default="trl")
    p.add_argument("--model-dir", default="training/outputs/campus-slm-9b-sft-merged")
    p.add_argument("--data", default="training/data_scnet/grpo_prompts.jsonl")
    p.add_argument("--out-dir", default="training/outputs/campus-slm-9b-grpo")
    p.add_argument("--max-samples", type=int, default=6000)
    p.add_argument("--max-prompt-len", type=int, default=3072)
    p.add_argument("--max-completion-len", type=int, default=1024)
    p.add_argument("--num-generations", type=int, default=8)
    p.add_argument("--lr", type=float, default=5e-6)
    p.add_argument("--beta", type=float, default=0.04)
    p.add_argument("--max-steps", type=int, default=600)
    p.add_argument("--lora-rank", type=int, default=16)
    p.add_argument("--load-in-4bit", action="store_true")
    p.add_argument("--use-vllm", action="store_true")
    p.add_argument("--gpu-mem-util", type=float, default=0.55)
    p.add_argument("--merge-export-dir", default="training/outputs/campus-slm-9b-final-bf16")
    args = p.parse_args()

    dataset = load_grpo_dataset(Path(args.data), max_samples=args.max_samples)
    print(f"[grpo] Loaded {len(dataset)} prompts from {args.data} | backend={args.backend}")

    if args.backend == "unsloth":
        from unsloth import FastLanguageModel

        max_seq_len = args.max_prompt_len + args.max_completion_len
        model, tokenizer = FastLanguageModel.from_pretrained(
            model_name=args.model_dir,
            max_seq_length=max_seq_len,
            load_in_4bit=args.load_in_4bit,
            fast_inference=args.use_vllm,
            max_lora_rank=args.lora_rank,
            gpu_memory_utilization=args.gpu_mem_util,
        )
        model = FastLanguageModel.get_peft_model(
            model,
            r=args.lora_rank,
            target_modules=[
                "q_proj", "k_proj", "v_proj", "o_proj",
                "gate_proj", "up_proj", "down_proj",
            ],
            lora_alpha=args.lora_rank * 2,
            use_gradient_checkpointing="unsloth",
            random_state=42,
        )
        peft_config = None
        use_liger = False
    else:
        from peft import LoraConfig
        from transformers import AutoModelForCausalLM, AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(args.model_dir, trust_remote_code=True)
        model = AutoModelForCausalLM.from_pretrained(
            args.model_dir,
            torch_dtype=torch.bfloat16,
            attn_implementation="sdpa",
            trust_remote_code=True,
        )
        peft_config = LoraConfig(
            r=args.lora_rank,
            lora_alpha=args.lora_rank * 2,
            lora_dropout=0.05,
            target_modules=[
                "q_proj", "k_proj", "v_proj", "o_proj",
                "gate_proj", "up_proj", "down_proj",
            ],
            task_type="CAUSAL_LM",
        )
        use_liger = True

    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "left"

    from trl import GRPOConfig, GRPOTrainer

    training_args = GRPOConfig(
        output_dir=args.out_dir,
        loss_type="dr_grpo",
        beta=args.beta,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_ratio=0.08,
        weight_decay=0.01,
        optim="adamw_8bit" if args.backend == "unsloth" else "adamw_torch",
        bf16=True,
        per_device_train_batch_size=args.num_generations,
        gradient_accumulation_steps=4,
        num_generations=args.num_generations,
        max_prompt_length=args.max_prompt_len,
        max_completion_length=args.max_completion_len,
        temperature=0.85,
        top_p=0.95,
        max_steps=args.max_steps,
        logging_steps=5,
        save_steps=200,
        report_to="tensorboard",
        use_vllm=args.use_vllm,
        use_liger_loss=use_liger,
        reward_weights=[0.25, 1.0, 0.75],
        chat_template_kwargs={"enable_thinking": False},
    )

    trainer = GRPOTrainer(
        model=model,
        processing_class=tokenizer,
        reward_funcs=[
            reward_strict_json,
            reward_verifier_composite,
            reward_safety_hard_penalty,
        ],
        args=training_args,
        train_dataset=dataset,
        peft_config=peft_config,
    )

    trainer.train()
    trainer.save_model(args.out_dir)
    tokenizer.save_pretrained(args.out_dir)

    export_dir = Path(args.merge_export_dir)
    export_dir.mkdir(parents=True, exist_ok=True)
    if args.backend == "unsloth":
        model.save_pretrained_merged(str(export_dir), tokenizer, save_method="merged_16bit")
    else:
        merged = trainer.model.merge_and_unload()
        merged.save_pretrained(str(export_dir))
        tokenizer.save_pretrained(str(export_dir))
    print(f"[grpo] Exported merged BF16 model to {export_dir}")


if __name__ == "__main__":
    main()
