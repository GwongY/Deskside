"""Fill an uploaded PDF form from the owner's stored details (docs/FORM_FILL_SPEC.md).

Pure functions plus PyMuPDF: no database, no network. The service (chat/service.py) loads the
stored details, asks for the owner's approval and calls these.

The one rule that shapes everything: THE MODEL NEVER SEES A VALUE. `map_fields` sends the form's
labels (wrapped as untrusted data) and gets back which profile key each field wants; code copies
the values. Nothing here logs, and every function that returns something for a card or an API
response returns masked values only (`display_value`).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

import pymupdf
from pydantic import BaseModel

from secretary.llm.client import JsonLLM
from secretary.safety import personal_detail
from secretary.safety.untrusted import UNTRUSTED_RULES, detect_injection, wrap_untrusted

MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PAGES = 30
MAX_FIELDS_PER_CALL = 60
MAX_LABEL_CHARS = 80
MAX_SCAN_CHARS = 400_000  # text scanned for injections across all pages

PLAIN_KEYS = ("name", "name_chinese", "student_id", "programme", "major", "department", "year", "gpa",
              "institution", "email")
SENSITIVE_KEYS = personal_detail.KEYS
ALLOWED_KEYS = PLAIN_KEYS + SENSITIVE_KEYS

KEY_TITLES = {
    "name": "Name (English)", "name_chinese": "Name (Chinese)", "student_id": "Student ID",
    "programme": "Programme", "major": "Major", "department": "Department", "year": "Year of study",
    "gpa": "GPA", "institution": "Institution", "email": "Email",
    **personal_detail.TITLES,
}

NO_FIELDS_LINE = "This PDF has no fillable boxes, so I can't write into it. Here is what it asks for."
SUSPICIOUS_LINE = "This PDF contains text that tries to give instructions to an AI. I won't fill it."
SECRET_WARNING = "This form asks for a password/PIN; real forms don't. Check it is genuine."
FILLED_MESSAGE = "Check it, sign it and submit it yourself. Your original file is unchanged."

_WS = re.compile(r"\s+")
_TEXT_TYPES = {pymupdf.PDF_WIDGET_TYPE_TEXT: "text", pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "combo",
               pymupdf.PDF_WIDGET_TYPE_LISTBOX: "list"}
_READ_ONLY = 1
_PASSWORD_FLAG = 1 << 13


# --- analysis ------------------------------------------------------------------------------------

@dataclass(frozen=True)
class FormField:
    field_name: str
    label: str
    page: int  # 1-based
    max_len: int  # 0 = no limit
    kind: Literal["text", "combo", "list"] = "text"
    choices: tuple[str, ...] = ()
    secret: bool = False


@dataclass
class FormAnalysis:
    page_count: int
    fields: list[FormField] = field(default_factory=list)  # boxes the code may fill (unique by name)
    other_fields: list[str] = field(default_factory=list)  # labels of boxes the owner fills himself
    fillable: bool = False
    suspicious: bool = False
    checklist: list[str] = field(default_factory=list)  # for a flat PDF: what it asks for (no values)
    secret_labels: list[str] = field(default_factory=list)

    @property
    def total_fields(self) -> int:
        return len(self.fields) + len(self.other_fields)


def _clean_label(text: str) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    t = re.sub(r"[\s_:：*＊.…]+$", "", t)
    t = re.sub(r"^[\s_*＊]+", "", t)
    return t[:MAX_LABEL_CHARS]


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return min(a1, b1) - max(a0, b0)


def _nearby_label(words: list[tuple], rect: pymupdf.Rect) -> str:
    """The text to the left of the box on the same line, else the line of text just above it."""
    height = max(rect.height, 1.0)
    left = [w for w in words
            if w[2] <= rect.x0 + 3 and rect.x0 - w[2] <= 220
            and _overlap(w[1], w[3], rect.y0, rect.y1) >= 0.4 * min(max(w[3] - w[1], 1.0), height)]
    if left:
        left.sort(key=lambda w: w[0])
        run = [left[-1]]
        for w in reversed(left[:-1]):
            if run[0][0] - w[2] <= 14:
                run.insert(0, w)
            else:
                break
        text = _clean_label(" ".join(str(w[4]) for w in run))
        if text:
            return text
    above = [w for w in words
             if w[3] <= rect.y0 + 2 and rect.y0 - w[3] <= 30 and w[2] > rect.x0 - 5 and w[0] < rect.x1]
    if above:
        line_bottom = max(w[3] for w in above)
        line = sorted((w for w in above if abs(w[3] - line_bottom) <= 3), key=lambda w: w[0])
        return _clean_label(" ".join(str(w[4]) for w in line))
    return ""


def _xfa_present(doc: pymupdf.Document) -> bool:
    try:
        kind, root = doc.xref_get_key(-1, "Root")
        if kind != "xref":
            return False
        root_xref = int(root.split()[0])
        kind, acro = doc.xref_get_key(root_xref, "AcroForm")
        if kind == "xref":
            return doc.xref_get_key(int(acro.split()[0]), "XFA")[0] != "null"
        if kind == "dict":
            return "/XFA" in acro
    except Exception:  # noqa: BLE001 - an odd file is simply not XFA
        return False
    return False


def analyse_pdf(data: bytes) -> FormAnalysis:
    """Read the form's boxes. Raises ValueError with an owner-facing reason for a file it must refuse."""
    if not data:
        raise ValueError("That file is empty.")
    if len(data) > MAX_PDF_BYTES:
        raise ValueError("That PDF is larger than 10 MB.")
    if b"%PDF-" not in data[:1024]:
        raise ValueError("That is not a PDF file.")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        raise ValueError("I could not read that PDF.") from exc
    try:
        if doc.needs_pass or doc.is_encrypted:
            raise ValueError("That PDF is password-protected, so I can't open it.")
        if doc.page_count > MAX_PAGES:
            raise ValueError(f"That PDF has more than {MAX_PAGES} pages.")
        analysis = FormAnalysis(page_count=doc.page_count)
        scan: list[str] = []
        seen: set[str] = set()
        page_texts: list[str] = []
        any_widget = False
        for pno, page in enumerate(doc, start=1):
            text = page.get_text()
            page_texts.append(text)
            scan.append(text)
            words = None
            for w in page.widgets():
                any_widget = True
                name = str(w.field_name or "")
                if name in seen:
                    continue
                seen.add(name)
                if words is None:
                    words = page.get_text("words")
                label = _clean_label(str(w.field_label or "")) or _nearby_label(words, w.rect)
                shown = label or name or f"Field {len(seen)}"
                scan.append(f"{name}\n{label}\n{w.field_value if isinstance(w.field_value, str) else ''}")
                secret = bool(int(w.field_flags or 0) & _PASSWORD_FLAG) or is_secret(label) or is_secret(name)
                kind = _TEXT_TYPES.get(w.field_type)
                if kind is None or int(w.field_flags or 0) & _READ_ONLY:
                    analysis.other_fields.append(shown)  # checkbox, radio, signature, read-only
                    continue
                prefilled = isinstance(w.field_value, str) and w.field_value.strip() != ""
                if prefilled and not secret:
                    analysis.other_fields.append(shown)  # it already holds an answer: not overwritten
                    continue
                choices = tuple(str(c[0] if isinstance(c, (list, tuple)) else c) for c in (w.choice_values or ()))
                analysis.fields.append(FormField(
                    field_name=name, label=shown, page=pno, max_len=int(w.text_maxlen or 0), kind=kind,
                    choices=choices, secret=secret))
                if secret:
                    analysis.secret_labels.append(shown)
        if not any_widget and _xfa_present(doc):
            raise ValueError("That is an XFA form (an older Adobe format), which I can't fill.")
        analysis.fillable = any_widget
        scanned = "\n".join(scan)[:MAX_SCAN_CHARS]
        analysis.suspicious = detect_injection(scanned) or any(
            detect_injection(f.label) or detect_injection(f.field_name) for f in analysis.fields)
        if not any_widget:
            analysis.checklist, secrets = checklist_from_text("\n".join(page_texts))
            analysis.secret_labels.extend(secrets)
        return analysis
    finally:
        doc.close()


