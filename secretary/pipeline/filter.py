"""Promo and noise classifier for campus mail and notices."""
from __future__ import annotations

import re

# Strong indicators of commercial promotional noise
PROMO_KEYWORDS = (
    "discount",
    "special offer",
    "exclusive offer",
    "limited offer",
    "coupon",
    "voucher",
    "promo code",
    "cashback",
    "credit card",
    "annual fee",
    "shopping festival",
    "flash sale",
    "clearance",
    "buy 1 get 1",
    "bogo",
    "dining privileges",
    "merchant offer",
    "sponsored by bank",
    "優惠",
    "折扣",
    "限時優惠",
    "迎新優惠",
    "現金券",
    "信用卡",
    "簽賬回贈",
    "著數",
    "特價",
    "減價",
    "狂賞",
    "購物節",
)

# Strong indicators of academic deadlines, events, and student opportunities
KEEP_KEYWORDS = (
    "assignment",
    "due date",
    "deadline",
    "submission",
    "quiz",
    "exam",
    "examination",
    "test",
    "midterm",
    "final project",
    "lab report",
    "presentation",
    "grade",
    "grades",
    "marks",
    "syllabus",
    "lecture",
    "tutorial",
    "workshop",
    "seminar",
    "competition",
    "contest",
    "hackathon",
    "challenge",
    "scholarship",
    "internship",
    "career talk",
    "recruitment",
    "job fair",
    "briefing session",
    "fellowship",
    "grant",
    "截止",
    "作業",
    "測驗",
    "考試",
    "遞交",
    "報告",
    "比賽",
    "競賽",
    "黑客松",
    "獎學金",
    "實習",
    "招聘",
    "講座",
    "研討會",
    "工作坊",
)

UNSUBSCRIBE_MARKERS = (
    "unsubscribe",
    "opt-out",
    "manage your subscription",
    "direct marketing message",
    "退訂",
    "取消訂閱",
)


def classify_promo_noise(title: str, text: str, sender: str = "") -> tuple[bool, str]:
    """Classify whether an email or notice is commercial promo/noise vs an academic/opportunity item.

    Returns:
        (is_promo, reason)
    """
    combined = f"{title}\n{text}\n{sender}".lower()
    title_lower = title.lower()

    # Rule 1: High priority keep - explicit academic deadlines or competitions
    has_keep_kw = any(kw in combined for kw in KEEP_KEYWORDS)
    has_promo_kw = any(kw in combined for kw in PROMO_KEYWORDS)

    # If title has clear academic or competition marker, keep it unless title itself is pure commercial ad
    title_has_academic = any(kw in title_lower for kw in KEEP_KEYWORDS)
    title_has_promo = any(kw in title_lower for kw in PROMO_KEYWORDS)

    if title_has_academic and not title_has_promo:
        return False, "academic_or_opportunity_in_title"

    # Rule 2: Commercial promotional keywords in title or multiple promo keywords
    if title_has_promo and not title_has_academic:
        return True, "promo_keyword_in_title"

    # Rule 3: Unsubscribe / marketing footer combined with promo signals
    has_unsub = any(u in combined for u in UNSUBSCRIBE_MARKERS)
    if has_unsub and has_promo_kw and not has_keep_kw:
        return True, "marketing_unsub_and_promo_keywords"

    # Rule 4: Senders dedicated to marketing or commercial promotions
    sender_lower = sender.lower()
    commercial_senders = ("bank", "hsbc", "citibank", "hang seng", "citi", "card", "rewards", "dining")
    if any(s in sender_lower for s in commercial_senders):
        return True, "commercial_sender"

    # Rule 5: Density of promo keywords vs keep keywords
    promo_count = sum(combined.count(kw) for kw in PROMO_KEYWORDS)
    keep_count = sum(combined.count(kw) for kw in KEEP_KEYWORDS)

    if promo_count > keep_count and promo_count >= 2:
        return True, "promo_density"

    if keep_count > 0:
        return False, "academic_keywords_present"

    # Default: if neither, keep it so we don't accidentally drop genuine announcements
    return False, "default_neutral"


def decide_mail(title: str, text: str, sender: str, interests) -> tuple[bool, str]:
    """(skip, reason) for one mail before it reaches the LLM.

    The owner's keep/skip lists win over the built-in promo rules; keep wins over skip.
    `interests` is a secretary.prefs.Interests.
    """
    from secretary.prefs import interest_verdict

    verdict = interest_verdict(f"{title}\n{text}\n{sender}", interests)
    if verdict:
        kind, term = verdict
        return kind == "skip", f"{kind}:{term}"
    return classify_promo_noise(title, text, sender)
