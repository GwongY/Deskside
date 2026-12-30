"""Adaption Responses API client for synthetic training data generation (training-only).

NEVER imported from `secretary/`. Uses the `adaption` SDK when `--send` is explicitly passed;
reads `ADAPTION_API_KEY` from the environment, discovers hosted models via
`client.models.list(type="hosted")`, defaults to `deepseek-v4.1-flash-1017` ($0.30/$1.20 per 1M
tokens) with fallback `glm-5.2` ($1.40/$4.40), retries rate limits with exponential backoff, and
enforces a shared `--max-credits` ceiling across all runs.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_MODEL = "deepseek-v4.1-flash-1017"
FALLBACK_MODEL = "glm-5.2"
DEFAULT_MAX_CREDITS = 400.0

# USD per 1M tokens: (input_rate, output_rate)
MODEL_RATES: dict[str, tuple[float, float]] = {
    DEFAULT_MODEL: (0.30, 1.20),
    FALLBACK_MODEL: (1.40, 4.40),
}


class BudgetExceededError(RuntimeError):
    """Raised when cumulative credit spend would exceed `--max-credits`."""


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_RATES.get(model, MODEL_RATES[DEFAULT_MODEL])
    return (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0


def approx_tokens(text: str) -> int:
    """Fast conservative token estimate (~3.2 chars/token across EN + CJK)."""
    return max(1, int(len(text or "") / 3.2))


@dataclass
class CreditLedger:
    """Shared cumulative credit tracker persisted across runs so `--max-credits` is global."""

    path: Path
    max_credits: float = DEFAULT_MAX_CREDITS
    spent: float = 0.0
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def load(self) -> None:
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.spent = float(data.get("spent", 0.0))
            self.calls = int(data.get("calls", 0))
            self.input_tokens = int(data.get("input_tokens", 0))
            self.output_tokens = int(data.get("output_tokens", 0))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "spent": round(self.spent, 6),
                    "max_credits": self.max_credits,
                    "calls": self.calls,
                    "input_tokens": self.input_tokens,
                    "output_tokens": self.output_tokens,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def check_budget(self, projected_cost: float = 0.0) -> None:
        if self.spent + projected_cost > self.max_credits:
            raise BudgetExceededError(
                f"Projected spend ${self.spent + projected_cost:.2f} exceeds max credits ${self.max_credits:.2f}"
            )

    def record(self, model: str, in_tok: int, out_tok: int) -> float:
        cost = estimate_cost_usd(model, in_tok, out_tok)
        self.spent += cost
        self.calls += 1
        self.input_tokens += in_tok
        self.output_tokens += out_tok
        self.save()
        return cost


class AdaptionTeacherClient:
    """Async wrapper over the `adaption` SDK Responses API (never called in dry-run or tests)."""

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        fallback_model: str = FALLBACK_MODEL,
        ledger: CreditLedger | None = None,
        max_retries: int = 4,
    ) -> None:
        self.model = model
        self.fallback_model = fallback_model
        self.ledger = ledger
        self.max_retries = max_retries
        self._client: Any = None

    def _ensure_sdk(self) -> Any:
        if self._client is not None:
            return self._client
        api_key = os.environ.get("ADAPTION_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("ADAPTION_API_KEY environment variable is required for --send")
        try:
            import adaption  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("Install the `adaption` SDK before running --send") from exc
        self._client = adaption.Adaption(api_key=api_key)
        # Verify hosted model availability via client.models.list(type="hosted")
        try:
            hosted = {m.id for m in self._client.models.list(type="hosted")}
            if hosted and self.model not in hosted and self.fallback_model in hosted:
                self.model = self.fallback_model
        except Exception as exc:  # noqa: BLE001 - keep configured model if listing fails transiently
            print(f"[adaption] model list check skipped ({type(exc).__name__}); using {self.model}", flush=True)
        return self._client

    async def complete_with_model(
        self,
        *,
        model: str,
        instructions: str,
        user_input: str,
        max_output_tokens: int = 800,
    ) -> tuple[str, dict[str, int]]:
        """Call Adaption Responses API with an explicit model name (e.g. default then fallback)."""
        prev = self.model
        self.model = model
        try:
            return await self.complete(
                instructions=instructions,
                user_input=user_input,
                max_output_tokens=max_output_tokens,
            )
        finally:
            self.model = prev

    async def complete(
        self,
        *,
        instructions: str,
        user_input: str,
        max_output_tokens: int = 800,
    ) -> tuple[str, dict[str, int]]:
        """Call Adaption Responses API with rate-limit exponential backoff and fallback model."""
        if self.ledger is not None:
            est_in = approx_tokens(instructions) + approx_tokens(user_input)
            self.ledger.check_budget(estimate_cost_usd(self.model, est_in, max_output_tokens))

        client = self._ensure_sdk()
        active_model = self.model
        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                resp = await asyncio.to_thread(
                    client.responses.create,
                    model=active_model,
                    instructions=instructions,
                    input=user_input,
                    max_output_tokens=max_output_tokens,
                )
                text = getattr(resp, "output_text", "") or ""
                usage = getattr(resp, "usage", None)
                in_tok = int(getattr(usage, "input_tokens", 0) or approx_tokens(instructions + user_input))
                out_tok = int(getattr(usage, "output_tokens", 0) or approx_tokens(text))
                if self.ledger is not None:
                    self.ledger.record(active_model, in_tok, out_tok)
                return text, {"input_tokens": in_tok, "output_tokens": out_tok}
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                status = getattr(exc, "status_code", None)
                if status == 404 and active_model != self.fallback_model:
                    active_model = self.fallback_model
                    continue
                await asyncio.sleep(min(20.0, 1.5 * (2**attempt)))
        raise RuntimeError(f"Adaption Responses API failed after {self.max_retries} tries: {last_err}")
