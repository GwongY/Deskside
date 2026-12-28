/* ---------------------------------------------------------------- item tools: skip, edit, note
   One quiet "Edit or skip" button under each found item on Home and Schedule. Notes are the owner's own words, titles and
   reasons come from mail or from the AI: textContent only. An open form is kept while the page refreshes itself. */
var openTools = {id: null, node: null};
function toolsBusy() { return !!(openTools.node && openTools.node.isConnected); }
function itemNote(rec) {
  var out = [];
  if (rec.note) out.push(el('div', 'item-note', rec.note));
  var n = (rec.also_in || []).length;
  if (n) out.push(el('div', 'srcline muted small', 'Also in ' + plural(n, 'other message', 'other messages')));
  return out;
}
function saidWithUndo(host, text, undoIds) {
  clear(host); host.appendChild(el('span', null, text + ' '));
  var ids = (undoIds || []).filter(Boolean);
  if (!ids.length) return;
  var u = el('button', 'srcbtn', 'Undo'); u.type = 'button';
  u.onclick = function () {
    u.disabled = true;
    ids.reduce(function (p, id) { return p.then(function () { return sendJSON('POST', '/api/timeline/undo/' + encodeURIComponent(id), {confirm: true}); }); }, Promise.resolve())
      .then(function (r) { if (r && r.httpOk && r.ok !== false) refreshDeadlineViews(); else host.textContent = (r && r.message) || 'Could not undo it.'; });
  };
  host.appendChild(u);
}
function itemTools(rec) {
  var id = rec && (rec.item_id || rec.id);
  if (!id) return [];
  var when = rec.start || rec.due_at, out = itemNote(rec);
  var line = el('div', 'item-tools'), b = el('button', 'srcbtn', 'Edit or skip'), box = el('div');
  b.type = 'button'; b.setAttribute('aria-expanded', 'false'); b.setAttribute('aria-label', 'Edit or skip: ' + (rec.title || 'this item'));
  line.appendChild(b); line.appendChild(box);
  function post(path, body, done) {
    return sendJSON('POST', '/api/items/' + encodeURIComponent(id) + '/' + path, body).then(function (r) {
      if (!r.httpOk) { done(r.message || 'Not done.'); return; }
      var row = line.closest('.row') || line; openTools = {id: null, node: null};
      clear(row); row.classList.add('item-said'); var said = el('div', 'item-said-text'); said.setAttribute('role', 'status'); row.appendChild(said);
      saidWithUndo(said, r.message, r.undo_ids || [r.undo_id]); setTimeout(refreshDeadlineViews, 6000);
    }).catch(function (e) { done('Could not do that: ' + e.message); });
  }
  function form() {
    var f = el('form', 'item-form'), msg = el('div', 'muted small'); msg.setAttribute('role', 'status'); f.autocomplete = 'off';
    function field(label, node) { var l = el('label', null, label); l.appendChild(node); f.appendChild(l); return node; }
    var t = field('Title', el('input', 'field')); t.type = 'text'; t.maxLength = 120; t.value = rec.title || '';
    var d = field('Date', el('input', 'field')), h = field('Time (empty if none)', el('input', 'field')); d.type = 'date'; h.type = 'time';
    if (when) {
      var at = new Date(when);
      d.value = at.toLocaleDateString('en-CA', {timeZone: HKT}); if (!noTime(rec) && rec.time_known !== 0) h.value = at.toLocaleTimeString('en-GB', {timeZone: HKT, hour: '2-digit', minute: '2-digit'});
    }
    var was = d.value + ' ' + h.value;
    var n = field('Your note', el('textarea', 'field')); n.maxLength = 500; n.rows = 2; n.value = rec.note || '';
    var row = el('div', 'pd-btns'), save = btn('Save', 'primary'), no = btn('Skip this'), x = btn('Close');
    save.type = 'submit'; [save, no, x].forEach(function (k) { row.appendChild(k); }); f.appendChild(row); f.appendChild(msg);
    function fail(text) { msg.textContent = text; save.disabled = no.disabled = false; }
    f.onsubmit = function (e) {
      e.preventDefault(); save.disabled = no.disabled = true;
      var body = {note: n.value};
      if (t.value.trim() !== (rec.title || '')) body.title = t.value.trim();
      if (d.value && d.value + ' ' + h.value !== was) { body.date = d.value; body.time = h.value; }
      post('edit', body, fail);
    };
    no.onclick = function () { save.disabled = no.disabled = true; post('skip', {confirm: true}, fail); };
    x.onclick = function () { clear(box); openTools = {id: null, node: null}; b.setAttribute('aria-expanded', 'false'); b.focus(); };
    return f;
  }
  b.onclick = function () {
    if (box.firstChild) { box.querySelector('.pd-btns').lastChild.click(); return; }
    box.appendChild(form()); b.setAttribute('aria-expanded', 'true'); openTools = {id: id, node: box};
    box.querySelector('textarea').focus();
  };
  out.push(line);
  return out;
}
/* What the AI thinks is not meant for the owner: folded, never deleted. */
function drawNotForYou(host, list) {
  if (!list || !list.length) return;
  var d = el('details', 'not-for-you'); d.appendChild(el('summary', null, 'Probably not for you (' + list.length + ')'));
  list.forEach(function (r) {
    var row = el('div', 'nfy-row'), text = el('div');
    text.appendChild(sourceTitle(r.title, r.item_id));
    text.appendChild(el('div', 'muted small', (r.due_at ? fmtDay(r.due_at) + ' \u00B7 ' : '') + (r.why || '')));
    var keep = btn('It is for me', 'sm');
    keep.onclick = function () {
      keep.disabled = true;
      sendJSON('POST', '/api/items/' + encodeURIComponent(r.item_id) + '/for-me', {confirm: true}).then(function (x) {
        if (!x.httpOk) { keep.disabled = false; text.appendChild(el('div', 'muted small', x.message || 'Not done.')); return; }
        refreshDeadlineViews();
      });
    };
    row.appendChild(text); row.appendChild(keep); d.appendChild(row);
  });
  host.appendChild(d);
}
