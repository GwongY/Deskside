/* ---------------------------------------------------------------- opportunities: one card each, its buttons on it
   Names and addresses come from mail: textContent only. A link shows only the website's name; pressing it asks this PC to
   open the stored address in the owner's own browser (the server checks it first). */
function oppLink(o, said) {
  var b = el('button', 'srcbtn', o.link_host); b.type = 'button';
  b.title = 'Open this website in your browser'; b.setAttribute('aria-label', 'Open ' + o.link_host + ' in your browser');
  b.onclick = function () {
    b.disabled = true; said.textContent = '';
    sendJSON('POST', '/api/opportunities/' + encodeURIComponent(o.id) + '/open', {confirm: true}).then(function (r) {
      said.textContent = r.message || ''; b.disabled = false;
    }).catch(function (e) { said.textContent = 'Could not open it: ' + e.message; b.disabled = false; });
  };
  return b;
}
function oppCard(o, onChanged) {
  var card = el('article', 'opp-card'), said = el('div', 'muted small'), prepared = el('div');
  said.setAttribute('role', 'status');
  card.appendChild(sourceTitle(o.name || 'Opportunity', o.item_id));
  var facts = el('div', 'srcline muted');
  if (o.organiser) facts.appendChild(el('span', null, o.organiser));
  facts.appendChild(el('span', null, !o.deadline ? 'No closing date given' : 'Closes ' + (o.time_known ? fmtWhen(o.deadline) : fmtDay(o.deadline))));
  if (typeof o.fit_score === 'number') {
    var fit = el('span', 'tag quiet', Math.round(o.fit_score * 100) + '% match'); fit.title = 'How well it matches what you told me about yourself'; facts.appendChild(fit);
  }
  if (o.is_new) facts.appendChild(el('span', 'tag ok', 'New'));
  if ((o.also_in || []).length) facts.appendChild(el('span', null, 'Also in ' + plural(o.also_in.length, 'other message', 'other messages')));
  if (o.status && o.status !== 'new') facts.appendChild(el('span', 'tag quiet', cap(o.status)));
  if (o.link_host) facts.appendChild(oppLink(o, said));
  card.appendChild(facts);
  var row = el('div', 'pd-btns'), prep = btn('Help me prepare');
  prep.setAttribute('aria-label', 'Help me prepare: ' + (o.name || 'this opportunity'));
  prep.onclick = function () { if (prepared.firstChild) clear(prepared); else showPrepared(prepared, 'opp_id=' + encodeURIComponent(o.id)); };
  var no = btn('Skip');
  no.setAttribute('aria-label', 'Skip: ' + (o.name || 'this opportunity')); no.title = 'Take it off your lists';
  no.onclick = function () {
    no.disabled = true; said.textContent = '';
    sendJSON('POST', '/api/opportunities/' + encodeURIComponent(o.id) + '/skip', {confirm: true}).then(function (r) {
      if (!r.httpOk) { said.textContent = r.message || 'Not done.'; no.disabled = false; return; }
      clear(card); card.classList.add('item-said'); var text = el('div', 'item-said-text'); text.setAttribute('role', 'status'); card.appendChild(text);
      saidWithUndo(text, r.message, [r.undo_id], onChanged); loadHome();
    }).catch(function (e) { said.textContent = 'Could not do that: ' + e.message; no.disabled = false; });
  };
  row.appendChild(no); row.appendChild(prep); card.appendChild(row); card.appendChild(said); card.appendChild(prepared);
  return card;
}
function loadOpportunities(host) {
  var body = el('div'); host.appendChild(body);
  function draw() {
    getJSON('/api/opportunities').then(function (d) {
      clear(body);
      var list = d.opportunities || [];
      if (!list.length) { empty(body, 'No open opportunities. They appear here when a mail announces one.'); return; }
      list.forEach(function (o) { body.appendChild(oppCard(o, draw)); });
    }).catch(function (e) { clear(body); loadError(body, e); });
  }
  draw();
}
