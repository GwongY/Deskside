"""A name used inside a function but never imported fails only when that line runs, sometimes behind an `except`. Found that way
on 29 Dec 2026: the card after typing on a website, and finding a moved text box again."""
from __future__ import annotations

import builtins
import dis
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _codes(code: types.CodeType):
    yield code
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            yield from _codes(c)


def missing_names(source: str, name: str) -> list[str]:
    top = compile(source, name, "exec", dont_inherit=True)
    ops = [(c, i) for c in _codes(top) for i in dis.get_instructions(c)]
    known = set(dir(builtins)) | {"__file__", "__path__", "__annotations__", "__class__"}
    known |= {i.argval for c, i in ops if i.opname == "STORE_GLOBAL" or c is top and i.opname == "STORE_NAME"}
    return sorted({f"{name}: {i.argval} in {c.co_name}" for c, i in ops if i.opname == "LOAD_GLOBAL" and i.argval not in known})


def test_every_name_used_in_the_app_exists():
    bad = [m for p in sorted((ROOT / "secretary").rglob("*.py")) if "import *" not in (s := p.read_text(encoding="utf-8"))
           for m in missing_names(s, p.relative_to(ROOT).as_posix())]
    assert bad == []


def test_the_check_itself_finds_one():
    assert missing_names("def f():\n    return nowhere\n", "x.py") == ["x.py: nowhere in f"]
