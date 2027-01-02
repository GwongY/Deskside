# Portal agent: what it does by itself and what waits for you

Ask in chat ("check my GPA on eStudent", or paste an address) and the agent works in your signed-in Agent Chrome, on
the sites in Sites. It is the general agent loop (`secretary/agent_loop/`) with only its browser tools
(`agent_loop/site_goal.py`); site watches use it too. Each kind of step has a limit.

| Step | By itself (T0) | Waits for your card (T2) | Never (T3) |
| --- | --- | --- | --- |
| Links, tabs, menus, Next, Details, View | yes | if the label is risky | sign-in, sign-out |
| Search boxes, filter dropdowns | yes, if the page only reads (GET) | if the page sends a form (POST) | password, OTP, card, HKID fields |
| Buttons | read-only words (View, Search, Expand) | Submit, Register, Enrol, Accept, Swap, Add, Save, Send, Upload, Book, Apply | Confirm Registration, Pay, Drop, Withdraw, Delete, Checkout, Buy now, Place order |
| Vision (Fara1.5-4B, local) | points at something that is not in the page's list of controls | the element under the point is T2 | the element under the point is T3 |

How the limits are enforced:

- **Browser guard.** A route on the tab aborts every non-GET request and every move off your sites. A T0 step
  whose page tries to post a form comes back as an approval card. An approved step may post only to the site.
- **Real element, not the model's word.** A pointed click is judged by the element the browser finds under that
  point (`document.elementFromPoint`), so "Next" written by the model cannot hide a Submit button.
- **Exact call.** The card names the page, the step and the element. Before it runs, the page's snapshot hash
  and the element are checked again; a changed page is not pressed. Each card runs once and lasts 15 minutes.
- **Same tab.** The tab stays open at the paused step. After you approve, the agent does that one step and
  carries on (12 more steps or 75 seconds at most). A step you approved is never offered a second time for the same
  request, and the reply says what was pressed and what the page showed right after; when one thing was
  asked and nothing is left to press there, that reply comes at once, without the model. Say "continue browser step" to see the next card if it pauses again.
- **Reading.** Main page, same-site frames and the accessibility tree (controls inside shadow DOM, chart and
  image names), after the page stops loading (3 s at most). Repeated buttons are told apart by their copy
  number, so the second "View" is the second "View".
- **Limits.** One request: 20 steps or 3 minutes. A sign-in page ends the run at once and you get the sign-in card.
- **Proof.** Code reads GPA, class sections and tables from every page itself. An answer must point to a step that shows
  it; otherwise it is shown as not proven.
- **Without the AI running** a small keyword planner opens the best matching link, so plain reads still work.
- **Measured:** `eval/cu_school_site.py` (real browser, made-up pages, `[Simulated]`).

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
