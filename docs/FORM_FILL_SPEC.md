# Fill an uploaded PDF form from chat — spec, 11 Dec 2026

Goal: the owner drops a fillable PDF into the dashboard **Ask** chat ("fill this in for me") and gets a
filled **copy** back after one Approve tap. He signs and submits it himself.

All of `CLAUDE.md` §3 holds. This is a **T2** action (staged, owner-approved, local output, like the
`.ics` export). Nothing is submitted, uploaded or emailed. No T3 executor is added.

## Core rules (the reasons the design looks like this)

1. **The model never sees a value.** It sees only the form's field names/labels and answers which
   profile key each one wants. Code copies the values. A test proves no value reaches any prompt.
2. **Dashboard only.** A filled form can hold an HKID; Discord is a cloud service, so a filled
   PDF must never go through it. A PDF sent to the Discord bot gets: "Forms with personal details
   are filled in the desktop app's Ask chat, so they never leave your PC." Sensitive values are
   also never typed in Discord (see §3).
3. **The original is never changed.** The output is a new file, `<name>_FILLED.pdf`.
4. **No guessing.** A field the code cannot fill from a stored value stays blank and is listed.
5. **Never fill secrets.** Fields whose name/label matches password, passcode, PIN, OTP,
   one-time, verification code, CVV/CVC, security code, card number, 密碼, 驗證碼, 信用卡 stay blank,
   and the card says: "This form asks for a password/PIN; real forms don't. Check it is genuine."

## 1. Upload and analysis — `secretary/pipeline/form_fill.py` (new, pure functions + PyMuPDF)

`analyse_pdf(data: bytes) -> FormAnalysis` (no DB, no model):
- Refuse (ValueError with an owner-facing reason): empty, not `%PDF`, > 10 MB, > 30 pages,
  encrypted/password-protected, XFA-only forms.
- Collect text widgets (`page.widgets()`, type TEXT; also COMBOBOX/LISTBOX if the chosen value is
  one of its options). Skip checkboxes, radio buttons and signature fields: list them as
  "you fill these". Record per field: `field_name`, a short label (the widget's `field_label` if set,
  else the nearest text to its left/above on the page, ≤ 80 chars), page number, max length.
- **No fields** (scanned or flat PDF) → `fillable=False`; the chat replies with a checklist built
  from §2's label matching on the page text, with no values in it, and the line
  "This PDF has no fillable boxes, so I can't write into it. Here is what it asks for."
- Run `detect_injection` over the page text and all labels. Any hit → `suspicious=True`: no fill,
  reply "This PDF contains text that tries to give instructions to an AI. I won't fill it."

## 2. Field → profile-key mapping

Allowed keys (the only answers the model may give, plus `null`):
- Plain profile (`profile` table, existing): `name`, `name_chinese`, `student_id`, `programme`,
  `major`, `department`, `year`, `gpa`, `institution`, `email`.
- **Sensitive** (vault, §3): `hkid`, `passport_no`, `date_of_birth`, `phone`, `address`,
  `bank_name`, `bank_account`.
- Add `name_chinese`, `student_id`, `email` to `chat/profile_edit.PROFILE_FIELDS` (same rules).
  `email` must pass `send_mail.is_plain_address`.

Mapping:
1. **Deterministic first** (`label_key(label) -> key | None`): EN + 繁中 synonyms, e.g.
   "Name (English)|Full name|英文姓名" → name, "中文姓名" → name_chinese, "Student ID|Student No|學號" →
   student_id, "HKID|Identity Card No|身份證號碼" → hkid, "Date of Birth|DOB|出生日期" → date_of_birth,
   "Mobile|Phone|Contact No|電話" → phone, "Address|地址" → address, "Programme|課程" → programme,
   "Year of study|年級" → year, "GPA" → gpa, "Email|電郵" → email, "Bank|銀行" → bank_name,
   "Account No|戶口號碼" → bank_account.
2. **Model for the rest** (only if `make_llm` gives one; fail open to `null`): one call,
   labels wrapped with `safety/untrusted.wrap_untrusted(..., source="pdf_form")`, strict schema
   `{"fields": [{"index": int, "key": Literal[...allowed keys...] | None}]}`, ≤ 60 fields per call.
   The prompt holds labels only; never a value, a file path or profile contents.
3. A key used by two fields is fine (e.g. two "Name" boxes). Unknown index or key → ignored.

Value formatting (code only): `date_of_birth` stored ISO, written `DD/MM/YYYY` (or `YYYY-MM-DD`
if the label says so); a value longer than the widget's max length → leave blank and list it.

## 3. Sensitive details in the vault — `store/finance_db.py`

- New table in `data/finance.db` (encrypted by SQLCipher when available):
  `personal_detail(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)`.
  Functions: `get_personal_details(conn) -> dict`, `set_personal_detail(conn, key, value, now)`,
  `delete_personal_detail(conn, key)`. Add the table to `decommission_wipe` / compliance checks.
- `mask(key, value)`: hkid → `A12****(3)`, passport → first 2 + `****`, phone → `****5678`,
  bank_account → `****1234`, date_of_birth → `**/**/1999`, address → first 6 chars + `…`.
  **Only masked values ever leave `form_fill.py` / the vault** (API responses, cards, logs).
