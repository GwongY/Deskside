"""Owner admin requests by chat: settings, logs, grades and sites, read from the owner's own words by code.

`detect_admin_request(text, site_names)` is the keyword path, used when the model is off and as the fallback.
While the model is running, `detect_admin_change` keeps only settings, site and recipe changes in code, so a
read such as grades goes to the model with the conversation. Every change still ends in a signed approval
card; turning a site on or off is the only change without one. The model never builds a change:
`chat/service.py` refuses a model-built one.

Only the owner's chat reaches this (dashboard origin guard; Discord owner check). Text from mail, pages or notes
is never routed as a request. A long or multi-line message (a pasted email) is not read as a command here.
"""
from __future__ import annotations

import re
from typing import Collection

from secretary import settings_edit
from secretary.chat.intents import (
    AddSiteIntent,
    AddTypedSiteIntent,
    ChangeSettingIntent,
    DeleteRecipeIntent,
    EditSiteIntent,
    GeneralHelpIntent,
    IntentUnion,
    ListSitesIntent,
    RemoveSiteIntent,
    ReplayRecipeIntent,
    SaveRecipeIntent,
    ShowGradesIntent,
    ShowLogsIntent,
    ShowRecipeIntent,
    ShowSettingsIntent,
    TeachSiteIntent,
    ToggleSiteIntent,
)

MAX_COMMAND_CHARS = 300
_ZH = re.compile(r"[一-鿿]")
_POLITE = r"^\s*(?:(?:please|pls|plz|ok(?:ay)?|hey|now|can\s+you|could\s+you)[,!\s]+)*"
_TAIL = r"\s*(?:please|pls|thanks|thank\s+you)?\s*[.!?。！？]*\s*$"
_URL = re.compile(r"(?:https?://)?[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+(?:/[^\s]*)?", re.I)
_HTTPS_URL = re.compile(r"\bhttps?://[^\s<>\"']+", re.I)

# ---- settings ---------------------------------------------------------------------------------------------

_SET_RE = re.compile(
    _POLITE + r"(?:set|change|switch|update|make|put)\s+(?P<name>[^\n]{1,70}?)\s+"
    r"(?:from\s+\S{1,40}\s+)?(?:to|=|into)\s+(?P<value>[^\n]{1,120}?)" + _TAIL, re.I)
_TURN_PRE = re.compile(_POLITE + r"(?:turn|switch|set)\s+(?P<v>on|off)\s+(?P<name>[^\n]{1,70}?)" + _TAIL, re.I)
_TURN_POST = re.compile(_POLITE + r"(?:turn|switch|set)\s+(?P<name>[^\n]{1,70}?)\s+(?P<v>on|off)" + _TAIL, re.I)
_ENABLE = re.compile(_POLITE + r"(?P<v>enable|disable)\s+(?P<name>[^\n]{1,70}?)" + _TAIL, re.I)

_SHOW_ALL = re.compile(
    _POLITE + r"(?:(?:show|list|see|view|display|check|what\s+are)\s+(?:me\s+)?(?:all\s+)?(?:my\s+|the\s+|your\s+)?"
    r"settings?|my\s+settings?|settings?|(?:what|which)\s+settings?\s+(?:do\s+i\s+have|can\s+(?:i|you)\s+change))"
    + _TAIL, re.I)
_SHOW_ALL_ZH = re.compile(r"^\s*(?:睇下|顯示|show)?\s*(?:我(?:嘅|的))?(?:設定|设定|設置|设置)\s*[?？。]?\s*$")
_WHAT_MODEL = re.compile(r"\b(?:what|which)\s+(?:llm|model|ai\s+model|language\s+model)\b|\bmodel\s+am\s+i\s+using\b"
                         r"|\bwhat(?:'s|\s+is)\s+(?:my\s+|the\s+)?(?:llm|model)\b", re.I)
_IS_ON = re.compile(_POLITE + r"is\s+(?:my\s+|the\s+)?(?P<name>[^\n]{1,60}?)\s+(?:on|off|enabled|disabled|turned\s+on)"
                    r"\s*[?.!]*\s*$", re.I)
_WHAT_IS = re.compile(_POLITE + r"(?:what(?:'s|\s+is)|show(?:\s+me)?|tell\s+me)\s+(?:my\s+|the\s+|your\s+)?"
                      r"(?P<name>[^\n]{1,60}?)\s*[?.!]*\s*$", re.I)

# ---- logs --------------------------------------------------------------------------------------------------

_LOG_ERRORS = re.compile(r"\b(?:(?:recent|latest|any|show(?:\s+me)?(?:\s+the)?(?:\s+recent)?)\s+errors?|errors?\s+log|"
                         r"what\s+went\s+wrong|did\s+anything\s+(?:go\s+wrong|fail)|any\s+problems)\b", re.I)
_LOG_AUDIT = re.compile(r"\b(?:audit\s+(?:log|trail)|show\s+(?:me\s+)?(?:the\s+)?logs?|activity\s+log)\b"
                        r"(?:\s+(?:for|of|on)\s+(?P<site>[^\n?.!]{1,40}))?", re.I)
