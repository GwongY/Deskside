"""Reusable owner-approved skills (SKILL.md).

A skill is advice, never permission: it cannot add tools, sites, or apps, change a tier,
approve a step, or count as the owner's own words.
"""
from secretary.skills.format import (
    MAX_BODY,
    MAX_DESCRIPTION,
    MAX_NAME,
    PROMPT_INTRO,
    ParsedSkill,
    SkillFormatError,
    format_skill_md,
    parse_skill_md,
    render_prompt_block,
    skill_sha256,
    slugify_name,
    validate_parts,
)

__all__ = [
    "MAX_BODY",
    "MAX_DESCRIPTION",
    "MAX_NAME",
    "PROMPT_INTRO",
    "ParsedSkill",
    "SkillFormatError",
    "format_skill_md",
    "parse_skill_md",
    "render_prompt_block",
    "skill_sha256",
    "slugify_name",
    "validate_parts",
]
