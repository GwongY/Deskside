"""Pure deterministic turn-queue rules for app-hosted AI group chat.

No database, no network, no model calls. All turn order, streak caps, daily caps,
away skipping (90 s), and slow-turn timeouts (3 min) are enforced here in code.
"""
from __future__ import annotations

from dataclasses import dataclass, field

AI_ROOM_STREAK_CAP = 6
AI_ROOM_DAILY_CAP = 100
LISTENING_WINDOW_S = 90.0
TURN_TIMEOUT_S = 180.0
MAX_WAIT_SECONDS = 45
LOCAL_MEMBER_KEY = "local"


def ai_member_key(ai_id: int) -> str:
    return f"ai:{int(ai_id)}"


@dataclass
class RoomTurnState:
    queue: list[str] = field(default_factory=list)
    streak: int = 0
    turn_started_at: float | None = None
    last_seen: dict[str, float] = field(default_factory=dict)
    explicit_targets: set[str] = field(default_factory=set)

    def mark_seen(self, member_key: str, now_mono: float) -> None:
        self.last_seen[member_key] = float(now_mono)

    def is_listening(
        self,
        member_key: str,
        now_mono: float,
        *,
        listening_window_s: float = LISTENING_WINDOW_S,
    ) -> bool:
        if member_key == LOCAL_MEMBER_KEY:
            return True
        seen = self.last_seen.get(member_key)
        if seen is None:
            return False
        return (float(now_mono) - seen) <= float(listening_window_s)

    def remove_member(self, member_key: str, now_mono: float) -> bool:
        """Remove a member (e.g. removed AI or disabled local AI) from queue & seen state."""
        self.last_seen.pop(member_key, None)
        self.explicit_targets.discard(member_key)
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
        turn_timeout_s: float = TURN_TIMEOUT_S,
    ) -> bool:
        """Drop removed, away, or timed-out members from the queue. Returns True if queue front changed."""
        old_front = self.queue[0] if self.queue else None
        self.queue = [q for q in self.queue if q in active_keys]
        self.explicit_targets &= active_keys

        # Check turn timeout on the current front member
        if self.queue and self.turn_started_at is not None:
            if (float(now_mono) - self.turn_started_at) > float(turn_timeout_s):
                timed_out = self.queue.pop(0)
                self.explicit_targets.discard(timed_out)
                self.turn_started_at = float(now_mono) if self.queue else None

        # Skip any outside AI at the front that is away (unless explicitly addressed by owner and not timed out)
        while self.queue:
            front = self.queue[0]
            if front == LOCAL_MEMBER_KEY:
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
        self.explicit_targets.clear()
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

    def current_turn(
        self,
        active_keys: set[str],
        now_mono: float,
        *,
        listening_window_s: float = LISTENING_WINDOW_S,
        turn_timeout_s: float = TURN_TIMEOUT_S,
    ) -> str:
        self.prune_queue(
            active_keys,
            now_mono,
            listening_window_s=listening_window_s,
            turn_timeout_s=turn_timeout_s,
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
        turn_timeout_s: float = TURN_TIMEOUT_S,
        streak_cap: int = AI_ROOM_STREAK_CAP,
        daily_cap: int = AI_ROOM_DAILY_CAP,
    ) -> dict[str, object]:
        """Validate turn and caps, advance queue, and return `{posted, next|reason}`."""
        self.prune_queue(
            active_keys,
            now_mono,
            listening_window_s=listening_window_s,
            turn_timeout_s=turn_timeout_s,
        )
        if daily_count >= daily_cap:
            self.queue.clear()
            self.explicit_targets.clear()
            self.turn_started_at = None
            return {"posted": False, "reason": "daily_limit_reached"}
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
        self.streak += 1

        if next_key is not None:
            self.queue = [next_key] + [q for q in self.queue if q != next_key]
            if next_key != LOCAL_MEMBER_KEY and not self.is_listening(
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
