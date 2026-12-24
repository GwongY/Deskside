"""Teach mode (docs/PORTAL_READER_SPEC.md section 6): the owner shows the reader the way once.

Recording. The owner clicks through the site in the agent Chrome. A recorder notes, for each click, the
element's role, visible text, tag, type and whether it sat in a form, and the URL each frame then moved to
(framenavigated). It never fills, types or clicks anything itself, and while teaching every request that is
not GET is aborted (a form the owner tries to submit is stopped, and the step is refused).

Building the recipe (build_recipe, pure code). Each recorded step is kept only when it is a click on a link,
tab, menu item or tree item (or a plain navigation) that:
- did not type, submit, select, upload or POST anything, and was not inside a form or a submit button;
- does not match the danger list (sign out, delete, submit, pay, settings, ...), and its text is not an
  instruction to an AI;
- did not land on a sign-in page, and landed on https on a public host name.
Every other step is refused, and the owner is told which (by its number and the reason). A step that lands
on a host the site may not open yet adds that host to the card: saving such a recipe needs the same signed
approval card as adding hosts to a site.

Replay (replay_recipe). Each step is found again on the live page by its role and visible text through the
safe link list, so the same rules hold on every run. A missing element falls back to the URL saved for the
step. If that fails too, the recipe is broken: the site is marked "needs re-teaching" (the owner gets one DM)
and the generic reader reads the site from its start page instead.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

from secretary.collectors.cdp import host_matches, is_identity_host
from secretary.collectors.portal.capture import LINK_ROLES
from secretary.collectors.portal.links import _url_words, danger_hit, normalize_visit
from secretary.collectors.portal.readonly import ElementMissing, NavigationRefused, decide_request
from secretary.safety.allowlist import is_site_url_allowed, normalize_host
from secretary.safety.untrusted import detect_injection

RECIPE_VERSION = 1
MAX_STEPS = 20
MAX_EVENTS = 200
NAV_AFTER_CLICK_S = 8.0  # a navigation this soon after a click belongs to that click
_FORBIDDEN_KINDS = {"type", "fill", "input", "submit", "select", "check", "upload", "post", "key", "change"}


class RecipeError(ValueError):
    """A stored recipe that is not a valid recipe (it is then ignored, never run half-way)."""


@dataclass(frozen=True)
class TeachEvent:
    """One thing the recorder saw. kind: click | nav | type | submit | select | upload | post."""

    kind: str
    role: str = ""
    text: str = ""
    tag: str = ""
    type_attr: str = ""
    in_form: bool = False
    frame_url: str = ""
    url: str = ""  # nav: where the frame went; click: filled in by coalesce (url_after)
    t: float = 0.0


@dataclass(frozen=True)
class RecipeStep:
    role: str  # "" = a plain navigation (go to url_after)
    text: str
    frame: str  # the path of the frame the element was in ("" = the main frame)
    url_after: str
    keep: bool = True


@dataclass
class RecipeDraft:
    steps: list[RecipeStep] = field(default_factory=list)
    refused: list[dict[str, Any]] = field(default_factory=list)  # {"step": n, "reason": "...", "label": "..."}
    new_hosts: list[str] = field(default_factory=list)
    start_url: str = ""

    def recipe(self, *, now: datetime) -> dict[str, Any]:
        return {"version": RECIPE_VERSION, "start_url": self.start_url,
                "steps": [asdict(s) for s in self.steps], "created_at": now.isoformat()}


def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def coalesce(raw: Iterable[TeachEvent], *, start_url: str = "") -> list[TeachEvent]:
    """Pair each click with the navigation it caused (the first main-frame or child-frame navigation within
    NAV_AFTER_CLICK_S, before the next click). A main-frame navigation no click explains (the owner typed an
    address) stays as its own step; a frame that loads by itself and the start page itself are not steps."""
    start = normalize_visit(start_url) if start_url else ""
    out: list[TeachEvent] = []
    pending: int | None = None
    for ev in list(raw)[:MAX_EVENTS]:
        if ev.kind == "click":
            out.append(ev)
            pending = len(out) - 1
            continue
        if ev.kind == "nav":
            if not ev.url or ev.url.startswith("about:"):
                continue
            if pending is not None and ev.t - out[pending].t <= NAV_AFTER_CLICK_S and not out[pending].url:
                c = out[pending]
                out[pending] = TeachEvent(kind="click", role=c.role, text=c.text, tag=c.tag, type_attr=c.type_attr,
                                          in_form=c.in_form, frame_url=c.frame_url, url=ev.url, t=c.t)
                pending = None
                continue
            if ev.frame_url:
                continue  # a frame loading by itself (a frameset's menu, an embed): not a step of its own
            if normalize_visit(ev.url) == start or (out and out[-1].kind == "nav"
                                                     and normalize_visit(out[-1].url) == normalize_visit(ev.url)):
                continue
            out.append(ev)
            pending = None
            continue
        out.append(ev)  # type / submit / select / upload / post: kept so they can be refused by number
        pending = None
    return out


def _signin(url: str, signin_hosts: Iterable[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return bool(host) and (is_identity_host(host) or any(host_matches(host, h) for h in signin_hosts if h)
                           or any(p in urlsplit(url).path.lower() for p in ("/login", "/signin", "/sso/")))


def build_recipe(events: Iterable[TeachEvent], *, start_url: str, allowed_hosts: Iterable[str],
                 signin_hosts: Iterable[str] = (), extra_danger: Iterable[str] = (),
                 keep: Iterable[int] | None = None) -> RecipeDraft:
    """The recipe the recorded events make, with every refused step and every new host named.
    `keep`: the step numbers (1-based, in the recorded order) whose pages are read; None = all."""
    allowed = tuple(allowed_hosts)
    keep_set = None if keep is None else {int(k) for k in keep}
    draft = RecipeDraft(start_url=start_url)
    seq = coalesce(events, start_url=start_url)
    for n, ev in enumerate(seq, start=1):
        label = (ev.text or urlsplit(ev.url).path or ev.kind)[:60]

        def refuse(reason: str) -> None:
            draft.refused.append({"step": n, "reason": reason, "label": label})

        if ev.kind in _FORBIDDEN_KINDS:
            refuse("typed or submitted something")
            continue
        if ev.kind not in ("click", "nav"):
            refuse("not a click")
            continue
        if ev.kind == "click":
            role = (ev.role or "").lower()
            if ev.in_form:
                refuse("inside a form")
                continue
            if (ev.type_attr or "").lower() in ("submit", "reset", "image", "file", "password"):
                refuse("a submit button")
                continue
            if ev.tag in ("button", "input", "select", "textarea") or role not in LINK_ROLES:
                refuse("not a link or menu item")
                continue
            if not _fold(ev.text):
                refuse("no visible text")
                continue
            if detect_injection(ev.text):
                refuse("its text reads like an instruction")
                continue
        if danger_hit(ev.text, _url_words(ev.url), extra=extra_danger):
            refuse("a risky link (sign out, delete, submit, pay, settings ...)")
            continue
        url = ev.url or ""
        if url:
            if _signin(url, signin_hosts):
                refuse("it went to a sign-in page")
                continue
            parts = urlsplit(url)
            if parts.scheme != "https":
                refuse("not an https page")
                continue
            if not is_site_url_allowed(url, allowed):
                try:
                    host = normalize_host(parts.hostname or "")
                except ValueError:
                    refuse("not a public host name")
                    continue
                if parts.port not in (None, 443) or parts.username or parts.password:
                    refuse("not a plain https address")
                    continue
                if host not in draft.new_hosts:
                    draft.new_hosts.append(host)
        elif ev.kind == "nav":
            continue
        if len(draft.steps) >= MAX_STEPS:
            refuse(f"more than {MAX_STEPS} steps")
            continue
        frame_path = urlsplit(ev.frame_url).path if ev.frame_url else ""
        draft.steps.append(RecipeStep(role=(ev.role or "").lower() if ev.kind == "click" else "",
                                      text=" ".join((ev.text or "").split())[:80] if ev.kind == "click" else "",
                                      frame=frame_path[:200], url_after=url[:500],
                                      keep=keep_set is None or n in keep_set))
    return draft


def parse_recipe(raw: str | dict | None, *, allowed_hosts: Iterable[str]) -> dict[str, Any] | None:
    """A stored recipe, checked again before any run: every step's URL must be https on an allowed host and
    no step may match the danger list. None when there is no recipe; RecipeError when it is not valid."""
    if raw in (None, "", {}):
        return None
    try:
        data = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError) as e:
        raise RecipeError("not JSON") from e
    if not isinstance(data, dict) or data.get("version") != RECIPE_VERSION or not isinstance(data.get("steps"), list):
        raise RecipeError("not a recipe")
    allowed = tuple(allowed_hosts)
    steps = []
    for s in data["steps"][:MAX_STEPS]:
        if not isinstance(s, dict):
            raise RecipeError("bad step")
        step = RecipeStep(role=str(s.get("role", ""))[:20], text=str(s.get("text", ""))[:80],
                          frame=str(s.get("frame", ""))[:200], url_after=str(s.get("url_after", ""))[:500],
                          keep=bool(s.get("keep", True)))
        if step.role and step.role not in LINK_ROLES:
            raise RecipeError("bad role")
        if step.url_after and not is_site_url_allowed(step.url_after, allowed):
            raise RecipeError("a step leaves the site's hosts")
        if not step.role and not step.url_after:
            raise RecipeError("empty step")
        if danger_hit(step.text, _url_words(step.url_after)):
            raise RecipeError("a risky step")
        steps.append(asdict(step))
    return {"version": RECIPE_VERSION, "start_url": str(data.get("start_url", ""))[:500], "steps": steps,
            "created_at": str(data.get("created_at", ""))[:40]}


REPAIR_MIN_SIMILARITY = 0.72  # how close a renamed link's label must be to the taught one
REPAIR_MARGIN = 0.08          # and how clearly it must beat the next closest label


@dataclass(frozen=True)
class StepRepair:
    """One taught step that no longer matched the site, and the safe link found in its place."""

    index: int  # 0-based step number in the recipe
    before: dict[str, Any]
    after: dict[str, Any]
    reason: str


def record_observation(
    url: str,
    content: str,
    extracted_count: int = 0,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build verifiable replay evidence (NVIDIA Control #5: evidence-gated completion)."""
    ts = (now or datetime.now()).isoformat()
    digest = hashlib.sha256((content or "").encode("utf-8")).hexdigest()
    return {
        "url": str(url or "")[:500],
        "content_sha256": digest,
        "content_chars": len((content or "").strip()),
        "extracted_count": max(0, int(extracted_count)),
        "observed_at": ts,
    }