_LOG_PRIVACY = re.compile(r"\bprivacy\s+(?:report|ledger)\b|\bnetwork\s+ledger\b|私隱報告", re.I)
_LOG_DEAD = re.compile(r"\bdead[\s-]?letters?\b|\bmessages?\s+(?:you\s+)?(?:gave\s+up|could(?:\s+not|n'?t)\s+read)\b", re.I)
_LOG_REQUESTS = re.compile(r"\b(?:request\s+log|my\s+(?:recent\s+)?requests|what\s+did\s+i\s+ask)\b", re.I)
_LOG_SITE_RUN = re.compile(
    r"\bwhy\s+(?:didn'?t|did\s+not|did|does|doesn'?t|is|isn'?t|won'?t)\s+(?:the\s+|my\s+)?(?P<site>[^\n?]{1,40}?)\s+"
    r"(?:run\s+|reader\s+|read\s+)?(?:work|fail|failed|working|run|read|stop|stopped|empty)\b"
    r"|\b(?:last|latest)\s+(?:run|read)\s+(?:of|for|on)\s+(?P<site2>[^\n?.!]{1,40})"
    r"|\b(?P<site3>[^\n?.!]{1,40}?)\s+run\s+(?:status|report|log)\b", re.I)

# ---- grades ------------------------------------------------------------------------------------------------

_GRADES = re.compile(r"\b(?:my\s+)?(?:grades?|marks|scores|results)\b", re.I)
_GRADES_ASK = re.compile(r"^\s*(?:(?:what|show|list|see|check|how)\b|(?:my\s+)?(?:grades?|marks|scores)\b)", re.I)
_GRADES_ZH = re.compile(r"成績|分數|分数")
_COURSE = re.compile(r"\b([A-Z]{2,5}\s?\d{3,4}[A-Z]?)\b", re.I)

# ---- sites -------------------------------------------------------------------------------------------------

_LIST_SITES = re.compile(_POLITE + r"(?:(?:show|list|see|view|what\s+are)\s+(?:me\s+)?(?:all\s+)?(?:my\s+|the\s+)?"
                         r"sites|my\s+sites|sites|which\s+sites(?:\s+do\s+you\s+read)?)" + _TAIL, re.I)
TAB_PRESET = "@agent-chrome-tab"  # not a real preset: the address of the page open in Agent Chrome
_ADD_TAB = re.compile(r"^(?:(?:this|the|open|current|my)\s+)*(?:agent\s+chrome\s+)?(?:tab|page)"
                      r"(?:\s+(?:in|from)\s+agent\s+chrome)?(?:\s+(?:as|called|named)\s+(?P<name>.{1,40}))?$", re.I)
_ADD_SITE = re.compile(_POLITE + r"add\s+(?:a\s+|my\s+|the\s+|new\s+)?(?:site\s+)?(?P<rest>[^\n]{1,400}?)" + _TAIL, re.I)
_PRESET_FOR = re.compile(r"^(?P<kind>canvas|moodle|blackboard)\s+(?:for|at|of|from)\s+(?P<uni>[a-z\-]{2,12})$", re.I)
_UNI_KIND = re.compile(r"^(?P<uni>[a-z\-]{2,12})\s+(?P<kind>canvas|moodle|blackboard)$", re.I)
_HOST_TO = re.compile(_POLITE + r"(?P<op>add|allow|remove|drop)\s+(?P<sign>sign[\s-]?in\s+)?host\s+(?P<host>\S{3,120})\s+"
                      r"(?:to|for|on|from)\s+(?:the\s+)?(?:site\s+)?(?P<site>[^\n]{1,40}?)" + _TAIL, re.I)
_SITE_FIELD = re.compile(
    r"^(?:(?:the\s+)?(?P<f1>page\s+(?:limit|budget)|request\s+limit|time\s+limit|start\s+(?:url|page|address)|"
    r"kind|name)\s+(?:for|of|on)\s+(?:the\s+)?(?:site\s+)?(?P<s1>.{1,40})|(?:the\s+)?(?:site\s+)?(?P<s2>.{1,40}?)(?:'s|s')\s+"
    r"(?P<f2>page\s+(?:limit|budget)|request\s+limit|time\s+limit|start\s+(?:url|page|address)|kind|name))$", re.I)
_RENAME = re.compile(_POLITE + r"rename\s+(?:the\s+)?(?:site\s+)?(?P<site>[^\n]{1,40}?)\s+(?:to|as)\s+(?P<new>[^\n]{1,40}?)"
                     + _TAIL, re.I)
_REMOVE = re.compile(_POLITE + r"(?:remove|delete|forget|drop)\s+(?:the\s+|my\s+)?(?:(?P<w1>site)\s+)?(?P<site>[^\n]{1,40}?)"
                     r"(?:\s+(?P<w2>site))?" + _TAIL, re.I)
_FIELD_KEY = {"page limit": "page_budget", "page budget": "page_budget", "request limit": "page_budget",
              "time limit": "time_limit_s", "start url": "start_url", "start page": "start_url",
              "start address": "start_url", "kind": "kind", "name": "name"}

# ---- teach mode (recipes) ----------------------------------------------------------------------------------

