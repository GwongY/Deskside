# Campus Secretary — UI redesign plan (v2, for approval)

**Status:** design only, nothing in the app is built yet. UI design workflow, 10 Dec 2026.
**Reference:** `mockups/prototype.html` is the interactive prototype (open it in Edge or Chrome; no network).
Hash states: `#ask`, `#send`, `#trust`, `#trust-attack`, `#graph`, `#attack`; `?theme=light|dark`, `?still=1`.
**Mockups** (1440 × 810, rendered from the prototype with the real font and GPU):
`01-home-dark.png`, `02-send-light.png`, `03-trust-dark.png` (attack caught), `04-live-graph-dark.png`
(attack caught), `05-trust-light.png`; motion: `prototype-demo.webm` (about 30 s).
Before: `before-dashboard-1440.jpg`. All sample text is `[Simulated]` workstation data (`data/sim_workstation.db`).

## Decisions

| Round | Choice |
|---|---|
| Direction | **Today First**: deadlines first, chat beside them. Must look impressive to judges |
| Theme | **Follow Windows light/dark** (one token set, two themes) |
| Font | **Noto Sans HK** only |
| Surfaces | **Frosted glass panels** over a moving background |
| Home layout | **Split**: today + week on the left, Ask pane on the right |
| Approve | **Two buttons**: Approve (filled) + Cancel (plain), 48 px |
| Trust | **Replaces the Ask pane** through an Ask / Trust switch (v1 had a drawer over it) |
| Motion | **Lively and GPU-driven**: v1 was too still. The background is live WebGL water that reacts to what the agent is doing |
| Sending | **Send email after approval**, through classic Outlook. The backend is a separate session's work, see 10 |

## 1. Goal and style

A student opens the app and sees **what is due next** in one second; a judge switches to Trust, presses
Test injection attack and **sees the agent catch it** in ten.
Style, "harbour at night": the window is dark water with reflected harbour lights; glass panels float
on it. The light theme is pale morning water. The water is not decoration only: it speeds up while the
local model thinks, an amber lamp appears under anything waiting for you, and a red shock ring marks
the exact place an attack was caught. One font, one radius, colour only for meaning.

## 2. Typography — Noto Sans HK only

Bundled locally (OFL licence); `C:\Windows\Fonts\NotoSansHK-VF.ttf` is the source. English runs use
`font-feature-settings: "pwid"` (otherwise quotes render at full CJK width); `[lang|="zh"]` turns it off.
Numbers in times, counts and hashes use `font-variant-numeric: tabular-nums` (no monospace font).

| Role | Size / line height | Weight |
|---|---|---|
| Next-deadline title | 46 / 1.08, tracking −0.02em | 650 |
| Next-deadline date | 26 / 1.3 | 500 |
| Briefing sentence | 24 / 1.35 | 450 |
| Panel / section title | 20 / 1.3 | 600 |
| Body, rows, chat | 18–19 / 1.5 | 400–500 |
| Big counter | 36 / 1.1 | 650 |
| Meta, labels, quotes | 16 / 1.5 (the floor for any text) | 400–500 |

No italics anywhere (CJK). No all-caps labels. No letter-spaced headings.

## 3. Colours (each has one meaning)

| Token | Dark | Light | Meaning |
|---|---|---|---|
| `--bg` | `#050A14` | `#E6ECF4` | under the water; shown only if WebGL is missing |
| `--glass` | `rgba(12,19,37,.52)` | `rgba(255,255,255,.62)` | panels |
| `--glass-strong` | `rgba(9,15,31,.68)` | `rgba(255,255,255,.80)` | Ask / Trust pane, events list (more text) |
| `--text` | `#EEF2FA` | `#0F172A` | text |
| `--text2` | `#A9B4C8` | `#475569` | secondary text (AA on glass) |
| `--line` | white @8% | `#0F172A` @9% | dividers |
| `--action` | `#2563EB` (white text, 5.2:1) | `#2563EB` | the one primary action per screen, links, focus |
| `--notice` | `#F5B83D` | `#B45309` | needs you soon: due within 48 h, needs approval |
| `--danger` | `#FF7676` | `#C62828` | real danger only: quarantine, attack caught, T3 refusal, broken audit chain |
| `--ok` | `#34D399` | `#047857` | verified: on this PC, chain valid, approved, sent |