def has_valid_evidence(evidence: dict[str, Any] | None) -> bool:
    """True iff an observation record carries a non-empty URL, timestamp, and 64-hex SHA-256."""
    if not isinstance(evidence, dict):
        return False
    url = str(evidence.get("url") or "").strip()
    digest = str(evidence.get("content_sha256") or "").strip()
    observed_at = str(evidence.get("observed_at") or "").strip()
    count = evidence.get("extracted_count")
    if not url or not observed_at or len(digest) != 64:
        return False
    if not all(ch in "0123456789abcdef" for ch in digest.lower()):
        return False
    if not (isinstance(count, int) and not isinstance(count, bool) and count >= 0):
        return False
    # A hash of an empty page proves nothing: the page must have shown text or extracted rows.
    chars = evidence.get("content_chars")
    if chars is not None:
        if not isinstance(chars, int) or isinstance(chars, bool) or chars < 0:
            return False
        if chars == 0 and count == 0:
            return False
    return True


@dataclass
class ReplayResult:
    ok: bool
    repairs: list[StepRepair] = field(default_factory=list)
    broken_at: int | None = None  # 0-based step that could not be done, when ok is False
    evidence: list[dict[str, Any]] = field(default_factory=list)

    def repaired_recipe(self, recipe: dict[str, Any]) -> dict[str, Any] | None:
        """The recipe with every repaired step swapped in, or None when nothing was repaired."""
        if not self.ok or not self.repairs:
            return None
        steps = [dict(s) for s in recipe.get("steps") or []]
        for r in self.repairs:
            steps[r.index] = dict(r.after)
        return {"version": RECIPE_VERSION, "start_url": recipe.get("start_url", ""), "steps": steps,
                "created_at": recipe.get("created_at", "")}