# --- label matching ---------------------------------------------------------------------------------

_SECRET = re.compile(
    r"password|pass\s*code|passcode|\bpin\b|\botp\b|one[\s-]?time|verification\s*code|\bcvv2?\b|\bcvc2?\b|"
    r"security\s+code|credit\s+card|debit\s+card|(?<!identity\s)(?<!id\s)(?<!hk\s)(?<!student\s)card\s+(?:number|no\b)|"
    r"密碼|密码|驗證碼|验证码|信用卡", re.IGNORECASE)
# Someone other than the owner (a parent, a referee, an employer ...) or a non-personal address.
_OTHER_PERSON = re.compile(
    r"parent|guardian|father|mother|spouse|husband|wife|emergency|referee|referrer|employer|supervisor|"
    r"sponsor|guarantor|next\s+of\s+kin|relative|家長|監護|监护|緊急|紧急|父親|母親|父亲|母亲|配偶|僱主|雇主|擔保|担保|推薦人|推荐人",
    re.IGNORECASE)
_NOT_PERSONAL_ADDRESS = re.compile(
    r"university|institution|school|company|office|work\s*place|workplace|branch|hospital|clinic|bank|"
    r"department|faculty|公司|學校|学校|大學|銀行|辦公", re.IGNORECASE)


def is_secret(text: str) -> bool:
    return bool(_SECRET.search(text or ""))


