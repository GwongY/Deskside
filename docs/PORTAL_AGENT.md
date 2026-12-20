# Portal agent: what it does by itself and what waits for you

The browser agent (`run_portal_goal`, chat: "check my GPA on https://...") drives your signed-in Agent Chrome
on the sites in Sites. It keeps its agentic steps, each with a limit.

| Step | By itself (T0) | Waits for your card (T2) | Never (T3) |
| --- | --- | --- | --- |
| Links, tabs, menus, Next, Details, View | yes | if the label is risky | sign-in, sign-out |
| Search boxes, filter dropdowns | yes, if the page only reads (GET) | if the page sends a form (POST) | password, OTP, card, HKID fields |
| Buttons | read-only words (View, Search, Expand) | Submit, Register, Enrol, Accept, Swap, Add, Save, Send, Upload, Book, Apply | Confirm Registration, Pay, Drop, Withdraw, Delete, Checkout |
| Vision (Fara1.5-4B, local) | up to 4 clicks on safe elements | the element under the point is T2 | the element under the point is T3 |

How the limits are enforced:

- **Browser guard.** A route on the tab aborts every non-GET request and every move off your sites. A T0 step
  whose page tries to post a form comes back as an approval card. An approved step may post only to the site.
- **Real element, not the model's word.** A vision click is judged by the element the browser finds under that
  point (`document.elementFromPoint`), so "Next" written by the model cannot hide a Submit button.
- **Exact call.** The card names the page, the step and the element. Before it runs, the page's snapshot hash
  and the element are checked again; a changed page is not pressed. Each card runs once and lasts 15 minutes.
- **Same tab.** The tab stays open at the paused step. After you approve, the agent does that one step and
  carries on (8 more steps at most). Say "continue browser step" to see the next card if it pauses again.
- **Reading.** Main page, same-site frames and the accessibility tree (controls inside shadow DOM, chart and
  image names), after the page stops loading (3 s at most). Repeated buttons are told apart by their copy
  number, so the second "View" is the second "View".
- **Memory.** The model sees its last 6 steps. The same page state three times stops the run as "stuck".
- **Proof.** "Done" needs page text or data. A vision "done" without page data is shown as unverified.

## Saving real pages for tests (on your PC)

1. Open the page in Agent Chrome (signed in), e.g. your eStudent GPA page.
2. Run `python -m secretary portal-capture --name gpa --redact "Leung,Yan Ho,Bosco"`
   (add `--scramble-numbers` to change every digit too).
3. Repeat for `timetable`, `timeslots` or any page you want the agent to handle.
4. Run `python -m secretary portal-check` to see what the agent would see, then
   `python -m pytest tests/test_real_portal_pages.py -q`.

Pages go to `data/portal_pages/<name>/` (git-ignored) after redaction: scripts, comments, form values, URL query
strings, emails, HKID, student numbers, phone numbers, long numbers, tokens and the words you pass to
`--redact`. Capture only reads the tab; it never clicks or types. Look over `page.html` before sharing it.
