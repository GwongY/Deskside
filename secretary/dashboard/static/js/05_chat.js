/* ---------------------------------------------------------------- chat (AG-UI stream) */
var log = $('chat-log'), form = $('chat-form'), input = $('chat-input'), sendBtn = $('chat-send');
var threadId = 'thread_' + Math.random().toString(36).slice(2, 10);
function add(node) {
  var hello = $('chat-hello'); if (hello) hello.remove();
  log.appendChild(node); log.scrollTop = log.scrollHeight; return node;
}
/* AI replies arrive as plain text, often with light markdown (**bold**, "- " bullets, "1. " steps, "# " headings).
   Shown raw, the stars and dashes made replies hard to read. rich() rebuilds them as paragraphs and lists
   using only createElement + textContent: the model's text never becomes HTML. */
function richInline(parent, text) {
  var re = /\*\*([^*\n]+?)\*\*|__([^_\n]+?)__|`([^`\n]+?)`/g, last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
    parent.appendChild(el(m[3] !== undefined ? 'code' : 'strong', null, m[1] || m[2] || m[3]));
    last = re.lastIndex;
  }
  if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
}
function rich(node, text) {
  clear(node);
  var lines = String(text || '').replace(/\r\n?/g, '\n').split('\n'), para = null, lst = null;
  function endPara() { para = null; }
  function endList() { lst = null; }
  lines.forEach(function (raw) {
    var line = raw.replace(/\s+$/, ''), m;
    if (!line.trim()) { endPara(); endList(); return; }
    if ((m = /^\s*(?:[-*\u2022\u00b7]|\d{1,3}[.)])\s+(.*)$/.exec(line))) {
      var ordered = /^\s*\d/.test(line), tag = ordered ? 'ol' : 'ul';
      if (!lst || lst.tagName.toLowerCase() !== tag) {
        lst = node.appendChild(el(tag));
        if (ordered) { var n = parseInt(line, 10); if (n > 1) lst.start = n; }
      }
      endPara(); richInline(lst.appendChild(el('li')), m[1]); return;
    }
    if ((m = /^\s*#{1,4}\s+(.*)$/.exec(line))) { endPara(); endList(); richInline(node.appendChild(el('p', 'rh')), m[1]); return; }
    if (lst && /^\s{2,}\S/.test(raw)) { var li = lst.lastChild; li.appendChild(el('br')); richInline(li, line.trim()); return; }  // a wrapped list line
    endList();
    if (para) para.appendChild(el('br')); else para = node.appendChild(el('p'));
    richInline(para, line);
  });
}
function card(title) { var c = el('div', 'card seq'); if (title) c.appendChild(el('h3', null, title)); return c; }
function list(parent, rows, line) {
  if (!rows || !rows.length) { parent.appendChild(el('div', 'muted', 'Nothing to show.')); return; }
  var w = el('div', 'items'); rows.forEach(function (r) { w.appendChild(line(r)); }); parent.appendChild(w);
}
function item(main, side, quote) {
  var row = el('div', 'item'); row.appendChild(el('span', null, main));
  row.appendChild(el('span', 'num muted', side || ''));
  if (quote) row.appendChild(el('span', 'q', '“' + quote + '”'));
  return row;
}
function kvl(obj, parent) {
  var dl = el('dl', 'kvl');
  Object.keys(obj || {}).forEach(function (k) {
    var v = obj[k];
    if (v !== null && typeof v === 'object') v = Array.isArray(v) && v.every(function (x) { return x === null || typeof x !== 'object'; }) ? v.join(', ') : JSON.stringify(v);
    dl.appendChild(el('dt', null, k)); dl.appendChild(el('dd', null, v === null || v === undefined ? '-' : v));
  });
  parent.appendChild(dl);
}
function download(name, b64, mime) {
  var bin = atob(b64), bytes = new Uint8Array(bin.length);
  for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  var a = el('a'); a.href = URL.createObjectURL(new Blob([bytes], {type: mime}));
  a.download = name; document.body.appendChild(a); a.click();
  setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}
function region(kind, headIcon, headText, title) {
  var r = el('div', 'region seq ' + kind); r.setAttribute('role', 'group'); r.setAttribute('aria-label', headText);
  var head = el('div', 'head'); head.appendChild(icon(headIcon)); head.appendChild(document.createTextNode(headText)); r.appendChild(head);
  if (title) r.appendChild(el('h3', null, title));
  return r;
}
