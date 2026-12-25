"""Fast, memory-only Gmail verification code watcher.

Public helpers:
- `hide_codes`: strip verification codes from mail text before storing in SQLite.
- `find_code`, `FoundCode`: pure deterministic code detector.
"""
from __future__ import annotations

from secretary.codes.detect import FoundCode, find_code, hide_codes

__all__ = ["FoundCode", "find_code", "hide_codes"]
