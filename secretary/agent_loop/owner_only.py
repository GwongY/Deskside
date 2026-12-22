"""Requests only the owner may carry out, recognised in the owner's own words before the planner runs.

"Type my password into Canvas" always gets the same clear answer (the step is yours, here is how) instead of
whatever the model happens to write. This is a help layer, not the safety boundary: the gate still blocks every
T3 step on its own, so a phrase missed here is still never carried out. It is therefore tuned against false
alarms: questions ("how do I reset my password?") and negations ("stop before Submit") never match.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class OwnerOnly:
    kind: str
    message: str


_CLAUSE = re.compile(r"[.!?;。！？；\n]+(?=\s|$)|[。！？；\n]+")
_QUESTION = re.compile(
    r"^\s*(?:how|what|when|where|why|which|who|did|do|does|is|are|was|were|should|has|have|can\s+i|could\s+i)\b"
    r"|點樣|点样|點解|点解|幾時|几时|邊度|边度|係咪|是否|有冇", re.I)
_NEGATION = re.compile(
    r"\b(?:don'?t|do\s+not|never|without|not|before|until|avoid|except|but|skip|instead\s+of|no\s+need)\b"
    r"|唔好|唔使|唔洗|不要|不用|之前|別|别", re.I)
# "please", "can you", "go to Canvas and", "then": a command may open the sentence or follow another command.
_START = r"(?:^|\band\b|\bthen\b|,|，|\bplease\b|\byou\b|\bto\b|\bgo\s+ahead\b)\s*(?:please\s+|just\s+|also\s+)*"
_NOT_A_BOX = r"(?!\s*(?:policy|rules?|reset|notice|guide|page|change|manager|email|mail|instructions?))"

_YOURS = "This step is yours: "
_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("password", re.compile(
        _START + r"(?:type|enter|put|fill|key|input|paste|write)\b.{0,40}?\b"
        r"(?:passwords?|passcode|pin(?:\s+(?:code|number))?|otp|cvv|one[- ]time\s+(?:code|password)"
        r"|(?:verification|security|login|2fa)\s+code)\b" + _NOT_A_BOX
        + r"|(?:輸入|输入|打|填|入).{0,8}(?:密碼|密码|驗證碼|验证码)", re.I),
     _YOURS + "I never type passwords or codes. Open the page, type it yourself, then tell me \"done\" and I will carry on."),
    ("sign_in", re.compile(
        _START + r"(?:log|sign)\s*(?:me\s+)?(?:in|into)\b|(?:幫|帮|替|同|代)我.{0,8}?(?:登入|登录|login|log\s*in)", re.I),
     _YOURS + "I never sign in for you. Sign in yourself in Agent Chrome, then tell me \"done\" and I will carry on."),
    ("payment", re.compile(
        _START + r"(?:pay(?!\s+attention)|(?:click|press|hit|tap|push|select)\b.{0,30}?\b(?:pay(?:\s+now)?|check\s*out|"
        r"place\s+(?:the\s+|my\s+)?order|confirm\s+(?:the\s+|my\s+)?(?:payment|order)))\b"
        r"|(?:幫|帮|替|同|代)我.{0,12}?(?:過數|过数|轉數快|转数快|轉賬|转账|交學費|交宿費|找數|付款|俾錢|畀錢)", re.I),
     _YOURS + "I never pay or move money. I can show you the amount and due date, or set a reminder."),
    ("submission", re.compile(
        _START + r"(?:(?:click|press|hit|tap|push|select)\b.{0,30}?\b)?(?:submit|hand\s+in|turn\s+in)\s+"
        r"(?:my\s+|the\s+|this\s+)?(?:\w+\s+){0,2}?(?:assignment|homework|coursework|essay|report|form|application)\b"
        r"|(?:幫|帮|替|同|代)我.{0,12}?(?:交|提交)(?:份)?(?:功課|功课|表格|申請|申请)", re.I),
     _YOURS + "the final submission. I can check the form or file with you first, then you press Submit yourself."),
    ("drop", re.compile(
        _START + r"(?:(?:click|press|hit|tap|push|select)\b.{0,30}?\b)?(?:drop(?![- ]?down)|withdraw(?:\s+from)?|unenrol+)\s+"
        r"(?:my\s+|the\s+|this\s+|from\s+)*(?:[a-z]{2,5}\s?\d{3,5}|(?:\w+\s+){0,2}?(?:course|class|subject|application))\b"
        r"|(?:幫|帮|替|同|代)我.{0,6}?(?:退選|退选|退修|drop)", re.I),
     _YOURS + "I never drop or withdraw anything for you. I can show you the rules and the deadline first."),
    ("delete", re.compile(
        _START + r"(?:(?:click|press|hit|tap|push|select)\b.{0,30}?\b)?(?:delete|erase|permanently\s+remove)\b"
        r"(?!.{0,30}\b(?:reminder|task|deadline|to-?do|block|lesson|recipe|profile|preference)s?\b)"
        r"|(?:幫|帮|替|同|代)我.{0,8}?(?:刪除|删除|刪咗|删咗|delete)", re.I),
     _YOURS + "I never delete files, mail or posts. I can show you where it is so you can delete it yourself."),
)


def owner_only_request(text: str) -> OwnerOnly | None:
    """The first owner-only command in the owner's message, or None."""
    for clause in _CLAUSE.split(text or ""):
        if not clause.strip() or _QUESTION.search(clause):
            continue
        for kind, pattern, message in _RULES:
            m = pattern.search(clause)
            if m is None:
                continue
            if _NEGATION.search(clause[:m.start()][-40:]) or _NEGATION.search(m.group(0)):
                continue
            return OwnerOnly(kind=kind, message=message)
    return None
