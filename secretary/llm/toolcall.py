"""Shared pieces for reading a small model's tool call: fenced JSON and the XML `<function=...>` form."""
from __future__ import annotations

import json
import re
from typing import Any

FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
TOOL_CALL_XML = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL | re.IGNORECASE)
XML_NAME = re.compile(r"<name>\s*(.*?)\s*</name>", re.DOTALL | re.IGNORECASE)
XML_ARGS = re.compile(r"<arguments>\s*(.*?)\s*</arguments>", re.DOTALL | re.IGNORECASE)
XML_FUNC = re.compile(r"<function\s*=\s*([^>\s]+)\s*>(.*?)</function>", re.DOTALL | re.IGNORECASE)
XML_PARAM = re.compile(r"<parameter\s*=\s*([^>\s]+)\s*>(.*?)</parameter>", re.DOTALL | re.IGNORECASE)


def coerce_param_val(val: str) -> Any:
    """Read one XML parameter. Lists, objects, quoted strings and null are JSON; everything else stays text.

    A bare number or true/false is left as text: the tool's Pydantic schema turns it into an int or bool where
    the field is one, and a text field (such as typing "12345" into a box) keeps the exact characters.
    """
    s = val.strip()
    if s == "null":
        return None
    if s and s[0] in "{[\"":
        try:
            return json.loads(s)
        except ValueError:
            pass
    return s


def parse_xml_func_call(text: str) -> dict[str, Any] | None:
    """`<function=name><parameter=key>value</parameter></function>` as a planner call dict, or None."""
    fm = XML_FUNC.search(text)
    if not fm:
        return None
    args = {
        pm.group(1).strip().strip("\"'"): coerce_param_val(pm.group(2))
        for pm in XML_PARAM.finditer(fm.group(2))
    }
    return {"tool": fm.group(1).strip().strip("\"'"), "args": args, "reason": ""}
