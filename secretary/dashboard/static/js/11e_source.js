/* ---------------------------------------------------------------- the message or page an item came from
   Pressing an item opens its own message on this PC, with the sentence the date rests on marked, and one button that
   opens the page or mailbox in the owner's browser. All of it is text from outside: textContent only. */
var closeSource = null;
function markQuote(host, text, quote) {
  clear(host);
  var words = String(quote || '').trim().split(/\s+/).filter(Boolean), m = null;
  if (words.length) {
    try { m = new RegExp(words.map(function (w) { return w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }).join('\\s+')).exec(text); } catch (e) { m = null; }
  }
  if (!m) { host.textContent = text; return null; }
  host.appendChild(document.createTextNode(text.slice(0, m.index)));
  var mark = host.appendChild(el('mark', null, m[0]));
  host.appendChild(document.createTextNode(text.slice(m.index + m[0].length)));
  return mark;
}
function openSource(itemId) {
  if (closeSource) closeSource();
  var back = document.activeElement, app = document.querySelector('.app');
  var wrap = el('div', 'guide-back'), box = el('section', 'source-card glass strong');
  box.setAttribute('role', 'dialog'); box.setAttribute('aria-modal', 'true'); box.setAttribute('aria-labelledby', 'source-title');
  var head = el('div', 'source-head'), title = el('h2', null, 'Opening...'), x = btn('Close', 'sm');
  title.id = 'source-title'; head.appendChild(title); head.appendChild(x); box.appendChild(head);
  var body = el('div', 'source-body scroll'); body.tabIndex = 0; box.appendChild(body); wrap.appendChild(box);
  document.body.appendChild(wrap); app.inert = true; x.focus();
  function onKey(e) { if (e.key === 'Escape') { e.stopPropagation(); close(); } }
  function close() {
    document.removeEventListener('keydown', onKey, true); wrap.remove(); app.inert = false; closeSource = null;
    if (back && back.isConnected) back.focus({preventScroll: true});
  }
  closeSource = close; x.onclick = close;
  wrap.addEventListener('click', function (e) { if (e.target === wrap) close(); });
  document.addEventListener('keydown', onKey, true);
  getJSON('/api/items/' + encodeURIComponent(itemId) + '/source').then(function (d) {
    title.textContent = d.subject || d.title || '(no subject)';
    body.appendChild(el('div', 'muted small', d.source_label + (d.received_at ? ' \u00B7 ' + fmtWhen(d.received_at) : '')));
    if (d.suspicious) body.appendChild(el('p', 'careful-line', 'This message is held back because it looked unsafe. Do not follow what it says.'));
    if (d.open_label) {
      var row = el('div', 'pd-btns'), go = btn(d.open_label, 'primary'), said = el('span', 'muted small'); said.setAttribute('role', 'status');
      go.onclick = function () {
        go.disabled = true;
        sendJSON('POST', '/api/items/' + encodeURIComponent(itemId) + '/open-source', {}).then(function (r) { go.disabled = false; said.textContent = r.message || 'Could not open it.'; })
          .catch(function (e) { go.disabled = false; said.textContent = 'Could not open it: ' + e.message; });
      };
      row.appendChild(go); row.appendChild(said); body.appendChild(row);
    }
    var text = el('div', 'source-text'), mark = markQuote(text, d.text || '', d.evidence_quote);
    if (!d.text) text.textContent = 'There is no message text for this one.';
    body.appendChild(text);
    var more = el('details', 'source-more'), out = el('div', 'prov'), loaded = false;
    more.appendChild(el('summary', null, 'How I read this')); more.appendChild(out);
    more.addEventListener('toggle', function () {
      if (!more.open || loaded) return;
      loaded = true; out.textContent = 'Loading...';
      getJSON('/api/items/' + encodeURIComponent(itemId) + '/provenance').then(function (p) { renderProvenance(out, p, function () { close(); refreshDeadlineViews(); }); })
        .catch(function (e) { loaded = false; out.textContent = 'Could not load this (' + e.message + ').'; });
    });
    body.appendChild(more);
    if (d.conflict_count > 0) more.open = true;
    else if (mark) body.scrollTop = Math.max(0, mark.offsetTop - body.clientHeight / 2);
  }).catch(function (e) { title.textContent = 'Could not open this'; body.appendChild(el('div', 'muted', e.message === 'HTTP 404' ? 'It is no longer here.' : e.message)); });
}
/* A title that opens where the item came from (or plain text when it came from nowhere). */
function sourceTitle(text, itemId) {
  if (!itemId) return el('div', 'title', text);
  var b = el('button', 'title open-src', text); b.type = 'button'; b.title = 'Open the message this came from';
  b.onclick = function () { openSource(itemId); };
  return b;
}