def _norm(text: str) -> str:
    t = re.sub(r"([a-z])([A-Z])", r"\1 \2", text or "").replace("_", " ")
    t = re.sub(r"\s+", " ", t).strip().casefold()
    return re.sub(r"[\s:：*＊.…]+$", "", re.sub(r"^[\s*＊]+", "", t))


def _other_person(t: str) -> bool:
    if _OTHER_PERSON.search(t):
        return True
    return ("address" in t or "地址" in t) and bool(_NOT_PERSONAL_ADDRESS.search(t))


_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple((k, re.compile(p, re.IGNORECASE)) for k, p in (
    ("email", r"e[\s-]?mail|電郵|电邮|電子郵件|电子邮件"),
    ("student_id", r"student\s*(?:id|no|number|card)\b|\bstu(?:dent)?\.?\s*id\b|學號|学号|學生編號"),
    ("hkid", r"\bhkid\b|\bhk\s*id\b|\bhkic\b|hong\s*kong\s+(?:id|identity)|identity\s+card|\bid\s*card\b|"
             r"身份證|身分證|身份证"),
    ("passport_no", r"passport|護照|护照"),
    ("date_of_birth", r"date\s+of\s+birth|\bd\.?o\.?b\b|birth\s*date|birthday|出生日期|出世日期|生日"),
    ("bank_account", r"account\s*(?:no|number|#)|\ba/c\b|bank\s+account|戶口號碼|户口号码|賬戶|帳戶|戶口"),
    ("bank_name", r"^bank(?:\s+name)?$|^name\s+of\s+bank$|^銀行(?:名稱)?$"),
    ("phone", r"mobile|phone|\btel\b|telephone|contact\s+(?:no|number)|whatsapp|電話|电话|手提|手機|聯絡電話"),
    ("address", r"^(?:(?:home|residential|mailing|postal|correspondence|permanent|contact|current)\s+)?address$|"
                r"地址|住址"),
    ("programme", r"programme|program(?!\s*code)|study\s+course|課程|课程"),
    ("major", r"\bmajor\b|主修"),
    ("department", r"department|faculty|學系|学系|學院"),
    ("year", r"^(?:current\s+)?year$|year\s+of\s+(?:study|programme|program)|study\s+year|年級|年级"),
    ("gpa", r"\bc?gpa\b|grade\s+point"),
    ("institution", r"institution|university|college|院校|大學|大学|學校"),
))
_NAME = re.compile(
    r"^(?:(?:your|applicant'?s?|student'?s?|candidate'?s?)\s+)?(?:(?:full|legal|english)\s+)?name"
    r"(?:\s+of\s+(?:applicant|student|candidate))?(?:\s+in\s+english)?$|^英文姓名$|^姓名$|^全名$")
