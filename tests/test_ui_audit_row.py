"""The Privacy page shows the real state of the audit chain, in both languages.

The page's own translation and telemetry code runs in node on a small DOM built from page_html().
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from html.parser import HTMLParser

import pytest

from secretary.dashboard.page import page_html

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

# Just enough DOM for applyStaticI18n and onTelemetry. An unknown selector throws, so nothing is skipped in silence.
MINI_DOM = r"""
function Text(s) { this.nodeType = 3; this.nodeValue = s; this.parentNode = null; }
Object.defineProperty(Text.prototype, 'textContent', {get() { return this.nodeValue; }, set(v) { this.nodeValue = String(v); }});
function Element(tag, attrs, kids) {
  this.nodeType = 1; this.tag = tag; this.attrs = attrs; this.parentNode = null; this.style = {}; this.dataset = {};
  this.childNodes = kids; kids.forEach(k => { k.parentNode = this; });
  for (const k in attrs) if (k.startsWith('data-')) this.dataset[k.slice(5).replace(/-(.)/g, (_, c) => c.toUpperCase())] = attrs[k];
  const el = this;
  this.classList = {
    add(c) { if (!this.contains(c)) el.className = (el.className + ' ' + c).trim(); },
    remove(c) { el.className = el.className.split(/\s+/).filter(x => x !== c).join(' '); },
    contains(c) { return el.className.split(/\s+/).includes(c); }};
}
Element.prototype = {
  get id() { return this.attrs.id || ''; },
  get className() { return this.attrs.class || ''; }, set className(v) { this.attrs.class = v; },
  get children() { return this.childNodes.filter(n => n.nodeType === 1); },
  get firstElementChild() { return this.children[0] || null; },
  get childElementCount() { return this.children.length; },
  get textContent() { return this.childNodes.map(n => n.textContent).join(''); },
  set textContent(v) { const t = new Text(String(v)); t.parentNode = this; this.childNodes = [t]; },
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
  setAttribute(k, v) { this.attrs[k] = String(v); }
};
function build(n) { return typeof n === 'string' ? new Text(n) : new Element(n[0], n[1], n[2].map(build)); }
function walk(n, out) { n.children.forEach(c => { out.push(c); walk(c, out); }); return out; }
function simple(n, s) {
  const m = /^([a-z][a-z0-9]*)?((?:[#.][\w-]+)*)(?::(first-child|last-of-type|nth-child\((\d+)\)))?$/.exec(s);
  if (!m) throw new Error('selector not supported by the test DOM: ' + s);
  if (m[1] && n.tag !== m[1]) return false;
  for (const p of m[2].match(/[#.][\w-]+/g) || []) if (p[0] === '#' ? n.id !== p.slice(1) : !n.classList.contains(p.slice(1))) return false;
  const sib = n.parentNode.children;
  if (m[3] === 'first-child') return sib[0] === n;
  if (m[3] === 'last-of-type') return sib.filter(x => x.tag === n.tag).pop() === n;
  return !m[4] || sib[m[4] - 1] === n;
}
function matches(n, parts) {
  if (!n.parentNode || !simple(n, parts[parts.length - 1])) return false;
  let rest = parts.slice(0, -1); if (!rest.length) return true;
  if (rest[rest.length - 1] === '>') return matches(n.parentNode, rest.slice(0, -1));
  for (let p = n.parentNode; p; p = p.parentNode) if (matches(p, rest)) return true;
  return false;
}
const top_ = new Element('#document', {}, [build(TREE)]);
const $$ = s => walk(top_, []).filter(n => matches(n, s.trim().split(/\s+/)));
const $ = id => walk(top_, []).find(n => n.id === id) || null;
const document = {querySelector: s => $$(s)[0] || null};
const root = {}, store = {}, storeGet = k => store[k], storeSet = (k, v) => { store[k] = v; };
const S = {view: 'privacy'}, reduce = true, updateEnergy = () => {}, setQuarantineCount = () => {}, labels = [];
const addEventListener = () => {};
const setDataLabel = l => labels.push(l);
const telemetry = (entries, ok) => ({type: 'telemetry', data_label: 'simulated', counters: {}, status: {},
  audit: {entries: entries, chain_valid: ok, head_short: 'abc123', head: 'abc123def'}});
const row = () => ({text: $$('#v-privacy .audit > span:first-child')[0].textContent, tag: $('a-tag').textContent,
  cls: $('a-tag').className, hash: $('a-hash').textContent, labels: labels.length});
"""


class _Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.top: list = ["top", {}, []]
        self.open = [self.top]

    def handle_starttag(self, tag, attrs):
        node = [tag, {k: v or "" for k, v in attrs}, []]
        self.open[-1][2].append(node)
        if tag not in VOID:
            self.open.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.open) - 1, 0, -1):
            if self.open[i][0] == tag:
                del self.open[i:]
                return

    def handle_data(self, data):
        self.open[-1][2].append(data)


def _run(steps: str):
    html = page_html()
    page, js = html.split("<script>", 1)
    tree = _Tree()
    tree.feed(page[page.index("<body"):])
    i18n = js[js.index("var uiLang = "):js.index("function initUiLang()")]
    trust = js[js.index("var counted = false"):js.index("function stageState(")]
    code = "\n".join([f"const TREE = {json.dumps(tree.top[2][0])};", MINI_DOM, i18n, trust, steps])
    done = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout)


@pytest.mark.parametrize("lang, words, valid, broken", [
    ("en", "Activity record, 34 entries", "Valid", "Broken"),
    ("zh-HK", "活動記錄，34 項", "有效", "已損壞"),
])
def test_audit_row_shows_the_real_count_and_a_broken_chain(lang, words, valid, broken):
    good, bad = _run(f"""
setUiLang('{lang}');
onTelemetry(telemetry(34, true)); const good = row();
onTelemetry(telemetry(34, false)); console.log(JSON.stringify([good, row()]));""")
    assert re.sub(r"\s+", " ", good["text"]).replace("， ", "，") == words
    assert (good["tag"], good["cls"]) == (valid, "tag ok")
    assert (bad["tag"], bad["cls"]) == (broken, "tag danger")
    assert bad["hash"] == "abc123…" and bad["labels"] == 2, "the lines after the counter must run too"


def test_changing_the_language_keeps_the_count_and_the_broken_tag():
    zh, en = _run("""
applyStaticI18n(); onTelemetry(telemetry(34, false));
setUiLang('zh-HK'); const zh = row();
setUiLang('en'); console.log(JSON.stringify([zh, row()]));""")
    assert "34" in zh["text"] and zh["tag"] == "已損壞" and zh["cls"] == "tag danger"
    assert en["text"] == "Activity record, 34 entries" and en["tag"] == "Broken" and en["cls"] == "tag danger"


def test_the_tag_does_not_say_valid_before_the_chain_was_checked():
    tags = _run("""
applyStaticI18n(); const en = row().tag; setUiLang('zh-HK'); console.log(JSON.stringify([en, row().tag]));""")
    assert tags == ["-", "-"]


def test_translating_the_page_removes_no_element():
    """Every helper call, not only this row: words are replaced, elements (and their ids) stay."""
    lost = _run("""
const before = walk(top_, []);
['en', 'zh-HK', 'en'].forEach(setUiLang);
const now = new Set(walk(top_, []));
console.log(JSON.stringify(before.filter(n => !now.has(n)).map(n => n.tag + '#' + n.id)));""")
    assert lost == []