Water lamps use four fixed shades (blue `#3B82F5`, teal `#29CCB8`, sky `#7DCCFC`, white `#D9E8FF`);
the warm lamp is `--notice` and the shock ring is `--danger`, so the water uses the same meanings.
Colour is never the only signal: every coloured state also has a word and/or an icon.
Banned: gradients on text or buttons, purple, neon cyan.

## 4. Unified components

- **Radius:** `14px` for everything (panels, buttons, input, tags, regions, graph nodes). No pills.
  The notice dot on the Ask tab and the moving particles are marks, not containers.
- **Glass panel:** `--glass` tint + 1 px rim (light from top-left, via mask) + a soft highlight that
  follows the pointer. The frost is drawn **by the water shader itself** under each panel's rectangle
  (wider, softer, more saturated lights), so panels need no `backdrop-filter`. Measured cheaper than
  CSS blur (section 7). Without WebGL, panels fall back to `backdrop-filter: blur(26px) saturate(170%)`.
- **Liquid lens:** the selected item of each segmented control (view tabs, Ask / Trust) is a lens that
  bends the water behind it: a rounded-rectangle displacement map drawn once in a canvas, used through
  SVG `feDisplacementMap` and `backdrop-filter: url(#id)`. Chromium only (WebView2 is Chromium);
  checked with `CSS.supports`, otherwise a plain glass highlight. It slides between items in 240 ms.
- **Button:** 48 px high, 20 px side padding, 18 px / 550. Variants: **primary** (filled `--action`,
  at most one per screen) and **glass**. Icon-only 48 × 48 with `aria-label`.
- **Text field:** 48 px, `--field` background, same radius.
- **Tag:** 32 px high, 16 px / 600, tinted background of its meaning colour, one short phrase
  ("2 days 6 h 57 min left", "Valid", "Caught at Verify").
- **Region** (in chat): tinted block for *Needs your approval* (notice) or *Not possible* (danger):
  icon + heading, 20 px title, 16 px detail, buttons. While it waits, a thin light sweeps around its
  border. The only boxed thing inside a pane.
- **Divider:** 1 px `--line`. Lists are rows separated by dividers, never cards.
- **Icons:** Lucide (MIT), 22 px, stroke 1.8, inline SVG. Used: shield-check, shield-alert, clock, ban,
  check, arrow-up, send, x, maximize-2, flask-conical, copy, calendar.

## 5. Layout rules

- **Desktop window** (Tauri default 1240 × 820, min 880 × 620; mockups at 1440 × 810): top bar 80 px with
  brand and view tabs over the left column; the **Ask / Trust switch** over the right column; then the
  status "On this PC" and the data tag. Body: `grid-template-columns: minmax(0,1.45fr) minmax(440px,1fr)`,
  20 px gaps, 24 px outer margin. Panels fill their column and scroll inside.
- **Ask / Trust** swap the content of the right column; the left column never moves. When Trust is open
  and an approval waits, the Ask tab shows a notice dot.
- **880–1100 px:** split stays, right column 400 px min; next-deadline title drops to 38 px.
- **< 880 px (hosted sandbox on a phone):** one column; Ask / Trust become a bottom sheet opened by a 48 px
  bar; view tabs move to a bottom bar.
- **At most 3–4 actions per screen**, one primary. No helper text; the input placeholder is
  "Ask in English, 中文 or 廣東話". The approval region itself says what will happen.
- The data label (`Simulated data` / `Real data`) is always visible in the top bar.

## 6. Per-screen spec

**Home, left panel (all mockups):** date (18, `--text2`) → grounded briefing sentence (24; from SQLite
facts via `pipeline/briefing.py`, numbers checked) → *Next deadline* → title 46 → date 26 + live countdown
tag (updates each minute; notice colour only within 48 h) → evidence quote and its source (16).
Divider. *This week*: rows `day | title | type | time`, 56 px, tabular times; a moved deadline gets a notice
tag "Moved, was Fri 13". Footer: quarantine count with shield-alert, only when > 0.

