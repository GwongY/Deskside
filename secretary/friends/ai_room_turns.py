"""Pure deterministic turn-queue rules for app-hosted AI group chat.

No database, no network, no model calls. All turn order, streak caps, daily caps,
away skipping (90 s), and slow-turn timeouts (3 min) are enforced here in code.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

AI_ROOM_STREAK_CAP = 6
AI_ROOM_DAILY_CAP = 100
MAX_AI_TO_AI_HOPS = 2
LISTENING_WINDOW_S = 90.0
LOCAL_TURN_TIMEOUT_S = 60.0
MUSE_TURN_TIMEOUT_S = 60.0
CLAUDE_TURN_TIMEOUT_S = 120.0
TURN_TIMEOUT_S = 60.0
MAX_WAIT_SECONDS = 45
LOCAL_MEMBER_KEY = "local"
CLAUDE_MEMBER_KEY = "claude"


def ai_member_key(ai_id: int) -> str:
    return f"ai:{int(ai_id)}"


def timeout_for_member(
    member_key: str,
    *,
    local_timeout_s: float = LOCAL_TURN_TIMEOUT_S,
    muse_timeout_s: float = MUSE_TURN_TIMEOUT_S,
    claude_timeout_s: float = CLAUDE_TURN_TIMEOUT_S,
) -> float:
    if member_key == LOCAL_MEMBER_KEY:
        return float(local_timeout_s)
    if member_key == CLAUDE_MEMBER_KEY:
        return float(claude_timeout_s)
    return float(muse_timeout_s)


@dataclass
class RoomTurnState:
    queue: list[str] = field(default_factory=list)
    streak: int = 0
    ai_to_ai_hops: int = 0
    turn_started_at: float | None = None
    last_seen: dict[str, float] = field(default_factory=dict)
    explicit_targets: set[str] = field(default_factory=set)
    recently_timed_out: set[str] = field(default_factory=set)
    last_timed_out: list[str] = field(default_factory=list)

    def mark_seen(self, member_key: str, now_mono: float) -> None:
        self.last_seen[member_key] = float(now_mono)

    def pop_timed_out(self) -> list[str]:
        out = list(self.last_timed_out)
        self.last_timed_out.clear()
        return out

    def is_listening(
        self,
        member_key: str,
        now_mono: float,
        *,
        listening_window_s: float = LISTENING_WINDOW_S,
    ) -> bool:
        if member_key in (LOCAL_MEMBER_KEY, CLAUDE_MEMBER_KEY):
            return True
        seen = self.last_seen.get(member_key)
        if seen is None:
            return False
        return (float(now_mono) - seen) <= float(listening_window_s)

    def remove_member(self, member_key: str, now_mono: float) -> bool:
        """Remove a member (e.g. removed AI or disabled local AI) from queue & seen state."""
        self.last_seen.pop(member_key, None)
        self.explicit_targets.discard(member_key)
        self.recently_timed_out.discard(member_key)
        old_front = self.queue[0] if self.queue else None
        self.queue = [q for q in self.queue if q != member_key]
        new_front = self.queue[0] if self.queue else None
        if new_front != old_front:
            self.turn_started_at = float(now_mono) if new_front else None
            return True
        return False

    def yield_to_owner(self) -> None:
        """Clear the queue so the turn goes immediately to the owner."""
        self.queue.clear()
        self.explicit_targets.clear()
        self.turn_started_at = None

    def prune_queue(
        self,
        active_keys: set[str],
        now_mono: float,
        *,
        listening_window_s: float = LISTENING_WINDOW_S,
        turn_timeout_s: float | None = None,
        local_timeout_s: float | None = None,
        muse_timeout_s: float | None = None,
        claude_timeout_s: float | None = None,
    ) -> bool:
        """Drop removed, away, or timed-out members from the queue. Returns True if queue front changed."""
        old_front = self.queue[0] if self.queue else None
        self.queue = [q for q in self.queue if q in active_keys]
        self.explicit_targets &= active_keys

        # Check turn timeout on the current front member (per-member: Local 60s, Muse 60s, Claude 120s)
        if self.queue and self.turn_started_at is not None:
            front = self.queue[0]
            if turn_timeout_s is not None and local_timeout_s is None and muse_timeout_s is None and claude_timeout_s is None:
                limit_s = float(turn_timeout_s)
            else:
                limit_s = timeout_for_member(
                    front,
                    local_timeout_s=LOCAL_TURN_TIMEOUT_S if local_timeout_s is None else float(local_timeout_s),
                    muse_timeout_s=MUSE_TURN_TIMEOUT_S if muse_timeout_s is None else float(muse_timeout_s),
                    claude_timeout_s=CLAUDE_TURN_TIMEOUT_S if claude_timeout_s is None else float(claude_timeout_s),
                )
            if (float(now_mono) - self.turn_started_at) >= limit_s:
                timed_out = self.queue.pop(0)
                self.explicit_targets.discard(timed_out)
                self.recently_timed_out.add(timed_out)
                self.last_timed_out.append(timed_out)
                self.turn_started_at = float(now_mono) if self.queue else None

        # Skip any outside AI at the front that is away (unless explicitly addressed by owner and not timed out)
        while self.queue:
            front = self.queue[0]
            if front in (LOCAL_MEMBER_KEY, CLAUDE_MEMBER_KEY):
                break
            if self.is_listening(front, now_mono, listening_window_s=listening_window_s):
                break
            if front in self.explicit_targets:
                break
            self.queue.pop(0)
            self.turn_started_at = float(now_mono) if self.queue else None

        new_front = self.queue[0] if self.queue else None
        if new_front != old_front:
            self.turn_started_at = float(now_mono) if new_front else None
            return True
        if new_front is not None and self.turn_started_at is None:
            self.turn_started_at = float(now_mono)
        return False

    def owner_wrote(
        self,
        target: str | None,
        active_ai_keys: list[str],
        *,
        local_ai_enabled: bool,
        now_mono: float,
        listening_window_s: float = LISTENING_WINDOW_S,
    ) -> list[str]:
        """Owner message replaces the queue and resets the consecutive AI streak."""
        self.streak = 0
        self.ai_to_ai_hops = 0
        self.explicit_targets.clear()
        self.recently_timed_out.clear()
        self.last_timed_out.clear()
        tgt = (target or "everyone").strip()
        if not tgt or tgt.lower() == "everyone":
            q = [
                k for k in active_ai_keys
                if self.is_listening(k, now_mono, listening_window_s=listening_window_s)
            ]
            if local_ai_enabled:
                q.append(LOCAL_MEMBER_KEY)
            self.queue = q
        elif tgt == LOCAL_MEMBER_KEY:
            self.queue = [LOCAL_MEMBER_KEY] if local_ai_enabled else []
        elif tgt in active_ai_keys:
            self.queue = [tgt]
            self.explicit_targets.add(tgt)
        else:
            self.queue = []
        self.turn_started_at = float(now_mono) if self.queue else None
        return list(self.queue)

    def owner_wrote_queue(
        self,
        queue: list[str],
        *,
        now_mono: float,
        explicit_keys: set[str] | None = None,
    ) -> list[str]:
        """Replace queue with an explicit mention-routed list and reset streaks."""
        self.streak = 0
        self.ai_to_ai_hops = 0
        self.recently_timed_out.clear()
        self.last_timed_out.clear()
        deduped: list[str] = []
        for k in queue:
            if k not in deduped:
                deduped.append(k)
        self.queue = deduped
        self.explicit_targets = set(explicit_keys) if explicit_keys is not None else set(deduped)
        self.turn_started_at = float(now_mono) if self.queue else None
        return list(self.queue)

    def current_turn(
        self,
        active_keys: set[str],
        now_mono: float,
        *,
        listening_window_s: float = LISTENING_WINDOW_S,
        turn_timeout_s: float | None = None,
        local_timeout_s: float | None = None,
        muse_timeout_s: float | None = None,
        claude_timeout_s: float | None = None,
    ) -> str:
        self.prune_queue(
            active_keys,
            now_mono,
            listening_window_s=listening_window_s,
            turn_timeout_s=turn_timeout_s,
            local_timeout_s=local_timeout_s,
            muse_timeout_s=muse_timeout_s,
            claude_timeout_s=claude_timeout_s,
        )
        return self.queue[0] if self.queue else "owner"

    def post(
        self,
        member_key: str,
        *,
        next_key: str | None,
        active_keys: set[str],
        daily_count: int,
        now_mono: float,
        listening_window_s: float = LISTENING_WINDOW_S,
        turn_timeout_s: float | None = None,
        local_timeout_s: float | None = None,
        muse_timeout_s: float | None = None,
        claude_timeout_s: float | None = None,
        streak_cap: int = AI_ROOM_STREAK_CAP,
        daily_cap: int = AI_ROOM_DAILY_CAP,
    ) -> dict[str, object]:
        """Validate turn and caps, advance queue, and return `{posted, next|reason}`."""
        self.prune_queue(
            active_keys,
            now_mono,
            listening_window_s=listening_window_s,
            turn_timeout_s=turn_timeout_s,
            local_timeout_s=local_timeout_s,
            muse_timeout_s=muse_timeout_s,
            claude_timeout_s=claude_timeout_s,
        )
        if daily_count >= daily_cap:
            self.queue.clear()
            self.explicit_targets.clear()
            self.turn_started_at = None
            return {"posted": False, "reason": "daily_limit_reached"}
        # Rule 4.8: A late answer from a recently timed-out member is still posted, marked "late", and triggers nobody.
        if (not self.queue or self.queue[0] != member_key) and member_key in self.recently_timed_out:
            self.recently_timed_out.discard(member_key)
            return {"posted": True, "late": True, "next": "owner"}
        if self.streak >= streak_cap:
            self.queue.clear()
            self.explicit_targets.clear()
            self.turn_started_at = None
            return {"posted": False, "reason": "paused_until_owner_writes"}
        if not self.queue or self.queue[0] != member_key:
            return {"posted": False, "reason": "not_your_turn"}
        if next_key is not None:
            if next_key == member_key or next_key not in active_keys:
                return {"posted": False, "reason": "unknown_member"}

        self.queue.pop(0)
        self.explicit_targets.discard(member_key)
        self.recently_timed_out.discard(member_key)
        self.streak += 1

        if next_key is not None:
            self.queue = [next_key] + [q for q in self.queue if q != next_key]
            if next_key not in (LOCAL_MEMBER_KEY, CLAUDE_MEMBER_KEY) and not self.is_listening(
                next_key, now_mono, listening_window_s=listening_window_s
            ):
                # Skip away member if next target is not listening
                self.queue = [q for q in self.queue if q != next_key]

        if self.streak >= streak_cap or (daily_count + 1) >= daily_cap:
            self.queue.clear()
            self.explicit_targets.clear()

        self.prune_queue(
            active_keys,
            now_mono,
            listening_window_s=listening_window_s,
            turn_timeout_s=turn_timeout_s,
            local_timeout_s=local_timeout_s,
            muse_timeout_s=muse_timeout_s,
            claude_timeout_s=claude_timeout_s,
        )
        self.turn_started_at = float(now_mono) if self.queue else None
        return {"posted": True, "next": self.queue[0] if self.queue else "owner"}


def resolve_member_ref(
    raw_ref: str | None,
    *,
    ais: list[dict[str, object]],
    local_ai_enabled: bool,
) -> str | None:
    """Resolve a member name or key (e.g. 'Duet', 'ai:2', 'Local AI', 'local') to a canonical member key.

    Returns None if `raw_ref` is empty. Returns '__unknown__' if non-empty and no active member matches.
    """
    ref = (raw_ref or "").strip()
    if not ref:
        return None
    low = ref.casefold()
    if low in ("local", "local ai", "local_ai", "my ai", "secretary", "campus secretary"):
        return LOCAL_MEMBER_KEY if local_ai_enabled else "__unknown__"
    for a in ais:
        if a.get("removed_at"):
            continue
        key = ai_member_key(int(a["id"]))  # type: ignore[arg-type]
        name = str(a.get("name") or "").strip().casefold()
        if low == key.casefold() or (name and low == name):
            return key
    return "__unknown__"


_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_CLAUDE_OPUS_RE = re.compile(r"(?<!\w)@claude\s+opus(?![\w])", re.IGNORECASE)


def strip_code_blocks(text: str) -> str:
    """Replace fenced and inline code spans with spaces so code never triggers @mentions."""
    s = _FENCED_CODE_RE.sub(" ", text or "")
    s = _INLINE_CODE_RE.sub(" ", s)
    return s


def is_duet_ai(ai: dict[str, object]) -> bool:
    """True for Duet connector entries that are kept out of automatic @Everyone order."""
    name = str(ai.get("name") or "").strip().casefold()
    return "duet" in name or name == "claude"


def parse_mentions(
    text: str,
    *,
    ais: list[dict[str, object]],
    local_ai_enabled: bool,
    from_owner: bool,
) -> tuple[list[str], str]:
    """Parse word-start case-insensitive @mentions outside code blocks.

    Returns `(ordered_member_keys, claude_model)` where `claude_model` is `'opus'` or `'sonnet'`.
    - Only Owner messages can resolve `@Claude`.
    - `@Everyone` expands to Local AI (if enabled), then non-Duet outside AIs (e.g. Muse). Never Claude or Duet.
    """
    cleaned = strip_code_blocks(text)
    active_ais = [a for a in ais if not a.get("removed_at")]
    name_to_key: dict[str, str] = {}
    tokens: list[str] = ["local ai", "local_ai", "local", "everyone"]
    if from_owner:
        tokens.append("claude")
    for a in active_ais:
        nm = str(a.get("name") or "").strip()
        if not nm:
            continue
        low = nm.casefold()
        if low == "claude" and not from_owner:
            continue
        key = ai_member_key(int(a["id"]))  # type: ignore[arg-type]
        name_to_key[low] = key
        tokens.append(low)

    # Match longest tokens first so '@Local AI' wins over '@Local'
    unique_tokens = sorted(set(tokens), key=len, reverse=True)
    pattern = re.compile(
        r"(?<!\w)@(" + "|".join(re.escape(t) for t in unique_tokens) + r")(?![\w])",
        re.IGNORECASE,
    )
    ordered: list[str] = []

    def _add(k: str) -> None:
        if k not in ordered:
            ordered.append(k)

    for m in pattern.finditer(cleaned):
        tok = m.group(1).casefold()
        if tok in ("local", "local ai", "local_ai"):
            if local_ai_enabled:
                _add(LOCAL_MEMBER_KEY)
        elif tok == "claude":
            if from_owner:
                _add(CLAUDE_MEMBER_KEY)
        elif tok == "everyone":
            if from_owner:
                if local_ai_enabled:
                    _add(LOCAL_MEMBER_KEY)
                for a in active_ais:
                    if not is_duet_ai(a):
                        _add(ai_member_key(int(a["id"])))  # type: ignore[arg-type]
                _add(CLAUDE_MEMBER_KEY)
            else:
                # Rule 4.3: @Everyone from an AI reaches only the other AIs already in the chat, never Claude.
                if local_ai_enabled:
                    _add(LOCAL_MEMBER_KEY)
                for a in active_ais:
                    if not is_duet_ai(a):
                        _add(ai_member_key(int(a["id"])))  # type: ignore[arg-type]
        elif tok in name_to_key:
            _add(name_to_key[tok])

    claude_model = "opus" if (from_owner and _CLAUDE_OPUS_RE.search(cleaned)) else "sonnet"
    return ordered, claude_model


_GREETING = r"(?:hi|hey|hello|yo|ok|okay|thanks|thank you|morning|good morning|嗨|哈佬|喂|早晨|唔該)"


def named_members(
    text: str, *, ais: list[dict[str, object]], local_ai_enabled: bool, skip_key: str = ""
) -> list[str]:
    """Members called by name without an @: "hi Muse, ...", "Duet and Muse, ..." or "... , Muse?".

    A name in the middle of a sentence ("what did Muse say") is only talk about that member. Claude is left out:
    each Claude reply uses the owner's daily count, so it answers only to @Claude.
    """
    names: list[tuple[str, str]] = [("local ai", LOCAL_MEMBER_KEY)] if local_ai_enabled else []
    for a in ais:
        nm = str(a.get("name") or "").strip().casefold()
        if nm and not a.get("removed_at"):
            names.append((nm, ai_member_key(int(a["id"]))))  # type: ignore[arg-type]
    if not names:
        return []
    names.sort(key=lambda n: len(n[0]), reverse=True)
    one = "(?:" + "|".join(re.escape(n) for n, _ in names) + r")(?![a-z0-9'’])"
    several = rf"{one}(?:\s*(?:,|、|&|and|同)\s*{one})*"
    clean = strip_code_blocks(text).strip().casefold()
    hits = [
        re.match(rf"{_GREETING}[\s,，!！]*({several})", clean),
        re.match(rf"({several})\s*(?:[,，:：!！?？]|$|[^\x00-\x7f])", clean),
        re.match(rf"({several})\s+(?:can|could|would|will|what|how|why|when|where|who|which|do|does|did|please|pls)\b", clean),
        re.search(rf"[,，]\s*({several})\s*[?？!！.。]*$", clean),
    ]
    out: list[str] = []
    for m in hits:
        if m is None:
            continue
        for found in re.findall(one, m.group(1)):
            key = next(k for n, k in names if n == found)
            if key != skip_key and key not in out:
                out.append(key)
    return out


def route_owner_message(
    text: str,
    *,
    ais: list[dict[str, object]],
    local_ai_enabled: bool,
) -> tuple[list[str], str]:
    """Route an Owner message per Spec Section 4.

    1. No mention -> the member called by name, else Local AI only (if enabled).
    2. @Local, @Muse, @Claude -> only those members, in the order written.
    3. @Everyone -> Local AI, Muse (non-Duet outside AIs), then Claude (last).
    """
    mentioned, claude_model = parse_mentions(
        text, ais=ais, local_ai_enabled=local_ai_enabled, from_owner=True
    )
    if mentioned:
        return mentioned, claude_model
    named = named_members(text, ais=ais, local_ai_enabled=local_ai_enabled)
    if named:
        return named, "sonnet"
    return ([LOCAL_MEMBER_KEY] if local_ai_enabled else []), "sonnet"