def find_replacement(candidates: Iterable[Any], step: RecipeStep) -> tuple[Any, str] | None:
    """A safe link on the current page that is very likely the taught step after a layout change. Code only,
    no model, and only from the safe link list (danger words, other hosts and sign-in pages are already out).
    Rules, in order: the same address under a new label; the same label on another kind of element; a label
    that is close to the taught one and clearly closer than any other. Anything less certain is not a repair."""
    links = [c for c in candidates if getattr(c, "role", "") in LINK_ROLES and _fold(getattr(c, "text", ""))
             and not detect_injection(c.text)]
    if step.url_after:
        want_url = normalize_visit(step.url_after)
        same_url = [c for c in links if c.url and normalize_visit(c.url) == want_url]
        if len(same_url) == 1:
            return same_url[0], "its label changed"
    want = _fold(step.text)
    if not want:
        return None
    same_text = [c for c in links if _fold(c.text) == want]
    if len(same_text) == 1 and same_text[0].role != step.role:
        return same_text[0], "it became a different kind of link"
    scored = sorted(((SequenceMatcher(None, want, _fold(c.text)).ratio(), i) for i, c in enumerate(links)),
                    reverse=True)
    if not scored or scored[0][0] < REPAIR_MIN_SIMILARITY:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < REPAIR_MARGIN:
        return None
    return links[scored[0][1]], "its label changed"