_SITE_ARG = r"(?:the\s+|my\s+)?(?:site\s+)?(?P<site>[^\n]{1,40}?)(?:\s+site)?"
_TEACH = re.compile(_POLITE + r"(?:start\s+)?teach(?:ing)?\s+(?:you\s+|me\s+)?" + _SITE_ARG + _TAIL, re.I)
_TEACH_CANCEL = re.compile(_POLITE + r"(?:cancel|stop|abort|quit)\s+teaching(?:\s+" + _SITE_ARG + r")?" + _TAIL, re.I)
_TEACH_DONE = re.compile(
    _POLITE + r"(?:i'?m\s+)?(?:done|finish(?:ed)?|save|stop\s+and\s+save)\s+teaching(?:\s+" + _SITE_ARG + r")?"
    r"(?:[,\s]+keep(?:ing)?\s+(?:only\s+)?(?:steps?\s+)?(?P<keep>\d{1,3}(?:\s*(?:,|and|&)?\s*\d{1,3}){0,19}))?"
    + _TAIL, re.I)
_RECIPE_SHOW = re.compile(_POLITE + r"(?:show|see|view|list|what(?:'s|\s+is|\s+are))\s+(?:me\s+)?(?:the\s+)?"
                          r"(?:recipe|taught\s+steps|steps)\s+(?:for|of|on)\s+" + _SITE_ARG + _TAIL
                          + r"|" + _POLITE + r"(?:show\s+(?:me\s+)?)?(?P<site2>[^\n]{1,40}?)(?:'s)?\s+recipe" + _TAIL, re.I)
_RECIPE_DELETE = re.compile(_POLITE + r"(?:delete|remove|forget|clear|drop)\s+(?:the\s+)?(?:recipe|taught\s+steps)\s+"
                            r"(?:for|of|on)\s+" + _SITE_ARG + _TAIL
                            + r"|" + _POLITE + r"(?:delete|remove|forget|clear|drop)\s+(?:the\s+)?(?P<site2>[^\n]{1,40}?)"
                            r"(?:'s)?\s+(?:recipe|taught\s+steps)" + _TAIL, re.I)
_RECIPE_REPLAY = re.compile(_POLITE + r"(?:replay|test|try|check|run)\s+(?:the\s+)?(?:recipe|taught\s+steps)\s+"
                            r"(?:for|of|on)\s+" + _SITE_ARG + _TAIL
                            + r"|" + _POLITE + r"(?:replay|test|try|check|run)\s+(?:the\s+)?(?P<site2>[^\n]{1,40}?)"
                            r"(?:'s)?\s+(?:recipe|taught\s+steps)" + _TAIL
                            + r"|" + _POLITE + r"replay\s+" + _SITE_ARG.replace("site>", "site3>") + _TAIL, re.I)


def _recipe(text: str, site_names: Collection[str]) -> IntentUnion | None:
    """Teach mode by chat. Only the owner's own short message; every save still ends in a card."""
    def site_of(m: re.Match, *groups: str) -> str:
        for g in groups:
            try:
                v = m.group(g)
            except IndexError:
                continue
            if v:
                return re.sub(r"\s+site$", "", _clean_name(v), flags=re.I)[:60]
        return ""

    if m := _TEACH_DONE.match(text):
        site = site_of(m, "site")
        if not site:
            return _help("Say which site, for example \"done teaching eStudent\".", bool(_ZH.search(text)))
        keep = [int(n) for n in re.findall(r"\d{1,3}", m.group("keep") or "")][:20]
        return SaveRecipeIntent(name=site, keep=keep)
    if m := _TEACH_CANCEL.match(text):
        site = site_of(m, "site")
        if not site and len(site_names) == 1:
            site = next(iter(site_names))
        if not site:
            return _help("Say which site, for example \"cancel teaching eStudent\".", bool(_ZH.search(text)))
        return TeachSiteIntent(name=site, action="cancel")
    for rx, cls in ((_RECIPE_DELETE, DeleteRecipeIntent), (_RECIPE_REPLAY, ReplayRecipeIntent),
                    (_RECIPE_SHOW, ShowRecipeIntent)):
        if m := rx.match(text):
            site = site_of(m, "site", "site2", "site3")
            # "recipe for X" names a site on purpose; "X recipe" or "replay X" only when X is one of the sites,
            # so "show me a pasta recipe" stays an ordinary question.
            loose = m.group("site") is None
            if site and (not loose or _is_site(site, site_names)):
                return cls(name=site)
    if m := _TEACH.match(text):
        site = site_of(m, "site")
        if site and (_is_site(site, site_names) or re.search(r"\bsite\b", text, re.I)):
            return TeachSiteIntent(name=site, action="start")
    return None


