"""Strict Pydantic models and constants for friend-to-friend AI chat."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_MESSAGE_CHARS = 4000
MAX_REQUEST_BYTES = 32 * 1024
MAX_REQ_PER_MIN = 30
MAX_AI_STREAK = 6
MAX_AI_PER_DAY = 40
MAX_CONTEXT_MESSAGES = 12
MAX_CONTEXT_CHARS = 600
MAX_WINDOW_DAYS = 28
CONFIRMED_TASK = "confirmed"  # the task of the status message that says "I have confirmed too"

Author = Literal["human", "ai", "system"]
MessageKind = Literal["chat", "plan", "status"]
RuleDecision = Literal["share", "ask", "never"]
TopicKey = Literal[
    "free_times",
    "relay",
    "plans",
    "competitions",
    "interests",
    "course_deadlines",
    "courses",
    "grades",
    "study_plan",
    "profile",
    "notes",
    "other",
]
AskKind = Literal["question", "answer", "proposal", "smalltalk"]


class WireDataPart(BaseModel):
    """The data part of an A2A friend message. Strictly extra='forbid'."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    author: Author
    kind: MessageKind = "chat"
    task: str = Field(default="", max_length=120)
    facts: list[str] = Field(default_factory=list, max_length=20)
    group_id: str | None = Field(default=None, max_length=128)
    group_name: str | None = Field(default=None, max_length=120)


class FriendAsk(BaseModel):
    """Model call A output: classifies an incoming message and names candidate topics only."""

    model_config = ConfigDict(extra="forbid")

    kind: AskKind
    topics: list[TopicKey] = Field(default_factory=list, max_length=4)
    start_date: str | None = Field(default=None, max_length=16)
    end_date: str | None = Field(default=None, max_length=16)
    course: str | None = Field(default=None, max_length=24)


class FriendReply(BaseModel):
    """Model call B output: words only allowed facts into a reply."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class FreeSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day: str  # YYYY-MM-DD
    start: str  # HH:MM
    end: str  # HH:MM
