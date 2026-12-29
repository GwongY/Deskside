from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class ApprovalError(Exception):
    """Base error for T2 approval validation failures."""


class ApprovalExpiredError(ApprovalError):
    """Token TTL elapsed before approval was submitted."""


class ApprovalTamperedError(ApprovalError):
    """Signature or bound request parameters do not match."""


class ApprovalReplayError(ApprovalError):
    """Token was already consumed."""


class AutomationBiasGuardError(ApprovalError):
    """User is approving T2 prompts too fast without reviewing; require explicit diff ack."""


@dataclass(frozen=True)
class ApprovalProposal:
    token_id: str
    action_type: str
    target: str
    arguments: dict[str, Any]
    policy_version: str
    issued_at: float
    expires_at: float
    signature: str
    diff_summary: str
    require_diff_ack: bool = False


@dataclass
class ApprovalBroker:
    """Issues and verifies single-use, request-bound T2 approval tokens."""

    secret_key: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    policy_version: str = "v1"
    ttl_seconds: float = 300.0
    fast_click_threshold_s: float = 1.5
    fast_click_streak_limit: int = 3
    # Sends (T2S) get stricter re-confirm rules: a click sooner than `send_min_review_s` after the
    # card appeared, or within `send_cooldown_s` of any other approval, needs a deliberate 2nd click.
    strict_action_types: frozenset[str] = frozenset({"send_email"})
    send_min_review_s: float = 3.0
    send_cooldown_s: float = 30.0
    clock: Callable[[], float] = time.time
    # Told what became of a card: "approved", "declined" or "expired" (safety/approval_history.py). Never decides anything.
    on_decision: Callable[[str, ApprovalProposal], None] | None = None

    _pending: dict[str, ApprovalProposal] = field(default_factory=dict, init=False, repr=False)
    # token_id -> expires_at; kept only until expiry (after that the token is unknown anyway)
    _consumed: dict[str, float] = field(default_factory=dict, init=False, repr=False)
    _recent_latencies: deque[float] = field(default_factory=lambda: deque(maxlen=10), init=False, repr=False)
    _last_consumed_at: float | None = field(default=None, init=False, repr=False)

    @staticmethod
    def _canonical_payload(
        token_id: str,
        action_type: str,
        target: str,
        arguments: dict[str, Any],
        policy_version: str,
        issued_at: float,
        expires_at: float,
    ) -> bytes:
        body = {
            "token_id": token_id,
            "action_type": action_type,
            "target": target,
            "arguments": arguments,
            "policy_version": policy_version,
            "issued_at": round(issued_at, 3),
            "expires_at": round(expires_at, 3),
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")

    def _sign(self, payload: bytes) -> str:
        return hmac.new(self.secret_key, payload, hashlib.sha256).hexdigest()

    def _prune(self, now: float) -> None:
        """Drop expired proposals and spent tokens so a long-running sidecar does not grow."""
        for token_id in [t for t, p in self._pending.items() if now > p.expires_at]:
            self._tell("expired", self._pending.pop(token_id))
        for token_id in [t for t, exp in self._consumed.items() if now > exp]:
            del self._consumed[token_id]

    def _tell(self, decision: str, proposal: ApprovalProposal) -> None:
        if self.on_decision is None:
            return
        try:
            self.on_decision(decision, proposal)
        except Exception:  # noqa: BLE001 - a history that cannot be written never blocks or allows a step
            pass

    def _is_rubber_stamping(self) -> bool:
        if len(self._recent_latencies) < self.fast_click_streak_limit:
            return False
        tail = list(self._recent_latencies)[-self.fast_click_streak_limit :]
        return all(lat < self.fast_click_threshold_s for lat in tail)

    def propose(
        self,
        *,
        action_type: str,
        target: str,
        arguments: dict[str, Any],
        diff_summary: str,
    ) -> ApprovalProposal:
        now = self.clock()
        self._prune(now)
        expires = now + self.ttl_seconds
        token_id = secrets.token_urlsafe(18)
        payload = self._canonical_payload(
            token_id=token_id,
            action_type=action_type,
            target=target,
            arguments=arguments,
            policy_version=self.policy_version,
            issued_at=now,
            expires_at=expires,
        )
        proposal = ApprovalProposal(
            token_id=token_id,
            action_type=action_type,
            target=target,
            arguments=dict(arguments),
            policy_version=self.policy_version,
            issued_at=now,
            expires_at=expires,
            signature=self._sign(payload),
            diff_summary=diff_summary,
            require_diff_ack=self._is_rubber_stamping(),
        )
        self._pending[token_id] = proposal
        return proposal

    def peek(self, token_id: str) -> ApprovalProposal | None:
        """Return a pending, unexpired proposal without consuming it (or None)."""
        self._prune(self.clock())
        return self._pending.get(token_id)

    def list_pending(self) -> list[ApprovalProposal]:
        """Return all currently open, unexpired approval proposals (read-only)."""
        self._prune(self.clock())
        return list(self._pending.values())

    def revoke(self, token_id: str) -> bool:
        """Invalidate a pending proposal so it can never be confirmed after re-staging."""
        proposal = self._pending.pop(token_id, None)
        if proposal is None:
            return False
        self._consumed[token_id] = proposal.expires_at
        return True

    def decline(self, token_id: str) -> bool:
        """The owner said no: the card can never be approved later."""
        proposal = self.peek(token_id)
        if proposal is None or not self.revoke(token_id):
            return False
        self._tell("declined", proposal)
        return True

    def verify_and_consume(
        self,
        *,
        token_id: str,
        signature: str,
        action_type: str,
        target: str,
        arguments: dict[str, Any],
        diff_acknowledged: bool = False,
    ) -> ApprovalProposal:
        if token_id in self._consumed:
            raise ApprovalReplayError("Approval token has already been used.")

        proposal = self._pending.get(token_id)
        if proposal is None:
            raise ApprovalTamperedError("Unknown approval token.")

        now = self.clock()
        if now > proposal.expires_at:
            self._pending.pop(token_id, None)
            self._tell("expired", proposal)
            raise ApprovalExpiredError("Approval token expired; request a fresh proposal.")

        expected_payload = self._canonical_payload(
            token_id=proposal.token_id,
            action_type=action_type,
            target=target,
            arguments=arguments,
            policy_version=self.policy_version,
            issued_at=proposal.issued_at,
            expires_at=proposal.expires_at,
        )
        expected_sig = self._sign(expected_payload)
        if not hmac.compare_digest(expected_sig, signature) or not hmac.compare_digest(
            expected_sig, proposal.signature
        ):
            raise ApprovalTamperedError("Action target, arguments, or policy version do not match signed approval.")

        latency = max(0.0, now - proposal.issued_at)
        self._recent_latencies.append(latency)

        if (proposal.require_diff_ack or self._is_rubber_stamping()) and not diff_acknowledged:
            raise AutomationBiasGuardError(
                "Rapid T2 approval streak detected (<1.5s). Please review the action diff and confirm explicitly."
            )
        if proposal.action_type in self.strict_action_types and not diff_acknowledged:
            if latency < self.send_min_review_s:
                raise AutomationBiasGuardError(
                    "This email was approved seconds after it appeared. Read it, then confirm again.")
            if self._last_consumed_at is not None and now - self._last_consumed_at < self.send_cooldown_s:
                raise AutomationBiasGuardError(
                    "You approved another action seconds ago. Read this email, then confirm again.")

        self._pending.pop(token_id, None)
        self._consumed[token_id] = proposal.expires_at
        self._last_consumed_at = now
        self._tell("approved", proposal)
        return proposal