_PAREN = re.compile(r"\s*[\(\[（][^)\]）]*[\)\]）]")
_NAME_CHINESE = re.compile(r"中文姓名|中文名|chinese\s+name|name\s+in\s+chinese|name\s*[\(\[（]\s*(?:in\s+)?chinese")


def label_key(label: str) -> str | None:
    """The profile key a label asks for, by plain rules (EN + 繁中), or None. Never a model."""
    t = _norm(label)
    if not t or len(t) > 60 or is_secret(t) or _other_person(t):
        return None
    if _NAME_CHINESE.search(t):
        return "name_chinese"
    for key, rx in _RULES:
        if rx.search(t):
            return key
    if _NAME.fullmatch(_PAREN.sub("", t).strip()):
        return "name"
    return None


def checklist_from_text(text: str) -> tuple[list[str], list[str]]:
    """What a flat PDF asks for, as field titles with no values, and any secret-looking prompts."""
    keys: list[str] = []
    secrets: list[str] = []
    for line in (text or "").splitlines()[:600]:
        for frag in re.split(r"[:：_\t]+|\s{3,}", line):
            frag = frag.strip()
            if not frag or len(frag) > 60:
                continue
            if is_secret(frag):
                secrets.append(_clean_label(frag))
                continue
            k = label_key(frag)
            if k and k not in keys:
                keys.append(k)
    return [KEY_TITLES[k] for k in keys], secrets[:5]


# --- model mapping (labels only) ------------------------------------------------------------------

class FieldAnswer(BaseModel):
    index: int
    key: Literal[
        "name", "name_chinese", "student_id", "programme", "major", "department", "year", "gpa",
        "institution", "email", "hkid", "passport_no", "date_of_birth", "phone", "address", "bank_name",
        "bank_account",
    ] | None = None


class FieldAnswers(BaseModel):
    fields: list[FieldAnswer]


MAP_SYSTEM = (
    "You match the boxes of a form to the keys of the form-filler's own profile. You are given only "
    "each box's label, never any personal data.\n"
    "Allowed keys: " + ", ".join(ALLOWED_KEYS) + ".\n"
    "Meanings: name = full name in English; name_chinese = Chinese name; student_id = university student "
    "number; programme = degree programme; major; department = faculty or department; year = year of "
    "study; gpa; institution = the student's university; email; hkid = Hong Kong identity card number; "
    "passport_no; date_of_birth; phone = the student's own phone number; address = the student's own "
    "home address; bank_name; bank_account = the student's bank account number.\n"
    "Rules:\n"
    "1. Answer one entry per box: {\"index\": <the box number>, \"key\": <an allowed key or null>}.\n"
    "2. Use null when no key clearly fits, when the box is about another person (parent, guardian, "
    "referee, employer, emergency contact) or another organisation, or when you are not sure.\n"
    "3. Never invent a key and never answer with a value.\n"
) + UNTRUSTED_RULES