def _step_after(c: Any, url_after: str, keep: bool) -> dict[str, Any]:
    return asdict(RecipeStep(role=c.role, text=" ".join(c.text.split())[:80],
                             frame=(urlsplit(c.frame_url).path if c.frame_url else "")[:200],
                             url_after=(url_after or "")[:500], keep=keep))


def replay_with_repair(session, recipe: dict[str, Any], *, repair: bool = True) -> ReplayResult:
    """Replay a parsed recipe in a reader.PortalSession, repairing steps the site moved when it is sure.

    Per step: the taught element (role + visible text); else, with repair on, a replacement from
    find_replacement; else the address saved for the step. A step opened by its saved address whose link was
    merely renamed is also recorded as a repair, so the stored label stays current. Nothing here is saved:
    the caller stages the repaired recipe for the owner's approval. RunLimit and SessionExpired propagate."""
    result = ReplayResult(ok=True)
    for i, s in enumerate(recipe.get("steps") or []):
        step = RecipeStep(**{k: s.get(k, "" if k != "keep" else True) for k in RecipeStep.__dataclass_fields__})
        session.keep_next = bool(step.keep)
        done = False
        candidates = list(session.safe_list().candidates) if step.role and step.text else []
        if step.role and step.text:
            want = _fold(step.text)
            matches = [c for c in candidates if _fold(c.text) == want and c.role == step.role]
            if len(matches) > 1 and step.frame:
                narrowed = [c for c in matches if urlsplit(c.frame_url).path == step.frame]
                matches = narrowed or matches
            if matches:
                try:
                    session.open_candidate(matches[0], session.page.url())
                    done = True
                except (ElementMissing, NavigationRefused):
                    session.report.count("recipe_click_failed")
        if not done and step.url_after:
            try:
                session.open_url(step.url_after)
                session.report.count("recipe_url_fallback")
                done = True
            except NavigationRefused:
                done = False
            if done and repair and candidates:
                found = find_replacement(candidates, step)
                if found and found[0].url and normalize_visit(found[0].url) == normalize_visit(step.url_after):
                    result.repairs.append(StepRepair(i, asdict(step), _step_after(found[0], step.url_after, step.keep),
                                                     found[1]))
        if not done and repair and candidates:
            found = find_replacement(candidates, step)
            if found is not None:
                c, why = found
                try:
                    session.open_candidate(c, session.page.url())
                    done = True
                    session.report.count("recipe_step_repaired")
                    result.repairs.append(StepRepair(i, asdict(step), _step_after(c, c.url or session.page.url(),
                                                                                  step.keep), why))
                except (ElementMissing, NavigationRefused):
                    done = False
        if not done:
            result.ok = False
            result.broken_at = i
            return result
        cur_text = "\n".join(getattr(c, "text", "") for c in (getattr(session, "current", None) or ()))
        ev = record_observation(session.page.url(), cur_text, extracted_count=len(getattr(session, "current", None) or ()))
        if has_valid_evidence(ev):
            result.evidence.append(ev)
    return result