CAPABILITIES_EN = (
    "Here is what I can do by chat:\n"
    "- Deadlines and plans: \"what's due this week\", \"plan my week\", \"mark #12 done\", \"snooze #12\".\n"
    "- Mail: \"is email #12 safe?\", \"draft a question about #12\", \"email Dr Lee about #12: ...\" (you approve it).\n"
    "- Settings: \"show my settings\", \"what model am I using\", \"set digest time to 07:30\", "
    "\"turn on offline mode\" (everyday ones change at once and can be undone; safety and privacy ones show a card first).\n"
    "- Logs: \"show recent errors\", \"what did you do today\", \"show the audit log for canvas\", \"privacy report\", "
    "\"why didn't the Canvas run work\".\n"
    "- Sites: \"show my sites\", \"add my HKU Moodle\", \"add this tab as eStudent\", \"add Canvas for CityU\", "
    "\"add my eStudent https://...\", \"turn off Blackboard\", \"remove site eStudent\". A site whose https address "
    "you typed is added at once (\"undo that\" takes it off for 7 days); one I work out from a name or a tab, and "
    "any extra host, shows a card first.\n"
    "- Teach a portal: \"teach eStudent\", then click through in the agent Chrome and say \"done teaching eStudent\" "
    "(you approve the steps); \"show the recipe for eStudent\", \"replay the recipe for eStudent\", "
    "\"delete the recipe for eStudent\".\n"
    "- Grades: \"what are my grades\".\n"
    "- Browse a site: \"open https://... and show my timetable\" or \"open eStudent and ...\". I read pages, follow links and type in search "
    "boxes by myself; a step that changes the site (Submit, Register, Add, Save) waits for your approval card, and "
    "\"continue browser step\" shows it again.\n"
    "- Watch a site: \"watch eStudent for a seat in COMP1011 every 30 minutes\" (a card first; I only read and "
    "message you when the answer changes); \"what are you watching\", \"stop watching #1\".\n"
    "- Your own reminders: \"remind me to renew my passport on 1 March 2027\", \"my rent is due on 5 Jan\".\n"
    "- Mail sorting on your real mail: \"how accurate is mail sorting on my real mail?\".\n"
    "- Undo: \"undo that\" within 10 minutes, or What I did in the dashboard for 7 days.\n"
    "- How do I...: \"how do I turn on email sending?\" opens the right Settings section.\n"
    "I never pay, sign in, type passwords, drop a course or confirm a registration for you."
)
CAPABILITIES_ZH = (
    "我可以喺對話入面幫你：\n"
    "- 死線同計劃：「今個星期要交咩」、「plan my week」、「mark #12 done」。\n"
    "- 設定：「show my settings」、「set digest time to 07:30」（普通設定即刻改，可以改返；同安全或者私隱有關嘅先出卡俾你批准）。\n"
    "- 紀錄：「show recent errors」、「你今日做咗咩」、「privacy report」。\n"
    "- 網站：「show my sites」、「add my HKU Moodle」、「add this tab as eStudent」、「add my eStudent https://...」。"
    "你自己打嘅 https 網址即刻加（7 日內講「undo that」可以取消）；我由名或者分頁搵到嘅網址，同埋額外網域，會先出卡俾你批准。\n"
    "- 成績：「我啲成績」。\n"
    "- 睇住網站：「watch eStudent for a seat in COMP1011 every 30 minutes」（先出卡；我只係睇，有變先通知你）。\n"
    "- 自己嘅提醒：「提醒我下星期五交租」、「remind me to renew my passport on 1 March 2027」。\n"
    "- 瀏覽網站：「幫我開 https://... 睇我個時間表」或者「open eStudent and ...」。我會自己睇網頁、撳連結同喺搜尋格打字；"
    "會改到網站嘅一步（提交、登記、加入、儲存）要你喺批准卡撳批准，講「繼續瀏覽器步驟」可以再睇張卡。\n"
    "我唔會幫你付款、登入、打密碼、退選或者確認登記。"
)
# For someone who is not a student (secretary/user_kind.py): everyday things first, no school features.
PLAIN_CAPABILITIES_EN = (
    "Here is what I can do by chat:\n"
    "- What's coming up: \"what's on this week\", \"mark #12 done\", \"snooze #12\".\n"
    "- Reminders: \"remind me to renew my passport on 1 March 2027\", \"my rent is due on 5 Jan\".\n"
    "- Email: \"is email #12 safe?\", \"email Ms Lee about #12: ...\" (you approve it).\n"
    "- Websites: \"show my sites\", \"add this tab as Council\", \"open https://... and ...\". I read pages and follow "
    "links; a step that changes the site (Submit, Register, Add, Save) waits for your OK.\n"
    "- Watch a website: \"watch Council for a new date every 30 minutes\"; I only read, and tell you when it changes.\n"
    "- Plan my time: \"plan my week\".\n"
    "- Settings: \"show my settings\", \"set digest time to 07:30\".\n"
    "- What I did: \"what did you do today\", and \"undo that\" within 10 minutes.\n"
    "I never pay, sign in, type passwords or confirm a booking for you."
)
PLAIN_CAPABILITIES_ZH = (
    "我可以喺對話入面幫你：\n"
    "- 睇下有咩事：「今個星期有咩事」、「mark #12 done」。\n"
    "- 提醒：「提醒我下星期五交租」、「remind me to renew my passport on 1 March 2027」。\n"
    "- 網站：「show my sites」、「add this tab as Council」、「幫我開 https://... 睇下」。我會自己睇網頁同撳連結；"
    "會改到網站嘅一步要你批准。\n"
    "- 睇住網站：「watch Council for a new date every 30 minutes」（我只係睇，有變先通知你）。\n"
    "- 計劃時間：「plan my week」。\n"
    "- 設定：「show my settings」、「set digest time to 07:30」。\n"
    "我唔會幫你付款、登入、打密碼或者確認預訂。"
)
CAPABILITIES_RE = re.compile(_POLITE + r"(?:what\s+can\s+you\s+do|what\s+do\s+you\s+do|help|what\s+are\s+your\s+"
                           r"(?:abilities|features|commands)|list\s+(?:your\s+)?commands|commands)" + _TAIL
                           + r"|^\s*(?:你可以做(?:啲)?(?:咩|乜嘢|什麼)|你識做(?:啲)?咩)\s*[?？]?\s*$", re.I)


