"""Generic portal reader (docs/PORTAL_READER_SPEC.md sections 5 and 6): any student site that has no platform
adapter (eStudent, library, hall, department portals).

Read only. Modules:
- capture.py: a page's HTML (every allowed frame) as plain text with tables kept as pipe rows, its links and
  menu items, its frames and whether it shows a password field. Pure code, no browser.
- links.py: the numbered safe link list (allowed hosts only, no sign-out / delete / submit / pay / settings,
  nothing inside a form, nothing visited). Pure code.
- readonly.py: ReadOnlyPage, the only browser handle the reader gets (goto on an allowed host, click a checked
  link, read frames, screenshot). It has no fill, type, select, check, upload, submit or evaluate, and its
  request guard aborts every non-GET request and every navigation off the site's hosts.
- chooser.py: which safe links to open next: the local model picks numbers from the list (anything else is
  dropped and counted as suspicious), or a keyword rule when no model is running.
- reader.py: GenericReader and collect_generic (the collector for kind="generic" sites).
- outlook_web.py: collect_outlook_web (kind="outlook": Outlook on the web, read requests only).
- teach.py: Teach mode: a route the student clicks once, saved as a recipe of safe steps and replayed by
  visible text and role.
"""