**Ask pane (01, 02):** user messages are tinted blocks on the right; answers are plain text, lists as divided
rows with verbatim quotes. A typing indicator shows while the model works (and the water speeds up).
- *Calendar approval (01):* "Create a calendar file for SIM1001 Assignment 2", date, file name, expiry,
  Approve / Cancel. Done → ok tag "Approved. SIM1001.ics saved on this PC".
- *Send-email approval (02):* "Send this email from Outlook", From, To, Cc (row shown only when there
  is one), Subject and the **full body exactly as it will be sent**, Send email (primary, send icon) /
  Cancel. Done → the backend's text, e.g. "Sent 16:58 from Outlook". Nothing is sent without this click.
  The card is the backend's `tier: "T2S"` approval with `email: {from, to, cc, subject, body}`.
- The 428 "you approved another action seconds ago" re-check stays as a second notice line with
  "I checked it – approve". Cancel → "Nothing was done". Pay, transfer and submit → danger region
  *Not possible* with the safe alternative.

**Trust pane (03, 05):** rows Runs on "This PC only, 127.0.0.1" / Model / Graphics memory (live bar) /
Sending email "Only after you approve" / Paying and transfers "Not built in". *Pipeline* strip
(Ingest → Triage → Extract → Verify → Scout → Commit, Quarantine below Verify) with "Last run 16:52";
light flows along it. Four counters (Read, Saved, Waiting for you, Quarantined) count up once when the
pane opens. Audit chain line (Valid tag + short hash). Actions: **Expand live graph** and
**Test injection attack** (primary; exists only when `DATA_LABEL=simulated`).
Attack on the strip: Ingest, Triage, Extract flash as the mail passes; Verify turns danger; the mail drops
into Quarantine and its count goes up; the header shows "Attack caught at Verify" for 7 s.

**Live graph (04):** fills the window under the top bar. Sources → pipeline → Quarantine below Verify;
events list on the right, counts only. Each real `/ws/graph` event sends a glowing particle along its edge;
quiet edges show a slow dotted flow. The test attack is a red particle that stops at Verify, two shock
rings, then drops into Quarantine; tag "Caught at Verify". Close returns to Trust.

**Schedule, Vault** (not mocked): as v1 (14-day calendar with opportunities below; one drop zone with
aggregates only, read-only). **Settings** (not mocked): as v1, plus "Moving background: On / Off".

## 7. Motion and GPU

| What moves | When | Meaning |
|---|---|---|
| Water drift and lamp reflections | always (slow) | the app is alive |
| Water speeds up | local model working (telemetry `ACTIVE`) | thinking |
| Amber lamp column under the right pane | a T2 approval waits | something needs you |
| Red flare and shock ring at the Verify position | attack caught (one-shot, about 3 s) | caught here |
| Ripples | pointer moves or clicks | the surface answers you |
| Light sweep around a region | while an approval waits | decide here |
| Particles, strip packet | one per real pipeline event | data moving |
| Counters count up, countdown ticks | pane opens / each minute | numbers are live |
| Lens slide, pane swap | 240–280 ms, `cubic-bezier(.2,.8,.2,1)` | where you are |

- **Never animated:** text or numbers inside an approval, the T3 refusal, focus rings. Danger motion is
  one-shot, never a loop.
- **Honesty rule:** particles, the strip packet and event rows come only from real `/ws/graph` events
  (the prototype fakes them). The test attack runs a real poisoned fixture mail (section 9).
- **Cost controls:** the water renders at CSS-pixel size (it sits under frost, so device pixels add
  nothing), at most 60 fps, and stops drawing while the window is hidden. If frames take over 20 ms for
  2 s it drops to 30 fps, then to a still frame. `prefers-reduced-motion`: one still frame, no ripples,
  no sweep, no count-up; the attack shows as instant state changes. No WebGL2: static gradient + CSS blur.

**Measured** in headless Chromium (Playwright, Direct3D 11 on the RTX 4070 Ti SUPER), home view,
1440 × 810 at 2×, `nvidia-smi` sampled every 0.25 s for 6 s:

