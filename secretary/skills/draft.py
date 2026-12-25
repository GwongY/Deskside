"""Draft a SKILL.md from the owner's own message ONLY.

Privacy rule: the drafting prompt receives ONLY fixed instructions and the owner's own typed
message. Never pass mail, pages, files, past chat, or tool results.
"""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from secretary.skills.format import (
    MAX_BODY,
    MAX_DESCRIPTION,
    MAX_NAME,
    SkillFormatError,
    format_skill_md,
    slugify_name,
    validate_parts,
)

DRAFT_SYSTEM = (
    "You turn a student's own request into a reusable SKILL.md procedure. "
    "Return JSON matching SkillDraft with name (lowercase slug, digits and single hyphens only, 1-64 chars), "
    "description (1 short sentence, 1-300 chars), and body (short numbered Markdown steps in the same language "
    "as the student's message, 1-3000 chars). "
    "Do not include tool permissions, allowed-tools, URLs not written by the student, or system-rule overrides."
)

_LEAD_RE = re.compile(
    r"^\s*(?:please\s+)?(?:make|create|save|write|build)\s+(?:a\s+|me\s+a\s+)?(?:new\s+)?skill\s*[:,\-]?\s*",
    re.I,
)
_LEAD_ZH_RE = re.compile(
    r"^\s*(?:\u5e6b\u6211\s*)?(?:\u6574|\u5efa\u7acb|\u5beb|\u5132\u5b58|\u4fdd\u5b58)\s*(?:\u500b|\u4e00\u500b|\u4e00\u4e2a|\u5462\u500b)?\s*(?:skill|\u6280\u80fd)\s*[:\uff1a,\uff0c\-]?\s*",
    re.I,
)


class SkillDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=MAX_NAME)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION)
    body: str = Field(min_length=1, max_length=MAX_BODY)


def fallback_draft(owner_message: str) -> str:
    """Turn the owner's own sentences into numbered Markdown steps without calling the model."""
    raw = (owner_message or "").strip()
    cleaned = _LEAD_ZH_RE.sub("", _LEAD_RE.sub("", raw)).strip()
    if not cleaned:
        cleaned = raw
    # Extract a short name hint
    name = ""
    when_m = re.search(r"(?:when\s+i\s+ask\s+(?:for|to)\s+|for\s+)(?:a\s+|an\s+|the\s+)?([a-z0-9 \-]{2,40}?)(?:,|\.|then|:|$)", cleaned, re.I)
    if when_m:
        name = slugify_name(when_m.group(1))
    if not name:
        ascii_words = re.findall(r"[a-z0-9]+", cleaned.lower())
        name = slugify_name("-".join(ascii_words[:4])) or "custom-skill"

    desc = " ".join(cleaned.split())
    if len(desc) > MAX_DESCRIPTION:
        desc = desc[:MAX_DESCRIPTION].rstrip()

    parts = [p.strip() for p in re.split(r"(?:\s*,\s*then\s+|\s+then\s+|[,;\n\u3002\uff1b\uff0c]+)", cleaned, flags=re.I) if p.strip()]
    if not parts:
        parts = [cleaned]
    body = "\n".join(f"{i}. {p}" for i, p in enumerate(parts, start=1))
    if len(body) > MAX_BODY:
        raise SkillFormatError(f"Skill body must be between 1 and {MAX_BODY} characters.")
    return format_skill_md(name, desc, body)


def draft_skill_md(owner_message: str, llm: Any | None = None) -> tuple[str, bool]:
    """Draft a validated SKILL.md from `owner_message` only.

    Returns `(skill_md_text, used_model)`. Falls back to `fallback_draft` if the model is off,
    raises, or returns an invalid draft. Never passes any stored mail, page, file, or chat history.
    """
    msg = (owner_message or "").strip()
    if not msg:
        raise SkillFormatError("Skill request is empty.")
    offline = llm is None or (callable(getattr(llm, "offline", None)) and llm.offline())
    if not offline and hasattr(llm, "complete_json"):
        try:
            draft = llm.complete_json(
                system=DRAFT_SYSTEM,
                user=f"Student message:\n{msg}",
                schema=SkillDraft,
                step="skill_draft",
                private=True,
                max_tokens=1000,
            )
            parsed = draft if isinstance(draft, SkillDraft) else SkillDraft.model_validate(draft)
            name, desc, body = validate_parts(slugify_name(parsed.name) or parsed.name, parsed.description, parsed.body)
            return format_skill_md(name, desc, body), True
        except Exception:  # noqa: BLE001 - fall back to deterministic owner-sentence steps
            pass
    return fallback_draft(msg), False