def capabilities_text(lang: str, *, student: bool = True) -> str:
    if student:
        return CAPABILITIES_ZH if lang == "zh-HK" else CAPABILITIES_EN
    return PLAIN_CAPABILITIES_ZH if lang == "zh-HK" else PLAIN_CAPABILITIES_EN


def _help(text: str, zh: bool) -> GeneralHelpIntent:
    return GeneralHelpIntent(reply_language="zh-HK" if zh else "en", clarification_prompt=text[:280])


def _clean_name(raw: str) -> str:
    t = re.sub(r"^(?:my|the|your)\s+", "", raw.strip(), flags=re.I)
    return t.strip(" \"'`")


def _is_site(name: str, site_names: Collection[str]) -> bool:
    low = _clean_name(name).casefold()
    low = re.sub(r"\s+site$", "", low)
    return bool(low) and any(low == s.casefold() for s in site_names)


def _setting_change(text: str, site_names: Collection[str]) -> IntentUnion | None:
    zh = bool(_ZH.search(text))
    m = _SET_RE.match(text)
    name = value = None
    if m:
        name, value = m.group("name"), m.group("value")
    else:
        for rx in (_TURN_PRE, _TURN_POST, _ENABLE):
            if m2 := rx.match(text):
                name = m2.group("name")
                v = m2.group("v").lower()
                value = "on" if v in ("on", "enable") else "off"
                break
    if name is None or value is None:
        return None
    if _is_site(name, site_names) or re.search(r"\bsite\b", name, re.I):
        return None  # "turn off Blackboard", "set site X ...": a site, below
    what, spec = settings_edit.classify_name(_clean_name(name))
    if what == "spec":
        return ChangeSettingIntent(name=spec.key, value=value.strip()[:200])
    if what == "secret":
        return _help(settings_edit.SECRET_REPLY, zh)
    if what == "built_in":
        return _help(settings_edit.BUILT_IN_REPLY, zh)
    if what == "site_hosts":
        return _help(settings_edit.SITE_HOSTS_REPLY, zh)
    if what == "env_only":
        return _help("That one is set in .env only. Edit .env on this PC, then restart the app.", zh)
    if re.search(r"\bsetting\b", name, re.I):
        return _help("I don't know a setting by that name. Say \"show my settings\" to see the ones I can change.", zh)
    return None


def _setting_read(text: str) -> IntentUnion | None:
    if _SHOW_ALL.match(text) or _SHOW_ALL_ZH.match(text):
        return ShowSettingsIntent()
    if _WHAT_MODEL.search(text):
        return ShowSettingsIntent(name="llm_model")
    for rx in (_IS_ON, _WHAT_IS):
        if m := rx.match(text):
            what, spec = settings_edit.classify_name(_clean_name(m.group("name")))
            if what == "spec":
                return ShowSettingsIntent(name=spec.key)
            if what == "secret":
                return ShowSettingsIntent(name=_clean_name(m.group("name"))[:60])
    return None


def _logs(text: str) -> ShowLogsIntent | None:
    if _LOG_PRIVACY.search(text):
        return ShowLogsIntent(scope="privacy")
    if _LOG_DEAD.search(text):
        return ShowLogsIntent(scope="dead_letters")
    if _LOG_REQUESTS.search(text):
        return ShowLogsIntent(scope="requests")
    if m := _LOG_AUDIT.search(text):
        site = (m.group("site") or "").strip()
        site = re.sub(r"^(?:the|my)\s+", "", site, flags=re.I).strip() or None
        return ShowLogsIntent(scope="audit", site=site[:60] if site else None)
    if m := _LOG_SITE_RUN.search(text):
        site = (m.group("site") or m.group("site2") or m.group("site3") or "").strip()
        site = re.sub(r"^(?:the|my)\s+", "", site, flags=re.I).strip()
        if site and len(site.split()) <= 4 and not re.search(r"\b(?:you|it|this|that|digest|email|mail)\b", site, re.I):
            return ShowLogsIntent(scope="site_run", site=site[:60])
    if _LOG_ERRORS.search(text):
        return ShowLogsIntent(scope="errors")
    return None


def _grades(text: str) -> ShowGradesIntent | None:
    zh = _GRADES_ZH.search(text)
    if not zh and not (_GRADES.search(text) and _GRADES_ASK.match(text)):
        return None
    if re.search(r"\b(?:opportunit|scholarship|search|exam\s+results?\s+(?:day|date))", text, re.I):
        return None
    m = _COURSE.search(text)
    return ShowGradesIntent(course=re.sub(r"\s+", "", m.group(1)).upper() if m else None)


