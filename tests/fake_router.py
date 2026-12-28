"""Shared fake-model helpers for offline tests after AI-first chat routing."""
from __future__ import annotations

import re
from typing import Any

from secretary.chat import ai_router
from secretary.chat.ai_router import ActionPick, GroupPick


class FakeRouterLLM:
    """Scripted fake LLM for offline tests; supports complete_json (ai_router) and complete_text."""

    def __init__(self, responses: list[Any] | None = None, *, text_reply: str = ""):
        self._responses = list(responses or [])
        self._text_reply = text_reply
        self.calls: list[dict[str, Any]] = []

    def offline(self) -> bool:
        return False

    def complete_json(self, *, system: str, user: str, schema: Any, step: str = "", **kwargs: Any) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema, "step": step})
        if not self._responses:
            if schema is GroupPick:
                return GroupPick(group_number=9)
            if schema is ActionPick:
                return ActionPick(action_number=1, words=[])
            raise AssertionError(f"Unexpected LLM call for step={step}: {user[:120]}")
        resp = self._responses.pop(0)
        if callable(resp):
            return resp(system, user, schema)
        return resp

    def complete_text(self, *, system: str, user: str, **kwargs: Any) -> str:
        self.calls.append({"system": system, "user": user, "step": kwargs.get("step", "text")})
        return self._text_reply


def route_with_fake(user_text: str, responses: list[Any], **kwargs: Any) -> Any:
    """Route `user_text` through `ai_router.route` using a scripted fake model and return `.parsed`."""
    return ai_router.route(FakeRouterLLM(responses), user_text, **kwargs).parsed


def _extract_owner_msg(user_prompt: str) -> str:
    m = re.search(r"Owner's current message:\s*(.*)\Z", user_prompt, re.S)
    return (m.group(1) if m else user_prompt).strip()