def replay_recipe(session, recipe: dict[str, Any]) -> bool:
    """Replay a parsed recipe in a reader.PortalSession, with no repair. True when every step worked. RunLimit
    and SessionExpired propagate; a step that cannot be found or opened makes it return False."""
    return replay_with_repair(session, recipe, repair=False).ok


# ---------------------------------------------------------------- live recording (agent Chrome)

_RECORD_JS = """
(() => {
  if (window.__secretaryTeachOn) return;
  window.__secretaryTeachOn = true;
  const roleOf = (el) => (el.getAttribute('role') || (el.tagName === 'A' && el.hasAttribute('href') ? 'link' : '')).toLowerCase();
  const pick = (el) => {
    for (let e = el; e && e !== document.body; e = e.parentElement) {
      const r = roleOf(e);
      if (['link','tab','menuitem','treeitem','button'].includes(r) || ['BUTTON','INPUT','SELECT','TEXTAREA'].includes(e.tagName)) return e;
    }
    return el;
  };
  const send = (kind, el) => {
    try {
      const e = pick(el);
      window.__secretaryTeach({kind, role: roleOf(e), tag: e.tagName.toLowerCase(),
        type: (e.getAttribute('type') || '').toLowerCase(), inForm: !!e.closest('form'),
        text: (e.innerText || e.getAttribute('aria-label') || e.getAttribute('title') || '').trim().slice(0, 120)});
    } catch (err) {}
  };
  document.addEventListener('click', (ev) => send('click', ev.target), true);
  document.addEventListener('input', (ev) => send('type', ev.target), true);
  document.addEventListener('change', (ev) => send(ev.target && ev.target.type === 'file' ? 'upload' : 'select', ev.target), true);
  document.addEventListener('submit', (ev) => send('submit', ev.target), true);
})();
"""