def _add_site(text: str) -> IntentUnion | None:
    zh = bool(_ZH.search(text))
    if m := _HOST_TO.match(text):
        op = m.group("op").lower()
        add = op in ("add", "allow")
        field = ("add_signin_host" if add else "remove_signin_host") if m.group("sign") else (
            "add_host" if add else "remove_host")
        return EditSiteIntent(name=_clean_name(m.group("site"))[:60] or "?", field=field,
                              value=m.group("host").strip(" ,.")[:500])
    m = _ADD_SITE.match(text)
    if not m:
        return None
    rest = m.group("rest").strip()
    urls = _HTTPS_URL.findall(rest)
    if m2 := (_PRESET_FOR.match(rest) or _UNI_KIND.match(rest)):
        from secretary.collectors import sites as site_profiles

        kind, uni = m2.group("kind").lower(), m2.group("uni")
        code = next((p["code"] for p in site_profiles.presets()
                     if p["kind"] == kind and (p["code"].casefold() == uni.casefold()
                                               or p["code"].casefold() == f"{uni}-{kind}".casefold())), None)
        if code is None:
            return _help(f"I have no {kind.capitalize()} preset for {uni}. Give the site's https address instead, "
                         f"for example \"add my {uni} {kind} https://...\".", zh)
        return AddSiteIntent(preset=code)
    if not urls:
        from secretary.collectors import sites as site_profiles

        if m3 := _ADD_TAB.match(rest):  # "add this tab as eStudent": the page the owner opened in Agent Chrome
            return AddSiteIntent(name=_clean_name(m3.group("name") or "")[:60] or None, preset=TAB_PRESET)
        portal, options = site_profiles.find_portal(rest)
        if portal is not None:  # "add my HKU Moodle": a built-in address, shown on a card before it is added
            return AddSiteIntent(preset=portal["code"])
        if options:  # several schools run it and none was named: never guess the student's school
            schools = ", ".join(sorted({p["school"] for p in options}))
            label = options[0]["label"]
            return _help(f"Which school's {label}? Say \"add my <school> {label}\" ({schools}), or give its https "
                         "address.", zh)
        if re.search(r"\bsite\b", text, re.I) or re.search(
                r"\b(?:canvas|moodle|blackboard|brightspace|portal|estudent|lms)\b", rest, re.I):
            return _help(f"I don't know where \"{rest[:30]}\" is, and I don't search the web for it. Open it in "
                         "Agent Chrome and say \"add this tab as <name>\", or give its https address. I know each "
                         "Hong Kong university's learning site by name, for example \"add my HKU Moodle\".", zh)
        return None
    if len(urls) > 1:
        return _help("Give one start address per site.", zh)
    url = urls[0].rstrip(".,;)")
    name = rest.replace(urls[0], " ")
    name = re.sub(r"\b(?:called|named|at|with\s+url|url|on|site|as)\b", " ", name, flags=re.I)
    name = " ".join(name.split()).strip(" ,:-\"'")
    return AddSiteIntent(name=name[:60] or None, url=url[:500])


def _site_edit(text: str, site_names: Collection[str]) -> IntentUnion | None:
    if m := _RENAME.match(text):
        site = _clean_name(m.group("site"))
        if _is_site(site, site_names) or re.search(r"\bsite\b", text, re.I):
            return EditSiteIntent(name=re.sub(r"\s+site$", "", site, flags=re.I)[:60], field="name",
                                  value=m.group("new").strip(" \"'")[:500])
    m = _SET_RE.match(text)
    if not m:
        return None
    f = _SITE_FIELD.match(m.group("name").strip())
    if not f:
        return None
    field_words = " ".join((f.group("f1") or f.group("f2")).lower().split())
    site = _clean_name(f.group("s1") or f.group("s2") or "")
    if not site:
        return None
    return EditSiteIntent(name=site[:60], field=_FIELD_KEY[field_words],  # type: ignore[arg-type]
                          value=m.group("value").strip(" \"'")[:500])


def _site_toggle(text: str, site_names: Collection[str]) -> ToggleSiteIntent | None:
    for rx in (_TURN_PRE, _TURN_POST, _ENABLE):
        if m := rx.match(text):
            name = _clean_name(m.group("name"))
            explicit = re.search(r"\bsite\b", name, re.I)
            name = re.sub(r"^site\s+|\s+site$", "", name, flags=re.I).strip()
            if name and (explicit or _is_site(name, site_names)):
                v = m.group("v").lower()
                return ToggleSiteIntent(name=name[:60], enabled=v in ("on", "enable"))
    return None


def _site_remove(text: str, site_names: Collection[str]) -> RemoveSiteIntent | None:
    m = _REMOVE.match(text)
    if not m:
        return None
    name = _clean_name(m.group("site"))
    if m.group("w1") or m.group("w2") or _is_site(name, site_names):
        if name and not re.search(r"#\d|@|\b(?:everything|all|data|item|sender|contact|notes?)\b", name, re.I):
            return RemoveSiteIntent(name=name[:60])
    return None


# ---- proactive messages (natural English & Cantonese -> settings_edit ChangeSettingIntent) --------------

