"""LLM triage: a short second opinion on mail the keyword rules kept, before full extraction.

On the first 30 real PolyU mails the built-in promo rules skipped none, because university
mass-mail uses words like "talk" and "competition" that rules cannot judge. The small local model
reads only the sender, subject and the first ~400 tokens and picks one of three buckets.

Safety:
- Only mail is triaged, never Canvas/Blackboard pages; mail naming a course code, matching a
  keep word or looking like an attack is never triaged (the caller checks).
- Only "promo_or_fyi" skips a mail, and only when the model also gives a short reason; any error
  keeps the mail (fail open). Skipped mail shows in /skipped and returns when the lists change.
- The mail text is wrapped as untrusted data; the reply is a strict schema.
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

from secretary import user_kind
from secretary.llm.client import JsonLLM
from secretary.pipeline import lesson_prompt
from secretary.prefs import Interests
from secretary.safety.untrusted import UNTRUSTED_RULES, wrap_untrusted
from secretary.textutil import longest_prefix_within

PREVIEW_TOKENS = 400
SKIP_BUCKET = "promo_or_fyi"
# e.g. COMP1001, ABCT2326, RS1012A: a course code means coursework, whatever the model thinks
COURSE_CODE = re.compile(r"\b[A-Z]{2,5}\s?\d{4}[A-Z]?\b")

Bucket = Literal["course_or_deadline", "opportunity", "promo_or_fyi"]


class TriageDecision(BaseModel):
    bucket: Bucket
    reason: str


SYSTEM = (
    "You sort one email for the owner into exactly one bucket.\n"
    "- course_or_deadline: something the owner must do, pay, renew, collect, attend or answer, "
    "at school, work or home — including coursework, assignments, quizzes, exams, labs, grades, "
    "timetable or room changes, electricity/water/gas/phone/card bills, insurance/licence/passport/"
    "subscription renewals, free trials about to charge, clinic or hospital appointments (including "
    "moved or cancelled ones), parcel pickups, school notices to a parent, direct requests from "
    "colleagues, staff or classmates, and mandatory notices.\n"
    "- opportunity: a competition, scholarship, internship, job, research post, exchange or optional "
    "event the owner could apply to or join.\n"
    "- promo_or_fyi: mass promotion, newsletter, EDM, club or shop advert, sales offer, receipt that "
    "needs no action, survey, sports or arts broadcast, optional seminar, talk, open day or "
    "promotional event, or general news with nothing the owner must do.\n"
    "Unpaid bills, renewals, free trials about to auto-charge unless cancelled, appointments, parcel pickups "
    "and direct requests are never promo_or_fyi. "
    "A sales offer or 'last chance' advert with a date is promo_or_fyi; a receipt or auto-pay confirmation "
    "for a bill already paid with no action needed is also promo_or_fyi.\n"
    "A date or time alone is NOT a reason to keep a mail. Optional EDMs, newsletters, seminars, "
    "talks and promotional events are promo_or_fyi unless the owner MUST act: submit something, "
    "register by a mandatory deadline, attend a compulsory session, pay, renew, cancel before auto-charge, "
    "collect, or reply. "
    "Wording like 'all are welcome', 'join us', 'you are invited' or 'RSVP if interested' means optional.\n"
    "Examples (synthetic):\n"
    "- 'Faculty Newsletter, December: upcoming talks on 12 Dec and 15 Dec, all welcome' -> promo_or_fyi, "
    "dated newsletter, nothing to do.\n"
    "- 'Flash sale ends 18 Dec — 30% off everything, last chance!' -> promo_or_fyi, "
    "dated sales offer.\n"
    "- 'Auto-pay confirmation: HK$500 electricity bill paid, no action needed' -> promo_or_fyi, "
    "already-paid receipt.\n"
    "- 'Your electricity bill is due on 20 Dec' -> course_or_deadline, "
    "bill to pay.\n"
    "- 'Your free trial ends 25 Dec and will charge HK$98 unless cancelled' -> course_or_deadline, "
    "free trial about to auto-charge.\n"
    "- 'Reminder: renew your policy by 20 Dec or cover ends' -> course_or_deadline, "
    "mandatory renewal.\n"
    "If unsure between course_or_deadline and anything else, choose course_or_deadline "
    "(but an optional dated event, paid receipt, or sales offer with no required action is not unsure: it is promo_or_fyi).\n"
    "reason: at most 12 words.\n"
    "{owner}"
) + UNTRUSTED_RULES


STUDENT_SYSTEM = (
    "You sort one email for a university student into exactly one bucket.\n"
    "- course_or_deadline: coursework, assignments, quizzes, exams, labs, grades, timetable or room "
    "changes, registration or fee deadlines, mandatory university notices, or a personal message "
    "from staff or classmates.\n"
    "- opportunity: a competition, scholarship, internship, job, research post, exchange or event "
    "the student could apply to or join.\n"
    "- promo_or_fyi: mass promotion, newsletter, EDM, club or shop advert, survey, sports or arts "
    "broadcast, optional seminar, talk, open day or promotional event, or general news with "
    "nothing the student must do.\n"
    "A date or time alone is NOT a reason to keep a mail. Optional EDMs, newsletters, seminars, "
    "talks and promotional events are promo_or_fyi unless the student MUST act: submit something, "
    "register by a mandatory deadline, attend a compulsory session, pay, or reply. "
    "Wording like 'all are welcome', 'join us', 'you are invited' or 'RSVP if interested' means optional.\n"
    "Still choose course_or_deadline for assignments, quizzes, exams, course admin, timetable, room "
    "or deadline changes, fees and registration deadlines, and personal messages from staff.\n"
    "Examples (synthetic):\n"
    "- 'Faculty Newsletter, December: upcoming talks on 12 Dec and 15 Dec, all welcome' -> promo_or_fyi, "
    "dated newsletter, nothing to do.\n"
    "- 'Guest seminar on AI in health, Friday 4pm, everyone welcome, no registration' -> promo_or_fyi, "
    "optional talk.\n"
    "- 'Reminder: submit your hostel renewal form by 20 Dec or lose your place' -> course_or_deadline, "
    "mandatory submission.\n"
    "If unsure between course_or_deadline and anything else, choose course_or_deadline "
    "(but an optional dated event with no required action is not unsure: it is promo_or_fyi).\n"
    "reason: at most 12 words.\n"
    "{owner}"
) + UNTRUSTED_RULES


def should_triage(title: str, body: str) -> bool:
    """False when the mail names a course code: such mail always goes to full extraction."""
    return not COURSE_CODE.search(title + "\n" + body)


def _owner_block(interests: Interests, profile: dict[str, str], owner_kind: str | None = "student") -> str:
    if (owner_kind or "student") == "student":
        lines = []
        if interests.keep:
            lines.append("The student wants mail about: " + ", ".join(interests.keep[:15])
                         + ". Never choose promo_or_fyi for mail mainly about these.")
        if interests.skip:
            lines.append("The student does not want mail about: " + ", ".join(interests.skip[:15])
                         + ". Choose promo_or_fyi for mail mainly about these, unless it is coursework "
                         "or a mandatory notice.")
        if major := profile.get("major") or profile.get("programme"):
            lines.append(f"The student studies {major[:60]}.")
        return ("\n".join(lines) + "\n") if lines else ""
    lines = [user_kind.prompt_line(owner_kind)]
    if interests.keep:
        lines.append("The owner wants mail about: " + ", ".join(interests.keep[:15])
                     + ". Never choose promo_or_fyi for mail mainly about these.")
    if interests.skip:
        lines.append("The owner does not want mail about: " + ", ".join(interests.skip[:15])
                     + ". Choose promo_or_fyi for mail mainly about these, unless it is coursework, "
                     "a bill, a renewal, an appointment, a pickup, or a mandatory notice.")
    if major := profile.get("major") or profile.get("programme"):
        lines.append(f"The owner studies {major[:60]}.")
    return "\n".join(lines) + "\n"


def build_triage_messages(*, sender: str, title: str, body: str, interests: Interests,
                          profile: dict[str, str] | None = None,
                          lessons: list[lesson_prompt.LessonExample] | None = None,
                          owner_kind: str | None = "student") -> list[tuple[str, str]]:
    """[(system, user)] sent to the model for one mail. Pure; `triage_mail` calls this same function.
    The random untrusted tag differs on every call. `lessons` (approved examples) go in the USER message as their
    own untrusted block, never in the system prompt."""
    body = body.strip()
    preview = body[:longest_prefix_within(body, PREVIEW_TOKENS)]
    user = wrap_untrusted(f"From: {sender}\nSubject: {title}\n\n{preview}", f"outlook:{sender}")
    if block := lesson_prompt.render_block(lessons, (lesson_prompt.TRIAGE_KIND,), sender):
        user = user + "\n\n" + block
    template = STUDENT_SYSTEM if (owner_kind or "student") == "student" else SYSTEM
    return [(template.format(owner=_owner_block(interests, profile or {}, owner_kind=owner_kind)), user)]


def triage_mail(llm: JsonLLM, *, sender: str, title: str, body: str, interests: Interests,
                profile: dict[str, str] | None = None,
                lessons: list[lesson_prompt.LessonExample] | None = None,
                owner_kind: str | None = "student") -> TriageDecision:
    ((system, user),) = build_triage_messages(sender=sender, title=title, body=body, interests=interests,
                                              profile=profile, lessons=lessons, owner_kind=owner_kind)
    decision = llm.complete_json(system=system, user=user, schema=TriageDecision, step="triage", max_tokens=200)
    return TriageDecision(bucket=decision.bucket, reason=decision.reason.strip()[:120])


def skip_reason(decision: TriageDecision) -> str | None:
    """The filtered_reason to store, or None to keep the mail."""
    if decision.bucket == SKIP_BUCKET and decision.reason:
        return "triage:promo"
    return None