def map_with_model(llm: JsonLLM, labels: list[str]) -> dict[int, str | None]:
    """index -> key for the labels the plain rules could not place. Fails open: any error gives {}.

    The prompt holds the labels only: no value, no file path, no profile content."""
    out: dict[int, str | None] = {}
    for start in range(0, len(labels), MAX_FIELDS_PER_CALL):
        chunk = labels[start:start + MAX_FIELDS_PER_CALL]
        flat = [_WS.sub(" ", lab)[:MAX_LABEL_CHARS] for lab in chunk]
        numbered = "\n".join(f"{start + i}: {lab}" for i, lab in enumerate(flat))
        user = "Boxes (number: label):\n" + wrap_untrusted(numbered, "pdf_form")
        try:
            answers = llm.complete_json(system=MAP_SYSTEM, user=user, schema=FieldAnswers,
                                        step="form_field_map", private=True, max_tokens=800)
            entries = list(answers.fields)
        except Exception:  # noqa: BLE001 - no model, bad JSON, privacy guard: those boxes stay blank
            continue
        for e in entries:
            idx, key = getattr(e, "index", None), getattr(e, "key", None)
            if isinstance(idx, int) and start <= idx < start + len(chunk) and key in ALLOWED_KEYS:
                out[idx] = key
    return out


def _split_fields(analysis: FormAnalysis) -> tuple[dict[str, str | None], list[FormField]]:
    """(decided by plain rules, fields left for the model)."""
    result: dict[str, str | None] = {}
    undecided: list[FormField] = []
    for f in analysis.fields:
        if f.secret or _other_person(_norm(f.label)):
            result[f.field_name] = None
            continue
        key = label_key(f.label) or label_key(f.field_name)
        if key:
            result[f.field_name] = key
        else:
            undecided.append(f)
    return result, undecided


def model_labels(analysis: FormAnalysis) -> list[str]:
    """The only text of the form a model is ever sent: the labels of the fields the plain rules could not place."""
    return [f.label for f in _split_fields(analysis)[1]]


def map_fields(analysis: FormAnalysis, llm: JsonLLM | None) -> dict[str, str | None]:
    """field_name -> key (or None). Plain rules first, then the model for the rest."""
    result, undecided = _split_fields(analysis)
    if undecided and llm is not None:
        answers = map_with_model(llm, [f.label for f in undecided])
        for i, f in enumerate(undecided):
            result[f.field_name] = answers.get(i)
    for f in undecided:
        result.setdefault(f.field_name, None)
    return result


# --- plan: which box gets which stored value --------------------------------------------------------

@dataclass(frozen=True)
class PlanItem:
    field_name: str
    label: str
    key: str
    value: str = field(repr=False)  # the text to write; never put it in a card, a log or a response
    display: str = ""  # what the card may show: masked for sensitive keys


@dataclass
class FillPlan:
    items: list[PlanItem] = field(default_factory=list)
    blank: list[str] = field(default_factory=list)  # labels the owner fills himself

    def args(self) -> list[list[str]]:
        """What the approval token signs: field names and keys, no values."""
        return [[i.field_name, i.key] for i in self.items]


def format_value(key: str, value: str, ff: FormField) -> str | None:
    """The text to write into one box, or None when it cannot be written as is."""
    text = value
    if key == "date_of_birth" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        y, m, d = value.split("-")
        text = value if re.search(r"yyyy[-/.]?mm[-/.]?dd|\biso\b", ff.label, re.IGNORECASE) else f"{d}/{m}/{y}"
    if ff.kind in ("combo", "list"):
        for c in ff.choices:
            if c.casefold() == text.casefold() or c.casefold() == value.casefold():
                return c
        return None
    if ff.max_len and len(text) > ff.max_len:
        return None
    return text


def display_value(key: str, stored: str, written: str) -> str:
    """Card text for a value: masked when sensitive, else the plain profile value."""
    if key in SENSITIVE_KEYS:
        return personal_detail.mask(key, stored)
    return written[:60]