_ZH_NUM_MAP = {"零": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
               "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}

_PROACTIVE_KIND_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    # time to start
    ("proactive_start", "off", re.compile(
        _POLITE + r"(?:stop|don'?t|do\s+not|no\s+more)\s+(?:telling|reminding|alerting|notifying)\s+me\s+"
        r"(?:when\s+to\s+start|to\s+start\s+early)" + _TAIL
        + r"|(?:唔好|唔使|唔想|停止|停|唔准)(?:再)?(?:提|提醒|通知)我(?:幾時|几时|何時)(?:開始|开始)"
        + r"|(?:唔好|停止)(?:再)?發(?:幾時開始|開始溫書)(?:嘅)?(?:提醒|訊息)", re.I)),
    ("proactive_start", "on", re.compile(
        _POLITE + r"(?:start|resume|keep)\s+(?:telling|reminding|alerting|notifying)\s+me\s+when\s+to\s+start" + _TAIL
        + r"|(?:繼續|重新|恢復|開返)(?:提|提醒)我(?:幾時|何時)開始", re.I)),
    # free gaps
    ("proactive_gap", "off", re.compile(
        _POLITE + r"(?:stop|don'?t|do\s+not|no\s+more)\s+(?:telling|reminding|alerting|notifying)\s+me\s+"
        r"(?:about\s+)?(?:free\s+)?gaps?(?:\s+today)?" + _TAIL
        + r"|(?:唔好|唔使|唔想|停止)(?:再)?(?:提|提醒|通知)我(?:有)?(?:空堂|空檔|空隙)", re.I)),
    # missed blocks
    ("proactive_missed", "off", re.compile(
        _POLITE + r"(?:stop|don'?t|do\s+not|no\s+more)\s+(?:telling|reminding|alerting|notifying)\s+me\s+"
        r"(?:about\s+)?missed\s+(?:study\s+)?blocks?" + _TAIL
        + r"|(?:唔好|唔使|唔想|停止)(?:再)?(?:提|提醒|通知)我(?:漏咗|漏了|錯過|錯過咗)(?:溫書|温书|學習)?", re.I)),
    # calendar clashes
    ("proactive_clash", "off", re.compile(
        _POLITE + r"(?:stop|don'?t|do\s+not|no\s+more)\s+(?:telling|reminding|alerting|notifying)\s+me\s+"
        r"about\s+(?:calendar\s+)?(?:clashes|overlaps)" + _TAIL
        + r"|(?:唔好|唔使|唔想|停止)(?:再)?(?:提|提醒|通知)我撞期", re.I)),
    # new grades or documents
    ("proactive_updates", "off", re.compile(
        _POLITE + r"(?:stop|don'?t|do\s+not|no\s+more)\s+(?:telling|reminding|alerting|notifying)\s+me\s+"
        r"(?:about\s+)?new\s+(?:grades?|documents?|docs?)(?:\s+(?:or|and)\s+(?:grades?|documents?|docs?))?" + _TAIL
        + r"|(?:唔好|唔使|唔想|停止)(?:再)?(?:提|提醒|通知)我新(?:成績|分數|文件|資料)", re.I)),
    # all proactive messages
    ("proactive_enabled", "off", re.compile(
        _POLITE + r"(?:stop|no\s+more|disable|turn\s+off|don'?t\s+send)\s+proactive\s+(?:messages?|alerts?|reminders?)" + _TAIL
        + r"|(?:唔好|唔使|停止)(?:再)?主動(?:發|傳|send|提)(?:訊息|提醒|我)?", re.I)),
)

_QUIET_EN = re.compile(
    _POLITE + r"(?:no|stop|don'?t\s+send)\s+(?:proactive\s+)?(?:messages?|alerts?|notifications?|dms?)\s+"
    r"(?P<dir>after|before)\s+(?P<t>\d{1,2}(?::\d{2})?\s*(?:am|pm)?)" + _TAIL, re.I)

_QUIET_ZH = re.compile(
    r"(?:(?P<period>朝早|早上|上午|中午|下晝|下午|晏晝|夜晚|晚上|晚|半夜)\s*)?"
    r"(?P<h>\d{1,2}|十二|十一|十|九|八|七|六|五|四|三|兩|二|一)"
    r"(?:(?::|點|点)(?P<m>\d{2}|半)?)?\s*(?P<ampm>am|pm)?\s*"
    r"(?:點|点)?\s*(?P<dir>之後|後|后|之前|前)\s*"
    r"(?:唔好|不要|別|别|唔准|停止|停)\s*(?:再)?\s*(?:發|傳|send|俾|畀|提|提醒|通知)"
    r"(?:.*?(?:訊息|消息|通知|提醒|我))?", re.I)

_LIMIT_EN = re.compile(
    _POLITE + r"(?:at\s+most|max(?:imum)?|up\s+to|limit\s+proactive\s+(?:messages?|alerts?)\s+to)\s+"
    r"(?P<n>\d+)\s*(?:proactive\s+)?(?:messages?|alerts?)?(?:\s+(?:a|per)\s+day)?" + _TAIL, re.I)

_LIMIT_ZH = re.compile(
    r"(?:每日|一日|每天)\s*(?:最多|至多|上限)\s*(?P<n>\d+|五|四|三|兩|二|一|零)\s*(?:條|則|個|封)?\s*"
    r"(?:主動)?(?:訊息|提醒|通知)", re.I)