class SimRouterLLM:
    """Test-only simulated router LLM for offline integration tests that previously relied on
    deleted keyword detectors (llm=None) to reach downstream cards, undo, timeline, notes, etc.
    Returns GroupPick / ActionPick so the real ai_router + code verification + execution path runs."""

    def __init__(self, *, text_reply: str = "Okay.", extra_handler: Any = None):
        self._text_reply = text_reply
        self._extra_handler = extra_handler
        self._last_pick: tuple[int, int, list[str], str] = (9, 1, [], "")
        self.calls: list[dict[str, Any]] = []

    def offline(self) -> bool:
        return False

    def _classify(self, msg: str) -> tuple[int, int, list[str], str]:
        low = msg.lower().strip()
        # Group 5: correction_undo
        if re.search(r"\b(?:undo|revert)\b|還原|撤銷", low) and "what did i undo" not in low:
            return (5, 1, [], "")
        if re.search(r"should have kept|唔應該\s*skip|i need that one", low):
            words = re.findall(r"#\d+|[A-Z]{3,6}", msg)
            if not words:
                m = re.search(r"kept\s+(?:the\s+)?(.+?)(?:\s+mail|\s+email)?$", msg, re.I)
                if m and m.group(1).strip().lower() not in ("it", "that", "this"):
                    words = [m.group(1).strip()]
            return (5, 2, words, "wrong_skip")
        if re.search(r"right,\s*skip|啱[，,]\s*skip", low):
            return (5, 2, re.findall(r"#\d+", msg), "correct_skip")
        if re.search(r"\b(?:not phishing|not a scam)\b|唔係\s*phishing", low):
            return (5, 2, re.findall(r"#\d+", msg), "not_phishing")
        if re.search(r"\b(?:this is spam|mark.*spam|not relevant)\b|唔使理", low):
            return (5, 2, re.findall(r"#\d+", msg), "should_skip")
        if re.search(r"\b(?:it's optional|it's a real deadline|it's not a deadline)\b|佢係\s*optional", low):
            det = "retype:event" if "optional" in low else ("retype:deadline" if "real deadline" in low else "retype")
            return (5, 2, re.findall(r"#\d+", msg), det)
        if re.search(r"forget lesson\s*\d+|忘記.*規則", low):
            return (5, 5, re.findall(r"\d+", msg), "")
        if re.search(r"what have you learned|what do you remember about me|你學咗乜|你記得我乜|show.*lessons", low):
            detail = "about_me" if ("remember" in low or "記得" in low) else ""
            return (5, 4, [], detail)
        if re.search(r"\b(?:forget|delete|wipe|erase)\b|刪除|忘記", low):
            if re.search(r"\bnotes?\b", low):
                return (5, 6, ["notes"], "notes_index")
            if re.search(r"\bcontact\b", low):
                m = re.search(r"contact\s+(.+)$", msg, re.I)
                return (5, 6, ([m.group(1).strip()] if m else []), "contact")
            if re.search(r"\b(?:hkid|passport|phone|student_id|student id)\b", low):
                m = re.search(r"\b(hkid|passport|phone|student_id|student id)\b", msg, re.I)
                return (5, 6, ([m.group(1)] if m else []), "personal_detail")
            ids = re.findall(r"#\d+", msg)
            if ids:
                return (5, 6, ids, "item")
            m = re.search(r"from\s+(.+)$", msg, re.I)
            if m:
                return (5, 6, [m.group(1).strip()], "source")
            return (5, 6, [], "source")
        # Group 2 (provenance / audit before lab\d so "where did you find Lab 2 deadline" routes to audit)
        if re.search(r"\b(?:why is .+ due|where did you get|where did you find|source of|audit #)\b|邊度話|點解.*交|^why\??$", low):
            return (2, 8, re.findall(r"#\d+", msg), "")
        # Group 7: scam_check (check pasted email/message before teach/other keywords)
        if re.search(r"\b(?:scam|phishing|genuine|suspicious|check this email|check this message)\b|safe\?|詐騙|安唔安全|^from:.*subject:", low, re.S):
            return (7, 1, re.findall(r"#\d+", msg), "")
        # Group 6: notes_files
        if re.search(r"\b(?:notes?|筆記)\b", low) and not re.search(r"\b(?:slides?|lecture|transcript)\b", low):
            return (6, 1, [], "")
        if re.search(r"\b(?:slides?|tutorial|lab\s*\d|course file|handout)\b|講義|簡報", low) and not re.search(r"\b(?:transcript|recording)\b|逐字稿|錄音", low):
            kind = "slides" if "slide" in low or "簡報" in low else ("tutorial" if "tutorial" in low else ("lab" if "lab" in low else ""))
            return (6, 2, re.findall(r"\b[A-Z]{2,5}\s?\d{3,4}[A-Z]?\b", msg, re.I), kind)
        if re.search(r"\b(?:lectures?|recordings?|transcripts?|follow|unfollow)\b|錄音|逐字稿", low):
            courses = re.findall(r"\b[A-Z]{2,5}\s?\d{3,4}[A-Z]?\b", msg, re.I)
            if re.search(r"https?://", low):
                la = "request_link"
            elif re.search(r"\bunfollow\b|\bstop\s+getting\b|取消追蹤", low):
                la = "unfollow"
            elif re.search(r"\bwhich\s+lectures\b|\blist\s+lectures\b", low):
                la = "list"
            elif re.search(r"\bget\s+transcripts?\s+for\b|\bfollow\b", low):
                la = "follow"
            else:
                la = "get_transcript"
            return (6, 3, courses, la)
        # Group 3: websites
        if re.search(r"\b(?:teach|how to click|教你)\b", low):
            return (3, 11, [], "")
        if re.search(r"\b(?:recipe|saved steps|操作步驟)\b", low):
            m = re.search(r"(?:for|of)\s+([A-Za-z0-9._-]{2,40})", msg, re.I)
            return (3, 12, ([m.group(1)] if m else []), "")
        if re.search(r"\b(?:open|check|go to|visit|anything new on|does .+ say)\b", low) and re.search(r"https?://|blackboard|canvas|moodle|estudent|polyu", low):
            if re.search(r"\b(?:list|find|read|check|anything new|who marks|grades?|courses?|register)\b", low):
                return (3, 2, [], "")
            return (3, 1, [], "")
        if re.search(r"\b(?:grades?|marks?|scores?|gpa)\b|成績|分數", low) and "my gpa is" not in low:
            return (3, 3, re.findall(r"\b[A-Z]{2,5}\s?\d{3,4}[A-Z]?\b", msg, re.I), "")
        if re.search(r"\b(?:watch|monitor)\b|監察", low):
            if re.search(r"\b(?:list|show|stop)\b|停止", low):
                return (3, 5, re.findall(r"#\d+", msg), "")
            return (3, 4, [], "")
        if re.search(r"\b(?:show|list)\s+(?:my\s+)?sites?\b", low):
            return (3, 6, [], "")
        if re.search(r"\bturn\s+(on|off)\s+(canvas|blackboard|moodle|estudent)\b", low):
            m = re.search(r"\bturn\s+(on|off)\s+(canvas|blackboard|moodle|estudent)\b", msg, re.I)
            return (3, 9, [m.group(2)], m.group(1).lower())
        # Group 4: settings
        if re.search(r"\b(?:what did you do|timeline|activity log)\b|你今日做過", low):
            return (4, 8, [], "")
        if re.search(r"\b(?:show.*settings|what are my settings|what model|which model|my settings|discord token|app password|approval key|digest time|egress|alert window)\b|^settings$", low):
            return (4, 2, [], "")
        if re.search(r"\b(?:pause|resume)\b|暫停|恢復", low):
            return (4, 5, [], "resume" if ("resume" in low or "恢復" in low) else "pause")
        if re.search(r"\b(?:status)\b|狀態", low):
            return (4, 7, [], "")
        if re.search(r"\b(?:errors?|went wrong|audit log|privacy report|dead letters|request log|run work)\b", low):
            det = (
                "audit" if "audit" in low else
                "privacy" if "privacy" in low else
                "site_run" if "run work" in low else
                "dead_letters" if "dead letter" in low else
                "requests" if "request log" in low else "errors"
            )
            return (4, 6, [], det)
        if re.search(r"\b(?:compliance|pdpo|data-protection)\b", low):
            return (4, 12, [], "")
        if re.search(r"\b(?:profile|portfolio)\b", low):
            return (4, 11, [], "")
        # Group 2: mail
        if re.search(r"\b(?:digest|weekly review)\b|摘要", low):
            return (2, 1, [], "")
        if re.search(r"\b(?:skip|skipped)\b", low):
            return (2, 7, [], "")
        if re.search(r"\b(?:opportunity|opportunities|hackathons?|scholarships?)\b", low):
            return (2, 10, re.findall(r"#\d+", msg), "")
        # Group 1: calendar_tasks
        if re.search(r"\b(?:export|add\s+.+\s+to\s+(?:my\s+)?calendar)\b|\bics\b", low):
            det = "study_plan" if "plan" in low else ""
            words = re.findall(r"#\d+|\b[A-Z]{2,5}\s?\d{3,4}[A-Z]?\b|lab report", msg, re.I)
            return (1, 9, words, det)
        if re.search(r"\bplan\s+my\s+(?:study\s+)?week\b|\bstudy\s+plan\b", low):
            return (1, 4, [], "")
        if re.search(r"\b(?:due|deadlines?)\b|死線", low):
            det = "today" if re.search(r"\btoday\b|今日", low) else ""
            return (1, 2, [], det)
        # Group 9: small_talk
        return (9, 1, [], "")

    def complete_json(self, *, system: str, user: str, schema: Any, step: str = "", **kwargs: Any) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema, "step": step})
        if schema is GroupPick:
            msg = _extract_owner_msg(user)
            self._last_pick = self._classify(msg)
            return GroupPick(group_number=self._last_pick[0])
        if schema is ActionPick:
            _, act, words, detail = self._last_pick
            return ActionPick(action_number=act, words=words, detail=detail)
        if self._extra_handler is not None:
            return self._extra_handler(system=system, user=user, schema=schema, step=step, **kwargs)
        raise AssertionError(f"SimRouterLLM: unhandled schema {schema} for step={step}")

    def complete_text(self, *, system: str, user: str, **kwargs: Any) -> str:
        self.calls.append({"system": system, "user": user, "step": kwargs.get("step", "text")})
        return self._text_reply
