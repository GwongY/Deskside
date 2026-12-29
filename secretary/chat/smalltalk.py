"""Conversational replies for messages that are not a request (greetings, thanks, small talk).

The intent router decides WHAT the student asked for; it never writes free text. When it lands on
`general_help`, this module lets the local model answer like a chatbot, inside tight limits:

- The model sees the student's own message and, when present, the recent conversation (both
  wrapped as untrusted data), never mail, LMS items, finance rows or anything from SQLite, so it
  has no facts to leak or misquote.
- Its reply cannot trigger anything: it only becomes the text of the help card.
- The reply is rejected, and the fixed help text is shown instead, when it holds any digit (it
  has no data, so any date, time, amount or course code would be made up), a link, a mention, a
  code mark or delimiter, the per-call canary, a claim that an action was done, or is too long.
- With no model, or when the model fails, a fixed bilingual greeting answers plain greetings.
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from typing import Literal

from pydantic import BaseModel

from secretary.llm.client import JsonLLM
from secretary.safety.untrusted import UNTRUSTED_RULES, detect_canary_leak, inject_canary, wrap_untrusted

MAX_CHARS = 280  # GeneralHelpIntent.clarification_prompt max_length

_CJK = re.compile(r"[\u3400-\u9fff]")
_DIGIT = re.compile(r"\d|[〇一二三四五六七八九十百千萬万]+\s*(?:月|日|號|号|點|点|蚊|元)")
_FORBIDDEN = re.compile(r"https?://|www\.|@|`|<<<|>>>|‹‹‹|›››|\bUNTRUSTED\b", re.IGNORECASE)
# The model must not pretend it did something: no executor is reachable from this path.
_CLAIMED_ACTION = re.compile(
    r"\bI(?:'ve|\s+have|\s+just)?\s+(?:already\s+)?"
    r"(?:sent|submitted|paid|transferred|added|scheduled|booked|emailed|marked|snoozed|deleted|"
    r"exported|saved|updated|created|logged\s+in)\b"
    r"|已經?(?:幫你)?(?:寄|發送|发送|交|提交|付|過數|过数|轉賬|转账|加|刪|删|登入)",
    re.IGNORECASE,
)

_GREETING = re.compile(
    r"^\s*(?:(?:hi+|hey+|hello+|hiya|yo|howdy|hihi+|good\s+(?:morning|afternoon|evening)|morning|"
    r"thanks?|thank\s+you|thx|ty|你好|妳好|您好|哈囉|哈佬|早晨|早安|午安|晚安|多謝|多谢|唔該|唔该|謝謝|谢谢)"
    r"[\s,.!?~。！？，、]*)+$",
    re.IGNORECASE,
)

_EXAMPLES_EN = (
    'Try "What\'s due this week?", "Plan my study week", "Any hackathons coming up?" '
    'or "Draft a question to my lecturer about the lab report".'
)
_EXAMPLES_ZH = "可以問我：「今個禮拜有咩要交？」、「幫我排溫書時間表」、「有冇比賽或者實習？」或者「幫我擬封信問lecturer」。"

GREETING_EN = f"Hi! I'm your Campus Secretary. {_EXAMPLES_EN}"
GREETING_ZH = f"你好！我係你嘅校園秘書。{_EXAMPLES_ZH}"
THANKS_EN = "You're welcome! Ask me anything else about your deadlines, study plan, opportunities or finance vault."
THANKS_ZH = "唔使客氣！仲有咩關於死線、溫書、機會或者財務嘅嘢都可以問我。"

_THANKS = re.compile(r"thank|thx|\bty\b|多謝|多谢|唔該|唔该|謝謝|谢谢", re.IGNORECASE)

SYSTEM = (
    "You are Campus Secretary, a friendly study assistant for a Hong Kong university student, "
    "running privately on the student's own computer.\n"
    "The student's message did not ask for any of your tools. Reply to it conversationally in one "
    "to three short sentences, then, if it fits, suggest one thing you can help with: upcoming "
    "deadlines, a study plan, opportunities such as hackathons or scholarships, a draft question "
    "to a lecturer, or a read-only finance summary.\n"
    "If a recent conversation is included, use it to understand a short follow-up such as yes. "
    "Do not invent a grade, date or other fact from that conversation.\n"
    "If they are annoyed, tired or say the last answer was wrong: one short, plain apology or kind word, then ask for the one "
    "thing you need to put it right, naming what the last message was about if the conversation shows it. Never argue, "
    "never describe their feelings back to them, never list options.\n"
    "Rules:\n"
    "1. You can see none of the student's data. Never state or guess a date, time, number, amount, "
    "course code, deadline, grade or name of a task. Write no digits at all.\n"
    "2. Never say you have done, sent, added, paid, submitted or changed anything.\n"
    "3. No links, no markdown, no lists, no emoji.\n"
    "4. When reply_language is zh-HK, write the way people in Hong Kong talk: Cantonese in Traditional Chinese (我哋, 唔, 係, 嘅), "
    "never Mandarin or simplified characters. Otherwise English.\n"
) + UNTRUSTED_RULES
# the same limits for someone who is not a student (secretary/user_kind.py): no school words
PLAIN_SYSTEM = SYSTEM.replace(
    "a friendly study assistant for a Hong Kong university student, ", "a friendly personal secretary, "
).replace("The student's", "The user's").replace(
    "upcoming deadlines, a study plan, opportunities such as hackathons or scholarships, a draft question "
    "to a lecturer, or a read-only finance summary",
    "what is coming up, a reminder, a question about their email or websites, or a read-only finance summary",
).replace("the student's", "the user's")


# when the model's own words are refused: never the long help list
PLAIN_REPLY = {"en": "Okay. Tell me in a few words what you want, and I will do it.",
               "zh-HK": "收到。你簡單講一句想點，我幫你跟。"}
# characters used only in simplified Chinese; a reply holding one is not what a Hong Kong reader expects
_SIMPLIFIED = re.compile(r"[们这个说请问还为时间现来会对让给过没么吗]")


# Set per message by the chat service: the assistant's name, character and habits (secretary/about_ai.py), and what the owner
# told it about himself (memory_learn.for_chat). Empty: the plain prompt.
ABOUT: ContextVar[tuple[str, str]] = ContextVar("about_the_assistant", default=("", ""))


class ChatReply(BaseModel):
    reply: str


def greeting_reply(text: str, lang: Literal["en", "zh-HK"]) -> str | None:
    """Fixed reply for a message that is only a greeting or a thank-you, else None."""
    if not _GREETING.match(text or ""):
        return None
    if _THANKS.search(text):
        return THANKS_ZH if lang == "zh-HK" else THANKS_EN
    return GREETING_ZH if lang == "zh-HK" else GREETING_EN


def safe_reply(text: str, canary: str) -> bool:
    t = text.strip()
    return bool(
        t
        and len(t) <= MAX_CHARS
        and not _DIGIT.search(t)
        and not _FORBIDDEN.search(t)
        and not _CLAIMED_ACTION.search(t)
        and not detect_canary_leak(t, canary)
    )


# A message that asks for nothing. The model names the mood and code answers: the small model's own small talk was long,
# listed options and slipped into Mandarin.
_MOODS: dict[str, tuple[str, str]] = {
    "greeting": ("Hi! What can I do for you?", "你好呀！想我幫你做啲咩？"),
    "thanks": ("Anytime.", "唔使客氣。"),
    "wrong_answer": ("Sorry, I got that wrong. Tell me in a few words what you wanted, and I will do it again.",
                     "唔好意思，我搞錯咗。你簡單講一次想點，我即刻再做過。"),
    "angry_with_you": ("Sorry, that was not good enough. Tell me the one thing you need and I will do just that.",
                       "唔好意思，係我做得唔好。你話我知最想搞掂邊樣，我淨係做嗰樣。"),
    "tired_or_stressed": ("That sounds like a lot. Want me to show what is on this week, or move something?",
                          "辛苦晒你。要唔要我睇吓今個星期有咩可以搬開？"),
    "happy_or_laughing": ("Good to hear!", "哈哈，咁就好！"),
    "never_mind": ("No problem.", "冇問題。"),
    "unsure_what_they_want": ("Start small: ask me \"what's on tomorrow\", or tell me something to remind you about.",
                              "不如由簡單開始：問我「聽日有咩做」，或者話我知有咩要提你。"),
    "other": (PLAIN_REPLY["en"], PLAIN_REPLY["zh-HK"]),
}


class Mood(BaseModel):
    mood: Literal["greeting", "thanks", "wrong_answer", "angry_with_you", "tired_or_stressed", "happy_or_laughing", "never_mind",
                  "unsure_what_they_want", "other"]


class Wants(BaseModel):
    wants: Literal["app_help", "chatting", "task"]


def what_it_wants(llm: JsonLLM, user_text: str, recent_context: str = "") -> str:
    """Asked before a short unclear message starts a long search: is there anything to look for at all?"""
    system = (
        "Sort one message a person typed into their assistant app. JSON only.\n"
        "app_help = about the app itself: what it can do, how to use it, how to add or connect something in it, or where in the app "
        "their own things are. Examples: 'what are you for', 'how do I add a website', 'where are my bills', '點用你㗎', '點樣改個名', "
        "'我啲相喺邊'.\n"
        "chatting = only a feeling, thanks, ok, a joke, swearing, never mind or don't know. Nothing could be looked up or done. "
        "Examples: 'cheers', 'so bored', 'forget it', '好悶', '算啦', '是但'.\n"
        "task = everything else: look up, open, check, compare, explain or do something, or go on with the last answer. "
        "Examples: 'open my email', 'more', 'how come', 'are you sure', 'any news from the school', '幫我睇吓', '幾時截止'.\n"
    ) + UNTRUSTED_RULES
    user = wrap_untrusted(user_text[:300], "chat:owner")
    if recent_context:
        user = "Recent chat:\n" + wrap_untrusted(recent_context[-600:], "chat:history") + "\nThe message:\n" + user
    try:
        return llm.complete_json(system=system, user=user, schema=Wants, step="chat_wants", private=True, max_tokens=30).wants
    except Exception:  # noqa: BLE001 - unsure: carry on as before
        return "task"


def mood_reply(llm: JsonLLM, user_text: str, lang: Literal["en", "zh-HK"]) -> str:
    try:
        mood = llm.complete_json(system="Name the mood of one chat message to an assistant (English or Cantonese). JSON only.\n"
                                        "wrong_answer: they say the last answer was wrong or not understood. angry_with_you: insults to the "
                                        "assistant. tired_or_stressed: only when they say so about themselves. never_mind: 'whatever', "
                                        "'forget it'. happy_or_laughing: jokes, 'haha'. thanks: also 'ok' and 'got it'.",
                                 user=wrap_untrusted(user_text[:300], "chat:owner"), schema=Mood, step="chat_smalltalk",
                                 private=True, max_tokens=30).mood
    except Exception:  # noqa: BLE001 - the plain reply fits anything
        mood = "other"
    return _MOODS[mood][lang == "zh-HK"]


def chat_reply(llm: JsonLLM, user_text: str, lang: Literal["en", "zh-HK"],
               recent_context: str = "", student: bool = True) -> str | None:
    """A checked conversational reply from the local model, or None (error or failed check)."""
    me, told = ABOUT.get()
    system, canary = inject_canary((SYSTEM if student else PLAIN_SYSTEM) + (f"\n{me}\nThe rules above always win over this." if me else ""))
    user = f"reply_language: {lang}\n" + wrap_untrusted(user_text[:1000], "chat:student")
    if told:
        user += "\nWhat they told you about themselves before (use it only when it fits the message):\n" + wrap_untrusted(told, "memory:facts")
    hist = " ".join((recent_context or "").split())
    if hist:
        user += "\nRecent conversation:\n" + wrap_untrusted(hist[:1200], "chat:history")
    try:
        out = llm.complete_json(system=system, user=user, schema=ChatReply, step="chat_smalltalk",
                                private=True, max_tokens=200)
        text = " ".join(str(out.reply).split())
    except Exception:  # noqa: BLE001 - the fixed help text is shown instead
        return None
    if not safe_reply(text, canary):
        return None
    cjk = len(_CJK.findall(text))
    if (lang == "en" and cjk) or (lang == "zh-HK" and not cjk):
        return None  # the model answered in the other language: the fixed text in the owner's language instead
    if lang == "zh-HK" and _SIMPLIFIED.search(text):
        return None
    return text