def _normalize_quiet_clock(raw: str, *, after: bool) -> str | None:
    t = raw.strip().casefold().replace(" ", "")
    if m := re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)?", t):
        h, mi, ampm = int(m.group(1)), int(m.group(2) or 0), m.group(3)
        if ampm:
            if not 1 <= h <= 12:
                return None
            h = h % 12 + (12 if ampm == "pm" else 0)
        elif after and 5 <= h <= 11:
            h += 12  # "after 9" in quiet-hours context means 21:00
        if h > 23 or mi > 59:
            return None
        return f"{h:02d}:{mi:02d}"
    return None


def _proactive_change(text: str) -> IntentUnion | None:
    for key, val, rx in _PROACTIVE_KIND_PATTERNS:
        if rx.search(text):
            return ChangeSettingIntent(name=key, value=val)
    if m := _QUIET_EN.match(text):
        after = m.group("dir").lower() == "after"
        clk = _normalize_quiet_clock(m.group("t"), after=after)
        if clk is not None:
            return ChangeSettingIntent(name="proactive_quiet_start" if after else "proactive_quiet_end", value=clk)
    if m := _QUIET_ZH.search(text):
        raw_h = m.group("h")
        h = int(raw_h) if raw_h.isdigit() else _ZH_NUM_MAP.get(raw_h, -1)
        if h < 0 or h > 23:
            return None
        raw_m = m.group("m") or ""
        mi = 30 if raw_m == "半" else (int(raw_m) if raw_m.isdigit() else 0)
        period = m.group("period") or ""
        ampm = (m.group("ampm") or "").lower()
        after = m.group("dir") in ("之後", "後", "后")
        if ampm == "pm" or period in ("下晝", "下午", "晏晝", "夜晚", "晚上", "晚"):
            if 1 <= h <= 11:
                h += 12
        elif ampm == "am" or period in ("朝早", "早上", "上午", "半夜"):
            if h == 12:
                h = 0
        elif after and 5 <= h <= 11:
            h += 12  # "9點後唔好發訊息" -> 21:00
        if 0 <= h <= 23 and 0 <= mi <= 59:
            clk = f"{h:02d}:{mi:02d}"
            return ChangeSettingIntent(name="proactive_quiet_start" if after else "proactive_quiet_end", value=clk)
    if m := _LIMIT_EN.match(text):
        if "proactive" in text.casefold():
            return ChangeSettingIntent(name="proactive_daily_limit", value=m.group("n"))
    if m := _LIMIT_ZH.search(text):
        raw_n = m.group("n")
        n = int(raw_n) if raw_n.isdigit() else _ZH_NUM_MAP.get(raw_n)
        if n is not None:
            return ChangeSettingIntent(name="proactive_daily_limit", value=str(n))
    return None


def detect_admin_request(text: str, site_names: Collection[str] = ()) -> IntentUnion | None:
    """One settings / logs / grades / sites request in the owner's own short message, or None."""
    t = (text or "").strip()
    if not t or len(t) > MAX_COMMAND_CHARS or "\n" in t:
        return None  # a pasted email or page is never read as a command
    zh = bool(_ZH.search(t))
    if CAPABILITIES_RE.match(t):
        return GeneralHelpIntent(reply_language="zh-HK" if zh else "en", topic="capabilities",
                                 clarification_prompt="Here is what I can do by chat.")
    for fn in (lambda: _recipe(t, site_names), lambda: _add_site(t), lambda: _site_edit(t, site_names),
               lambda: _site_remove(t, site_names), lambda: _site_toggle(t, site_names),
               lambda: _proactive_change(t), lambda: _setting_change(t, site_names)):
        hit = fn()
        if hit is not None:
            return hit
    if _LIST_SITES.match(t):
        return ListSitesIntent()
    for fn2 in (_logs, _grades, _setting_read):
        hit2 = fn2(t)
        if hit2 is not None:
            return hit2
    return None


_ADMIN_READS = (ShowSettingsIntent, ShowLogsIntent, ShowGradesIntent, ListSitesIntent, ShowRecipeIntent)


def detect_admin_change(text: str, site_names: Collection[str] = ()) -> IntentUnion | None:
    """A settings, site or recipe change in the owner's own words. Reads are left for the model."""
    hit = detect_admin_request(text, site_names)
    if hit is None or isinstance(hit, _ADMIN_READS):
        return None
    if isinstance(hit, GeneralHelpIntent) and hit.topic == "capabilities":
        return None
    return hit


ADMIN_CHANGE_INTENTS = (ChangeSettingIntent, AddSiteIntent, AddTypedSiteIntent, EditSiteIntent, RemoveSiteIntent, ToggleSiteIntent,
                        TeachSiteIntent, SaveRecipeIntent, DeleteRecipeIntent, ReplayRecipeIntent)
# Changes that end in a signed card (checked before the card is made). The others run at once (T1).
ADMIN_CARD_INTENTS = (ChangeSettingIntent, AddSiteIntent, EditSiteIntent, RemoveSiteIntent, SaveRecipeIntent,
                      DeleteRecipeIntent)
MODEL_CHANGE_REFUSAL = ("I change settings and sites only from your exact words. Say it like \"set digest time to "
                        "07:30\" or \"add my eStudent https://...\".")