- Validation: HKID format + check digit (standard algorithm), date_of_birth a real past date,
  phone 8 digits (HK) or `+` and 8–15 digits, every value ≤ 120 chars and no `detect_injection` hit.
- **How the owner enters them (never via the model):**
  - Dashboard **Settings → Personal details**: one input per key, masked after save, Delete
    button each. `GET /api/personal-details` (masked only), `PUT /api/personal-details/{key}`,
    `DELETE /api/personal-details/{key}`. Refuse in public sandbox mode.
  - In the Ask chat, a deterministic detector in `parse_intent` **before** `_route` (like
    `detect_save_contact`): "my HKID is …", "my date of birth is …", "我身份證號碼係 …",
    "my phone number is …", "my address is …". It saves the value (validated), replies with the
    masked value, and the text never goes to the model. Also apply it in `smalltalk`/`_route`
    guards: if a message contains an HKID pattern and no detector matched, do not send it to the
    model; reply "That looks like an ID number. Say 'my HKID is …' to save it, or remove it."
  - In Discord (`bot/natural.py`): the same pattern check runs first; reply "Please don't type
    ID numbers in Discord; it is a cloud service. Add them in the desktop app's Settings." and do
    not save or route the message.
- Audit with `repo.audit(conn, "owner", "personal_detail", {"key": key})`: key only, never a value.

## 4. Storage of the upload and the T2 card

- New table (main DB, migration in `store/schema.py`):
  `form_upload(id INTEGER PRIMARY KEY, sha256 TEXT, filename TEXT, size INTEGER, pdf BLOB,
  uploaded_at TEXT, status TEXT)` (status: analysed | filled | expired). The blank form is stored;
  **the filled copy is never stored**. Purge rows older than 7 days alongside `compliance.prune_expired_raw_bodies` (same call sites).
- `POST /api/forms` (raw `application/pdf` body, filename in `X-Filename`, refuse in public
  sandbox, 10 MB limit) → stores the upload, runs §1–§2, then:
  - builds the plan `[(field_name, key)]` for fields whose key has a stored value, and the
    `blank` list (no key / no value / secret / too long / checkbox / signature);
  - `values_hash = sha256` over the sorted `(key, value)` pairs it will use (computed in code;
    the hash, not the values, is signed);
  - `approval_broker.propose(action_type="fill_form", target=str(form_id),
    arguments={"sha256":…, "plan": plan, "values_hash":…}, diff_summary=<card text>)`;
  - returns the proposal in the same shape the chat's T2 cards use, with the card text:
    "This form has N fields. I can fill M from your details:" + one line per filled field
    `Label: masked value` + "Left blank (you fill these): …". Use `textContent` only in the UI.
- Add `"fill_form"` to `_execute_t2_sync` in `chat/service.py`:
  re-load the upload by `target`; refuse if `sha256` differs, if status is not `analysed`, or if
  the current `values_hash` differs ("Your details changed since the card; upload it again.").
  Fill the widgets with PyMuPDF (`widget.field_value = …; widget.update()`), save to bytes
  (`garbage=3, deflate=True`), set status `filled`, record an `action` row with the field
  **names/keys** only, and return `{"ok": True, "filename": "<stem>_FILLED.pdf",
  "pdf_base64": …, "message": "Check it, sign it and submit it yourself. Your original file is unchanged."}`.
- `tier_for_intent` / approval broker: `fill_form` is ordinary T2 (not in `strict_action_types`).

## 5. Dashboard UI — `secretary/dashboard/static/index.html`

- Ask chat: a paper-clip button (`<input type=file accept="application/pdf">`); on choose, POST to
  `/api/forms` and render the returned card with the existing Approve / Cancel card code; on
  Approve, offer the PDF as a download (like the `.ics` download). Also accept drag-and-drop.
- Settings: the Personal details section from §3.
- Untrusted text (labels, filename) via `textContent` only.

## 6. Tests (offline; build test PDFs with PyMuPDF in `tmp_path`, no fixtures with real data)

- analyse: fillable form found; flat PDF → checklist; encrypted / > 30 pages / not a PDF → refused;
  injection text in a label → suspicious, no card.
- mapping: EN and 中文 labels map deterministically; FakeLLM fills the rest; FakeLLM returning an
  unknown key or index → ignored; **FakeLLM records every prompt and no stored value (HKID, phone,
  address, name) appears in any prompt**.
- secret fields (PIN / password / 驗證碼) stay blank and trigger the warning.
- card shows masked values only; API responses contain no raw sensitive value.
- approve → filled PDF whose widgets hold the right values; original bytes unchanged; replay refused;
  changed details after the card → refused; filled bytes not stored in the DB.
- vault: HKID check digit; masked GET; delete; audit holds the key only.
- chat: "my HKID is A123456(3)" saved without calling the LLM (FakeLLM call count 0); a bare HKID
  in a message never reaches the LLM; Discord DM with an HKID → warning, not saved, not routed;
  Discord PDF attachment → "desktop app" reply.
- the full suite and `tests/test_no_console_windows.py` still pass.

## Out of scope

Word (.docx) forms, web forms, filling checkboxes/radios, signatures, forms that arrive by mail
(offer to fill comes later with the suspicious-mail work), OCR of scanned forms.