def build_plan(analysis: FormAnalysis, mapping: dict[str, str | None], values: dict[str, str]) -> FillPlan:
    plan = FillPlan(blank=[o for o in analysis.other_fields])
    for f in analysis.fields:
        key = mapping.get(f.field_name)
        stored = (values.get(key) or "").strip() if key else ""
        written = format_value(key, stored, f) if key and stored and not f.secret else None
        if key is None or written is None:
            plan.blank.append(f.label)
            continue
        if any(ord(ch) > 0xFF for ch in written):
            # The box font (Helv) has no CJK glyphs: some viewers would show an empty box while the
            # card says "filled", so the owner could submit it blank. Leave it to him until verified.
            plan.blank.append(f"{f.label} (Chinese text: please type it yourself)")
            continue
        plan.items.append(PlanItem(field_name=f.field_name, label=f.label, key=key, value=written,
                                   display=display_value(key, stored, written)))
    return plan


def values_hash(items: list[PlanItem] | list[tuple[str, str]]) -> str:
    """sha256 over the sorted (key, value) pairs the plan will write. Only the hash is signed."""
    pairs = sorted({(i.key, i.value) if isinstance(i, PlanItem) else (i[0], i[1]) for i in items})
    return hashlib.sha256(json.dumps(pairs, ensure_ascii=True).encode("utf-8")).hexdigest()


def card_text(analysis: FormAnalysis, plan: FillPlan, *, model_used: bool | None = None) -> str:
    lines = [f"This form has {analysis.total_fields} fields. I can fill {len(plan.items)} from your details:"]
    lines += [f"{i.label}: {i.display}" for i in plan.items]
    if plan.blank:
        shown = ", ".join(plan.blank[:25]) + (f" and {len(plan.blank) - 25} more" if len(plan.blank) > 25 else "")
        lines.append(f"Left blank (you fill these): {shown}")
    if analysis.secret_labels:
        lines.append(SECRET_WARNING)
    if model_used is not None:  # B4: say exactly what the model was shown
        labels = model_labels(analysis) if model_used else []
        lines.append("The model saw only these field labels: " + "; ".join(labels[:25]) + "." if labels
                     else "The model was not shown any part of this form.")
    return "\n".join(lines)


def checklist_text(analysis: FormAnalysis) -> str:
    lines = [NO_FIELDS_LINE]
    lines += [f"- {title}" for title in analysis.checklist] or ["- (I could not recognise any of my usual details)"]
    if analysis.secret_labels:
        lines.append(SECRET_WARNING)
    return "\n".join(lines)


# --- writing ------------------------------------------------------------------------------------------

def fill_pdf(data: bytes, values: dict[str, str]) -> bytes:
    """A new PDF with `values` (field_name -> text) written into the boxes. The input is not changed."""
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        for page in doc:
            for w in page.widgets():
                if w.field_name in values and w.field_type in _TEXT_TYPES:
                    w.field_value = values[w.field_name]
                    w.update()
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


def output_filename(original: str) -> str:
    stem = re.sub(r"\.pdf$", "", (original or "form").strip(), flags=re.IGNORECASE)
    stem = re.sub(r"[^\w .()\-]", "_", stem).strip(" .") or "form"
    return f"{stem[:80]}_FILLED.pdf"


_PERCENT = re.compile(r"(?:%[0-9A-Fa-f]{2})+")


def decode_header_name(raw: str | None) -> str:
    """The X-Filename header carries encodeURIComponent(name): undo the %XX escapes (UTF-8)."""
    def undo(m: re.Match[str]) -> str:
        return bytes.fromhex(m.group(0).replace("%", "")).decode("utf-8", errors="replace")
    return _PERCENT.sub(undo, raw or "")


def sanitize_upload_name(raw: str | None) -> str:
    name = (raw or "form.pdf").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()[:120]
    return name or "form.pdf"


def public_summary(analysis: FormAnalysis, plan: FillPlan) -> dict[str, Any]:
    """Counts and labels only, safe for an API response."""
    return {"total_fields": analysis.total_fields, "fill_count": len(plan.items),
            "filled": [{"label": i.label, "key": i.key, "value": i.display} for i in plan.items],
            "blank": list(plan.blank), "secret_warning": bool(analysis.secret_labels)}