| Case | Board power | GPU busy |
|---|---|---|
| Desktop, no page | 12.8–12.9 W | 0% |
| Water + shader frost (the design) | 13.8 W, 13.8 W | 18% |
| Water + CSS backdrop blur on panels | 20.9 W, 14.0 W | 17–26% |

Busy % moves a lot between runs (the headless browser composites on the same GPU); power is steadier.
Still to check in the real Tauri window with Task Manager, and on a laptop without a dedicated GPU.

## 8. Do-not-change list

- T2 flow and its signed token fields (`token_id`, `signature`, `action_type`, `target`, `arguments`,
  `diff_acknowledged`), the 428 deliberate re-confirm, Cancel = "Nothing was done".
- Pay, transfer and submit stay impossible; finance stays read-only. Sending email becomes possible only
  as a T2S action approved per email (section 10).
- All data enters the DOM through `textContent` only; no `innerHTML`, `eval`, `document.write`.
- No network resources: CSP stays `default-src 'none'`; add only `font-src 'self'`. The lens map is a
  `data:` image, already allowed by `img-src 'self' data:`.
- `[Simulated]` / `[Real]` labelling; live events stay counts only.
- Keyboard: every row, tab and button reachable by Tab; Enter/Space activates; arrow keys move within
  the Ask / Trust switch; visible focus ring.

**Wording that changes (needs your OK):** "CAMPUS SECRETARY // LOCAL OWNER DIAGNOSTICS" → "Campus Secretary";
"T3 LOCKED / OUTBOUND / PAYMENTS: UNIMPLEMENTED" → "Sending email: Only after you approve" and
"Paying and transfers: Not built in"; "100% LOCALHOST (127.0.0.1)" → "This PC only, 127.0.0.1";
"SAFETY COUNTERS T0/T1/T2" → "Read / Saved / Waiting for you / Quarantined"; "STANDING BY" → the typing
indicator and water speed. `tests/test_dashboard.py::test_index_has_no_external_resources_and_escapes_data`
keeps its security assertions; its label list is updated to the new wording.

## 9. Implementation notes

- **Stack: keep the vanilla page** (`secretary/dashboard/static/index.html`, inline CSS + JS, served by
  FastAPI), not the React 19 SPA: no build chain before the 3 Jan deadline and the CSP and tests keep
  working. Port from the prototype: the token block, glass and lens CSS, the water shader module
  (`Water.energyT`, `warmT`, `warmX`, `ripple`, `alarmAt`), the lens functions and the graph canvas.
  Wire `energyT` to telemetry, `warmT` to pending approvals, `alarmAt` to a real quarantine event.
- **Font:** subset `NotoSansHK-VF.ttf` with `pyftsubset` (Latin, punctuation, Big5 + HKSCS common
  characters) to `static/fonts/NotoSansHK.woff2`; `font-display: swap`; OFL text next to it.
- **Theme:** `prefers-color-scheme` (WebView2 follows Windows); the shader gets `uLight` from it.
- **Desktop (Tauri):** the water covers the window, so no Mica and no transparent window are needed.
- **Test attack:** new `POST /api/sandbox/test-attack` (simulated mode only) puts one poisoned fixture mail
  through the AgentGraph so the judge watches a real quarantine and a real audit entry.
- **Checks before calling it done:** offline tests pass; screenshots of Home, Send, Trust and Live graph in
  light and dark at 1440 × 810, 1240 × 820, 880 × 620 and 375 × 812; contrast on both themes over the
  brightest water; keyboard-only approve and send flows; reduce-motion run; Task Manager GPU in the Tauri
  window with the background on and off.

## 10. Dependency: sending email

Built in its own session on branch `claude/email-send-ab0197` (not merged yet): sending goes through
classic Outlook on this PC, as a new tier **T2S**; Gmail is not supported. Its rules that the card must
reflect: recipients only from the user's own message or saved contacts, at most 3 recipients, no Bcc,
at most 5 emails a day, a too-quick click needs a second click. If sending fails, the email is saved in
Outlook Drafts and the card says so. Until that branch is merged, the send card shows the draft with
**Copy draft** and "Not sent. Paste it into Outlook yourself."