class LiveRecorder:
    """Records the owner's clicks in a new tab of the agent Chrome (CDP), in its own thread.

    It only listens: the page script reports which element was clicked (role, text, tag, type, in a form)
    and never any value typed; framenavigated gives the URL each frame moved to; a route aborts every
    request that is not GET and every navigation off the allowed and new https hosts is only recorded.
    Not covered by the offline tests (it needs a live Chrome); the pure parts above are."""

    def __init__(self, cdp_url: str, start_url: str, allowed_hosts: Iterable[str],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cdp_url, self.start_url, self.allowed = cdp_url, start_url, tuple(allowed_hosts)
        self.clock = clock
        self._events: list[TeachEvent] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self.error: str | None = None
        self._thread = threading.Thread(target=self._run, name="teach-recorder", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(timeout=20)
        if self.error:
            raise RuntimeError(self.error)

    def _add(self, ev: TeachEvent) -> None:
        with self._lock:
            if len(self._events) < MAX_EVENTS:
                self._events.append(ev)

    def events(self) -> list[TeachEvent]:
        with self._lock:
            return list(self._events)

    def stop(self) -> list[TeachEvent]:
        self._stop.set()
        self._thread.join(timeout=10)
        return self.events()

    def _run(self) -> None:  # pragma: no cover - needs a live Chrome
        from secretary.collectors.cdp import connect_cdp, connection_limit

        try:
            with connection_limit(None), connect_cdp(self.cdp_url) as browser:  # the owner is clicking in it
                ctx = browser.contexts[0] if browser.contexts else browser.new_context()
                page = ctx.new_page()

                def on_route(route, request):
                    nav = request.is_navigation_request()
                    verdict = decide_request(request.method, request.url, is_navigation=False,
                                             allowed_hosts=self.allowed)
                    if verdict == "abort":
                        self._add(TeachEvent(kind="post", url=request.url if nav else "", t=self.clock()))
                        route.abort()
                        return
                    route.continue_()

                page.route("**/*", on_route)

                def on_report(source, data):
                    frame = getattr(source, "frame", None)
                    self._add(TeachEvent(kind=str(data.get("kind", ""))[:10], role=str(data.get("role", ""))[:20],
                                         text=str(data.get("text", ""))[:120], tag=str(data.get("tag", ""))[:20],
                                         type_attr=str(data.get("type", ""))[:20], in_form=bool(data.get("inForm")),
                                         frame_url="" if frame is None or frame == page.main_frame else frame.url,
                                         t=self.clock()))

                page.expose_binding("__secretaryTeach", on_report)
                page.add_init_script(_RECORD_JS)
                page.on("framenavigated", lambda fr: self._add(TeachEvent(
                    kind="nav", url=fr.url, frame_url="" if fr == page.main_frame else fr.url, t=self.clock())))
                page.goto(self.start_url, wait_until="domcontentloaded", timeout=30_000)
                self._ready.set()
                while not self._stop.is_set():
                    page.wait_for_timeout(250)
                try:
                    page.close()
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            self.error = f"teach recorder: {type(e).__name__}"
            self._ready.set()


# Running teach sessions, one per (database, site). Tests replace RECORDER_FACTORY with a fake.
RECORDER_FACTORY: Callable[..., Any] = LiveRecorder
_SESSIONS: dict[tuple[str, int], Any] = {}
_FINISHED: dict[tuple[str, int], list[TeachEvent]] = {}  # stopped recordings waiting for the owner's save
_SESSIONS_LOCK = threading.Lock()


def start_teaching(db_key: str, site, *, cdp_url: str) -> Any:
    with _SESSIONS_LOCK:
        key = (str(db_key), int(site.id))
        old = _SESSIONS.pop(key, None)
        _FINISHED.pop(key, None)
    if old is not None:
        try:
            old.stop()
        except Exception:  # noqa: BLE001
            pass
    rec = RECORDER_FACTORY(cdp_url, site.start_url, site.allowed_hosts)
    rec.start()
    with _SESSIONS_LOCK:
        _SESSIONS[key] = rec
    return rec


def teaching(db_key: str, site_id: int) -> Any | None:
    with _SESSIONS_LOCK:
        return _SESSIONS.get((str(db_key), int(site_id)))


def stop_teaching(db_key: str, site_id: int) -> list[TeachEvent] | None:
    with _SESSIONS_LOCK:
        rec = _SESSIONS.pop((str(db_key), int(site_id)), None)
    if rec is None:
        return None
    return rec.stop()


def finish_teaching(db_key: str, site_id: int) -> list[TeachEvent] | None:
    """Stop recording (once) and keep the events until they are saved or dropped. Asking again returns the
    same events, so the card can be built, checked and shown from one recording."""
    key = (str(db_key), int(site_id))
    events = stop_teaching(db_key, site_id)
    with _SESSIONS_LOCK:
        if events is not None:
            _FINISHED[key] = list(events)
        return list(_FINISHED[key]) if key in _FINISHED else None


def drop_finished(db_key: str, site_id: int) -> None:
    with _SESSIONS_LOCK:
        _FINISHED.pop((str(db_key), int(site_id)), None)
