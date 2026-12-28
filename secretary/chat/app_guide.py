"""What this app can do and where things are. The model only picks which entries answer the question; the words are fixed,
so it never invents a button."""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from secretary.chat.admin_intents import CAPABILITIES_RE
from secretary.llm.client import every_field

# (what it is about, English, Cantonese)
GUIDE: tuple[tuple[str, str, str], ...] = (
    ("what this app is, what it can do, where to start, being lost or confused",
     "I look after your calendar, reminders, email and websites on this PC. Three good things to try: \"what's on tomorrow\", \"remind me to pay rent on 5 January\", or \"any important email?\". To connect your things, open Settings and press Open the setup guide.",
     "我喺呢部電腦幫你睇住日曆、提醒、電郵同網站。可以試吓講：「聽日有咩做」、「1月5日提我交租」或者「有冇重要電郵」。想連接你啲嘢，去 Settings 撳「Open the setup guide」。"),
    ("connecting or importing a calendar (Google, Outlook, Apple)",
     "Open Schedule and press Connect a calendar. It shows where to find the private link in Google, Outlook or Apple. To bring in a file, press Bring in a calendar file.",
     "去 Schedule 撳「Connect a calendar」，嗰度會教你喺 Google、Outlook 或 Apple 邊度攞私人連結。有檔案就撳「Bring in a calendar file」。"),
    ("adding, moving or cancelling an event, free times, clashes",
     "Just tell me, for example \"lunch with May tomorrow at 1pm\" or \"move the dentist to 5\". You can also press an event in Schedule to change it.",
     "直接同我講就得，例如「聽日一點同May食飯」或者「睇牙改去五點」。喺 Schedule 撳個活動都可以改。"),
    ("connecting email",
     "Open Settings and look for Mail account. Choose Use Outlook, or Gmail with an app password. I only read it.",
     "去 Settings 搵「Mail account」，揀「Use Outlook」，或者用 Gmail 加 app password。我只會讀，唔會改。"),
    ("reminders and what is due",
     "Tell me, for example \"remind me to renew my passport on 1 March\". Ask \"what's due this week\" to see everything.",
     "直接講，例如「3月1日提我續護照」。想睇晒就問「今個禮拜有咩要交」。"),
    ("health: sleep, steps, exercise, heart rate",
     "Open Vault and find Health. Type a day's numbers there, bring in an Apple Health file, or tell me \"I slept 7 hours last night\". It stays locked on this PC.",
     "去 Vault 搵 Health，可以自己輸入、匯入 Apple Health 檔案，或者同我講「尋晚瞓咗七個鐘」。全部鎖喺呢部電腦。"),
    ("money: bills, bank statements, spending",
     "Open Schedule, then Bills and appointments: each bill shows its date, and its amount when the message gave one. A bank statement file you put in the vault folder is read on this PC. I never pay or move money.",
     "去 Schedule，再撳 Bills and appointments：每張帳單會顯示日期，訊息有寫銀碼嘅話都會顯示。銀行月結單檔案放入 vault 資料夾，我會喺呢部電腦讀。我唔會付款或者轉錢。"),
    ("websites: adding one, watching one for changes, doing something on one",
     "Say \"show my sites\", or open a page in Agent Chrome and say \"add this tab\". Then ask, for example, \"open it and find the opening hours\". I ask before pressing anything that changes the site.",
     "講「show my sites」，或者喺 Agent Chrome 開咗個網頁再講「add this tab」。之後就可以叫我「開佢搵開放時間」。會改到網站嘅掣，我會先問你。"),
    ("filling in a PDF form",
     "Attach the PDF in the chat. I show every value before I make a filled copy.",
     "喺對話加入個 PDF，我會畀你睇晒每一格先整一份填好嘅。"),
    ("changing settings, message times, quiet hours",
     "Tell me what you want, for example \"no messages after 10pm\". Everyday settings change at once and you can undo them. Settings has them all too.",
     "直接講你想點，例如「夜晚十點後唔好搵我」。普通設定即刻改，亦可以改返。Settings 都有晒。"),
    ("undoing something",
     "Say \"undo that\" within 10 minutes. Older changes are under What I did, with an Undo button for 7 days.",
     "十分鐘內講「undo that」就得。舊啲嘅喺「What I did」，七日內都有 Undo 掣。"),
    ("privacy, what leaves this PC, deleting or saving my data",
     "Your mail and files are read by the AI on this PC and are not sent to a cloud AI. Open Settings, then My data, to see, save or delete everything.",
     "你嘅電郵同檔案由呢部電腦嘅 AI 讀，唔會傳去雲端 AI。去 Settings 嘅「My data」可以睇、儲存或者刪除。"),
    ("friends and the AI group",
     "Open Friends. You can chat with a friend's assistant, choose what each friend may know, or start a group where several AIs talk.",
     "去 Friends，可以同朋友嘅助手傾、揀每個朋友可以知啲咩，或者開個 group 俾幾個 AI 一齊傾。"),
    ("using it on the phone, Discord, controlling the PC or its apps from the phone",
     "Connect Discord in Settings, then message me from your phone. The PC has to be on. To let me use your PC's apps from there too, "
     "say \"turn on apps from my phone\" here on the PC.",
     "喺 Settings 連接 Discord，之後就可以用手機搵我。部電腦要開住。想我喺手機都幫你用電腦嘅程式，就喺部電腦呢度講「turn on apps from my phone」。"),
    ("setting up the AI, the AI is not working",
     "Open Settings and press Open the setup guide. If the AI is resting, it starts when you send a message.",
     "去 Settings 撳「Open the setup guide」。AI 休息緊嘅話，你一出聲佢就會開。"),
)


class GuidePick(BaseModel):
    model_config = ConfigDict(json_schema_extra=every_field)

    numbers: list[int] = Field(default_factory=list, max_length=2)


def answer(llm: Any, text: str) -> str | None:
    if CAPABILITIES_RE.match(text):  # also a button on the page: always the same short answer
        return GUIDE[0][2 if re.search(r"[一-鿿]", text) else 1]
    listed = "\n".join(f"{n}. {what}" for n, (what, *_rest) in enumerate(GUIDE, 1))
    try:
        pick = llm.complete_json(
            system="The owner asks how to use their own app. Give the number of the help entry that answers it, two only when both "
                   "are needed, or an empty list when none fits. JSON only.",
            user=f"Entries:\n{listed}\n\nThe owner's message: {text[:400]}", schema=GuidePick, step="app_help", private=True, max_tokens=40)
    except Exception:  # noqa: BLE001 - no guess when the model fails
        return None
    zh = bool(re.search(r"[一-鿿]", text))
    found = [GUIDE[n - 1][2 if zh else 1] for n in dict.fromkeys(pick.numbers) if 0 < n <= len(GUIDE)]
    return "\n\n".join(found) or None
