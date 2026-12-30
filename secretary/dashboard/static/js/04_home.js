/* ---------------------------------------------------------------- Home (today) from /api/home */
var ND = null;
function setQuarantineCount(n) {
  if (typeof n !== 'number') return;
  var changed = S.quarantined !== null && n > S.quarantined;
  S.quarantined = n;
  $('qcount').textContent = n;
  setCounter('c-q', n, changed);
  $('foot-q').hidden = n < 1;
  $('foot-q-text').textContent = n === 1 ? '1 suspicious email held back' : n + ' suspicious emails held back';
  if (changed && !reduce) { var q = $('qnode'); q.classList.remove('bump'); void q.offsetWidth; q.classList.add('bump'); }
}
function setDataLabel(label) {
  if (!label) return;
  label = String(label).toLowerCase();
  S.dataLabel = label; S.simulated = label === 'simulated';
  var t = $('data-tag'); t.hidden = !S.simulated; t.textContent = 'Simulated data';
  $$('[data-attack]').forEach(function (b) { b.hidden = !S.simulated; });
}
/* ---------------------------------------------------------------- where a date came from (U1) */
function fmtShortDay(iso) {
  var d = new Date(iso); if (isNaN(d)) return '';
  return d.toLocaleDateString('en-GB', {timeZone: HKT, day: 'numeric', month: 'short'});
}
function refreshDeadlineViews() { loadHome(); if (S.view === 'schedule') loadSchedule(); }
/* Everything below comes from mail or LMS pages: only textContent, never markup. */
function renderProvenance(host, data, afterResolve) {
  clear(host);
  var p = data.provenance, kv = el('dl', 'kvl');
  function row(k, v) { if (v === null || v === undefined || v === '') return; kv.appendChild(el('dt', null, k)); kv.appendChild(el('dd', null, v)); }
  row('Source', p.source_label);
  row('Standing', p.authority_name);
  if (p.source_group !== 'lms') row('Subject', p.subject);
  row('Received', p.received_at ? fmtWhen(p.received_at) : '');
  row('Page', p.url);
  host.appendChild(kv);
  var un = data.uncertainty;
  if (un && un.level === 'check' && un.reasons && un.reasons.length) {
    host.appendChild(el('div', 'why', 'Check this: I am not sure about it.'));
    var ul0 = el('ul', 'unsure');
    un.reasons.forEach(function (r) { ul0.appendChild(el('li', null, r)); });
    host.appendChild(ul0);
  }
  var qd = el('div', null, 'It says: '); qd.appendChild(el('q', null, p.evidence_quote || '(no quote kept)')); host.appendChild(qd);
  if (p.cleaning) host.appendChild(el('div', 'muted small', p.cleaning));
  if (p.revisions && p.revisions.length) {
    host.appendChild(el('div', 'muted', 'Date history'));
    var ul = el('ul', 'hist');
    p.revisions.forEach(function (r) {
      ul.appendChild(el('li', null, 'Moved from ' + [r.prev_due_date, r.prev_due_time].join(' ').trim() + ' to ' + [r.new_due_date, r.new_due_time].join(' ').trim() + ' (' + r.authority_name + ' source)'));
    });
    host.appendChild(ul);
  }
  (data.conflicts || []).forEach(function (c) {
    var box = el('div', 'conf'), msg = el('div', 'muted small');
    box.appendChild(el('div', 'why', '\u26A0 ' + plural(2, 'source', 'sources') + ' disagree'));
    var sides = el('div', 'sides');
    [[c.item_id, c.this_due_at, c.this_time_known, c.this_source_label, c.this_quote],
     [c.other_item_id, c.other_due_at, c.other_time_known, c.other_source_label, c.other_quote]].forEach(function (s) {
      var side = el('div', 'side');
      side.appendChild(el('b', null, c.this_time_known || c.other_time_known ? fmtWhen(s[1]) : fmtDay(s[1])));
      side.appendChild(el('div', null, s[3]));
      var q = el('div', 'muted small'); q.appendChild(el('q', null, s[4] || '(no quote kept)')); side.appendChild(q);
      var use = btn('Use this date');
      use.onclick = function () {
        sides.querySelectorAll('button').forEach(function (b) { b.disabled = true; });
        postJSON('/api/student/items/' + encodeURIComponent(s[0]) + '/resolve-conflict', {keep_item_id: s[0]}).then(function (r) {
          msg.textContent = (r && r.message) || 'Could not change it.';
          if (r && r.ok) afterResolve(); else sides.querySelectorAll('button').forEach(function (b) { b.disabled = false; });
        }).catch(function (e) { msg.textContent = 'Could not change it: ' + e.message; sides.querySelectorAll('button').forEach(function (b) { b.disabled = false; }); });
      };
      side.appendChild(use); sides.appendChild(side);
    });
    box.appendChild(sides);
    box.appendChild(el('div', 'why', c.sentence));
    box.appendChild(el('div', 'muted small', 'Nothing is deleted. The other date stays in your log.'));
    box.appendChild(msg);
    host.appendChild(box);
  });
  host.appendChild(whyBox('item_id', p.item_id));
  host.appendChild(modelSaw(p.item_id));
}
/* "Why?": the stored facts behind one decision, in fixed sentences from /api/explain (no model). The sentences are
   code; the title and every quote come from mail or from a model that read mail, so textContent only, and each
   quote is labelled as a quote. */
function renderExplanation(out, d) {
  clear(out);
  (d.sentences || []).forEach(function (t) { out.appendChild(el('div', 'why', t)); });
  (d.quoted || []).forEach(function (q) {
    var line = el('div', 'muted small', q.label + ': ');
    line.appendChild(el('q', null, q.text)); out.appendChild(line);
  });
}
function whyBox(param, id) {
  var box = el('div', 'seen'), b = el('button', 'srcbtn', 'Why?'), out = el('div'), loaded = false;
  b.type = 'button'; b.setAttribute('aria-expanded', 'false'); out.hidden = true; out.setAttribute('aria-live', 'polite');
  b.onclick = function () {
    var open = out.hidden; out.hidden = !open; b.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (!open || loaded) return;
    out.textContent = 'Loading...';
    getJSON('/api/explain?' + param + '=' + encodeURIComponent(id)).then(function (d) { loaded = true; renderExplanation(out, d); })
      .catch(function (e) { out.textContent = 'Could not load this (' + e.message + ').'; });
  };
  box.appendChild(b); box.appendChild(out);
  return box;
}
/* "What the model saw": the prompts rebuilt from the stored message. Mail text goes in with textContent only. */
function modelSaw(itemId) {
  var box = el('div', 'seen'), b = el('button', 'srcbtn', 'What the model saw'), out = el('div'), loaded = false;
  b.type = 'button'; b.setAttribute('aria-expanded', 'false'); out.hidden = true; out.setAttribute('aria-live', 'polite');
  function block(label, text) {
    out.appendChild(el('div', 'muted small', label));
    var pre = el('pre', 'seen-text'); pre.textContent = text; pre.tabIndex = 0; out.appendChild(pre);
  }
  b.onclick = function () {
    var open = out.hidden; out.hidden = !open; b.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (!open || loaded) return;
    out.textContent = 'Loading...';
    getJSON('/api/items/' + encodeURIComponent(itemId) + '/model-input').then(function (d) {
      loaded = true; clear(out);
      if (!d.available) { out.appendChild(el('div', 'muted', d.reason || 'Not available.')); return; }
      out.appendChild(el('div', 'muted small', d.note));
      if (d.triage) { block('Sorting step: instructions', d.triage.system); block('Sorting step: the message it was given', d.triage.user); }
      if (d.system) block('Reading step: instructions', d.system);
      (d.user_parts || []).forEach(function (u, i) { block('Reading step: the message it was given' + (d.user_parts.length > 1 ? ' (part ' + (i + 1) + ')' : ''), u); });
    }).catch(function (e) { out.textContent = 'Could not load this (' + e.message + ').'; });
  };
  box.appendChild(b); box.appendChild(out);
  return box;
}
/* "from: Blackboard \u00B7 3 Dec" under an item: pressing it opens the message. A tag shows only what needs a look: "no time was
   given" and "not from your school" are said in the message window, or nearly every row would carry one. */
var QUIET_REASONS = ['no_time', 'low_authority'];
function sourceBlock(rec) {
  if (!rec || !rec.source_label || !rec.item_id) return [];
  var line = el('div', 'srcline');
  function opener(cls, text) { var b = el('button', cls, text); b.type = 'button'; b.onclick = function () { openSource(rec.item_id); }; line.appendChild(b); return b; }
  opener('srcbtn', 'from: ' + rec.source_label + (rec.received_at ? ' \u00B7 ' + fmtShortDay(rec.received_at) : ''));
  if (rec.conflict_count > 0) opener('tag notice', '\u26A0 ' + plural(rec.conflict_count + 1, 'source', 'sources') + ' disagree');
  var un = rec.uncertainty || {}, loud = (un.codes || []).some(function (c) { return QUIET_REASONS.indexOf(c) < 0 && c !== 'conflict'; });
  if (un.level === 'check' && loud) opener('tag notice', 'Check this').title = (un.reasons || []).join(' ');
  return [line];
}
function noTime(rec) { return !!(rec && rec.uncertainty && (rec.uncertainty.codes || []).indexOf('no_time') >= 0); }
var HOME_NEXT = 4;
/* One line of "Today" or "Coming up". */
function weekRow(w) {
  var row = el('div', 'row'), day = el('div', 'day num');
  day.appendChild(document.createTextNode(new Date(w.start).toLocaleDateString('en-GB', {timeZone: HKT, weekday: 'short'})));
  day.appendChild(el('b', 'num', new Date(w.start).toLocaleDateString('en-GB', {timeZone: HKT, day: 'numeric'})));
  row.appendChild(day);
  row.appendChild(sourceTitle(w.title, w.item_id));
  row.appendChild(el('div', 'time', w.all_day ? 'All day' : noTime(w) ? (w.kind === 'deadline' ? 'By the end of the day' : 'Time not given') : fmtTime(w.start)));
  if (w.moved_from) row.appendChild(el('span', 'tag notice moved', 'Moved, was ' + fmtDay(w.moved_from)));
  if (w.item_id) sourceBlock(w).forEach(function (n) { row.appendChild(n); });
  if (typeof itemTools === 'function') { var tools = itemTools(w); (Array.isArray(tools) ? tools : [tools]).forEach(function (n) { if (n) row.appendChild(n); }); }
  return row;
}
/* Held messages: one quiet line, never the list itself. The messages and their buttons are under Vault, Message warnings. */
function drawHeldQuestions(list) {
  var host = $('h-questions'), n = list.length;
  if (host.dataset.key === String(n)) return; /* keep the button (and focus) while nothing changed */
  host.dataset.key = String(n); clear(host); host.hidden = !n;
  if (!n) return;
  var line = el('div', 'held-line muted small', plural(n, 'message is', 'messages are') + ' held back until you have a look. '), go = el('button', 'srcbtn', 'Look'); go.type = 'button';
  go.onclick = function () { S.toWarnings = true; showView('vault'); };
  line.appendChild(go); host.appendChild(line);
}

function renderWeekFacts(wf) {
  var elWf = $('h-week-facts');
  if (!elWf) return;
  if (!wf) { elWf.hidden = true; elWf.textContent = ''; return; }
  var m = wf.messages_read || 0, t = wf.things_to_do || 0, w = wf.warnings_shown || 0, c = wf.clashes_found || 0;
  if (m === 0 && t === 0 && w === 0 && c === 0) { elWf.hidden = true; elWf.textContent = ''; return; }
  elWf.textContent = 'This week: ' + plural(m, 'message', 'messages') + ' read \u00b7 ' +
    plural(t, 'thing', 'things') + ' to do found \u00b7 ' +
    plural(w, 'warning', 'warnings') + ' shown \u00b7 ' +
    plural(c, 'clash', 'clashes') + ' found.';
  elWf.hidden = false;
}

function renderHome(h) {
  var off = $('offline-tag'); if (off) off.hidden = !(h && h.offline_mode);
  renderWeekFacts(h && h.week_facts);
  var cw = h && h.cleaned_week, cl = $('h-cleaned');
  if (cl) {
    var bits = [];
    if (cw && cw.trackers) bits.push(plural(cw.trackers, 'tracker', 'trackers'));
    if (cw && cw.scripts) bits.push(plural(cw.scripts, 'script', 'scripts'));
    if (cw && cw.hidden_instructions) bits.push(plural(cw.hidden_instructions, 'hidden instruction', 'hidden instructions'));
    cl.textContent = bits.length ? 'This week I removed ' + bits.join(', ') + ' from your mail before reading it.' : '';
    cl.hidden = !bits.length;
  }
  var now = h && h.now ? Date.parse(h.now) : NaN;
  if (!isNaN(now)) S.skew = now - Date.now();
  var nowMs = Date.now() + S.skew;
  $('h-date').textContent = new Date(nowMs).toLocaleDateString('en-GB', {timeZone: HKT, weekday: 'long', day: 'numeric', month: 'long'});
  var brief = $('h-brief');
  if (h && h.briefing) { brief.textContent = h.briefing; brief.hidden = false; } else brief.hidden = true;
  drawHeldQuestions((h && h.questions) || []);
  var pro = $('h-proactive');
  if (pro) {
    clear(pro);
    var pitems = (h && h.proactive) || [];
    pitems.forEach(function (p) {
      var card = el('p', 'proactive-item');
      card.textContent = String(p.text || '');
      pro.appendChild(card);
    });
    pro.hidden = !pitems.length;
  }
  var nd = h && h.next_deadline, title = $('nd-title');
  if (nd && nd.title) {
    title.className = ''; clear(title); title.appendChild(sourceTitle(withCourse(nd.course, nd.title), nd.item_id));
    $('nd-date').textContent = noTime(nd) ? fmtDay(nd.due_at) : fmtWhen(nd.due_at); $('nd-when').hidden = false;
    ND = {due: Date.parse(nd.due_at) + (noTime(nd) ? 24 * 3600e3 - 60e3 : 0)};  // no time given: the end of that day
    var ns = $('nd-src');
    if (!ns.contains(openTools.node)) { clear(ns); sourceBlock({item_id: nd.item_id, source_label: nd.source_label, received_at: nd.received_at, conflict_count: nd.conflict_count, uncertainty: nd.uncertainty}).concat(itemTools({item_id: nd.item_id, title: nd.title, due_at: nd.due_at, time_known: noTime(nd) ? 0 : 1, note: nd.note, remind: nd.remind})).forEach(function (n) { ns.appendChild(n); }); }
  } else {
    clear($('nd-src'));
    ND = null; title.className = 'none'; title.textContent = !h ? 'Nothing to show yet' : h.connected === false ? word('Connect your school to see deadlines', 'Connect your email to see what is due') : 'Nothing due soon';
    $('nd-when').hidden = true;
  }
  if (h && h.page_width) setPageWidth(h.page_width);
  if (h && h.look) lookFromServer(h.look);
  $('home-setup').hidden = !(h && h.connected === false);
  tick();
  if (toolsBusy()) return finish();  // an open "Edit" form stays as it is
  /* Home is today and the next few things; the whole week is the calendar in Schedule. The big one above is not said twice. */
  var rows = $('wk-rows'), soon = $('nx-rows'); clear(rows); clear(soon);
  var key = hkParts(new Date(nowMs).toISOString()).day, first = nd && nd.item_id;
  var week = ((h && h.week) || []).filter(function (w) { return !w.item_id || w.item_id !== first; });
  var today = week.filter(function (w) { return hkParts(w.start).day <= key; }), next = week.filter(function (w) { return today.indexOf(w) < 0; });
  var shown = next.slice(0, HOME_NEXT);
  S.weekIds = today.concat(shown).map(function (w) { return w.item_id; }).concat(first ? [first] : []);
  if (!today.length) rows.appendChild(el('div', 'empty', nd && hkParts(nd.due_at).day === key ? 'Nothing else today.' : 'Nothing today.'));
  today.forEach(function (w) { rows.appendChild(weekRow(w)); });
  $('nx-box').hidden = !next.length;
  shown.forEach(function (w) { soon.appendChild(weekRow(w)); });
  $('nx-more').textContent = next.length > shown.length ? 'See the whole week (' + (next.length - shown.length) + ' more)' : 'See the whole week';
  finish();
  function finish() {
  if (h) {
    if (h.data_label) setDataLabel(h.data_label);
    if (typeof h.quarantine_count === 'number') setQuarantineCount(h.quarantine_count);
    var SEND_MODE = {drafts: 'To Outlook Drafts only', send: 'Only after you approve'};
    if (SEND_MODE[h.email_send_mode]) $('sendMode').textContent = SEND_MODE[h.email_send_mode];
    if (typeof renderHealthSuggestion === 'function') renderHealthSuggestion(h.health_suggestion);
  } else if (typeof renderHealthSuggestion === 'function') renderHealthSuggestion(null);
  }
}
function tick() {
  var tag = $('countdown');
  if (!ND || isNaN(ND.due)) return;
  var ms = ND.due - (Date.now() + S.skew), m = Math.round(ms / 60000);
  if (m < 0) { tag.textContent = 'Past due'; tag.className = 'tag notice num'; return; }
  var d = Math.floor(m / 1440); m -= d * 1440; var h = Math.floor(m / 60); m -= h * 60;
  tag.textContent = (d ? plural(d, 'day', 'days') + ' ' : '') + h + ' h ' + m + ' min left';
  tag.className = 'tag num ' + (ms < 48 * 3600e3 ? 'notice' : 'quiet');
}
$('nx-more').onclick = function () { S.schedTab = 'calendar'; S.calFrom = S.calDay = null; location.hash = '#schedule'; };
var homeTimer = 0;
/* Collect now: read new mail (read-only) and your sites, the same run the bot does on its timer. */
(function () {
  var b = $('collect-now'), m = $('collect-msg'), timer = null;
  if (!b) return;
  function poll() {
    getJSON('/api/collect').then(function (d) {
      if (d.message) m.textContent = d.message;
      b.disabled = d.running;
      if (d.running) { clearTimeout(timer); timer = setTimeout(poll, 3000); } else if (S.view === 'home') loadHome();
    }).catch(function () { b.disabled = false; });
  }
  b.onclick = function () {
    b.disabled = true; m.textContent = 'Checking your mail and ' + word('school sites', 'websites') + '...';
    sendJSON('POST', '/api/collect', {}).then(function (x) { m.textContent = x.message || ''; if (x.httpOk) poll(); else b.disabled = false; });
  };
})();
/* Is this a scam? box on Home: pasted text goes only to the local AI and is never saved. */
(function () {
  var openBtn = $('scam-check-open'), box = $('scam-check-box'), closeBtn = $('scam-check-close');
  var inp = $('scam-check-input'), runBtn = $('scam-check-run'), clearBtn = $('scam-check-clear');
  var status = $('scam-check-status'), out = $('scam-check-out');
  if (!openBtn || !box) return;
  function setOpen(show) {
    box.hidden = !show;
    openBtn.setAttribute('aria-expanded', show ? 'true' : 'false');
    if (show && inp) inp.focus();
  }
  openBtn.onclick = function () { setOpen(box.hidden); };
  if (closeBtn) closeBtn.onclick = function () { setOpen(false); };
  if (clearBtn) clearBtn.onclick = function () {
    if (inp) inp.value = '';
    if (status) status.textContent = '';
    if (out) { clear(out); out.hidden = true; }
    if (inp) inp.focus();
  };
  function renderScamResult(r) {
    clear(out);
    var card = el('div', 'scam-result scam-' + (r.verdict || 'not_checked'));
    var p1 = el('div', 'scam-part');
    p1.appendChild(el('div', 'label', r.lang === 'zh-HK' ? '\u6211\u5605\u7747\u6cd5' : 'What I think'));
    p1.appendChild(el('div', 'scam-verdict', r.what_i_think || ''));
    if (r.caveat) p1.appendChild(el('div', 'muted small', r.caveat));
    card.appendChild(p1);
    var p2 = el('div', 'scam-part');
    p2.appendChild(el('div', 'label', r.lang === 'zh-HK' ? '\u539f\u56e0' : 'Why'));
    p2.appendChild(el('div', null, r.why || ''));
    card.appendChild(p2);
    var p3 = el('div', 'scam-part');
    p3.appendChild(el('div', 'label', r.lang === 'zh-HK' ? '\u4f9d\u5bb6\u9ede\u505a' : 'What to do now'));
    var ul = el('ul', 'scam-steps');
    (r.what_to_do || []).forEach(function (step) { ul.appendChild(el('li', null, step)); });
    p3.appendChild(ul);
    if (r.helpline) {
      var hl = el('div', 'muted small scam-helpline');
      hl.appendChild(document.createTextNode(r.helpline + ' '));
      if (r.helpline_url) {
        var a = document.createElement('a');
        a.href = r.helpline_url; a.target = '_blank'; a.rel = 'noopener noreferrer';
        a.textContent = r.helpline_url;
        hl.appendChild(a);
      }
      p3.appendChild(hl);
    }
    card.appendChild(p3);
    out.appendChild(card);
    out.hidden = false;
  }
  var imgBtn = $('scam-check-img-btn'), imgFile = $('scam-check-file');
  function checkImageFile(file) {
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) { status.textContent = tr('Screenshot must be under 10 MB.'); return; }
    var mime = file.type || 'image/png';
    if (['image/png', 'image/jpeg', 'image/webp', 'image/bmp'].indexOf(mime) < 0) {
      status.textContent = tr('Use a PNG, JPEG, WEBP, or BMP screenshot.'); return;
    }
    var reader = new FileReader();
    reader.onload = function () {
      var dataUrl = String(reader.result || '');
      if (runBtn) runBtn.disabled = true;
      if (imgBtn) imgBtn.disabled = true;
      status.textContent = tr('Reading screenshot on this PC...');
      var reqLang = (typeof uiLang !== 'undefined' && uiLang === 'zh-HK') ? 'zh-HK' : 'en';
      sendJSON('POST', '/api/scam-check-image', {image_b64: dataUrl, mime: mime, lang: reqLang}).then(function (r) {
        if (runBtn) runBtn.disabled = false;
        if (imgBtn) imgBtn.disabled = false;
        status.textContent = '';
        if (r.httpOk === false) { status.textContent = tr(r.detail || r.message || 'Could not check that screenshot.'); return; }
        renderScamResult(r);
      }).catch(function (e) {
        if (runBtn) runBtn.disabled = false;
        if (imgBtn) imgBtn.disabled = false;
        status.textContent = tr('Could not check that screenshot: ' + e.message);
      });
    };
    reader.readAsDataURL(file);
  }
  if (imgBtn && imgFile) {
    imgBtn.onclick = function () { imgFile.value = ''; imgFile.click(); };
    imgFile.onchange = function () { if (imgFile.files && imgFile.files[0]) checkImageFile(imgFile.files[0]); };
  }
  box.addEventListener('paste', function (ev) {
    var items = ev.clipboardData && ev.clipboardData.items;
    if (!items) return;
    for (var i = 0; i < items.length; i++) {
      if (items[i].type && items[i].type.indexOf('image/') === 0) {
        ev.preventDefault();
        checkImageFile(items[i].getAsFile());
        return;
      }
    }
  });
  if (runBtn) runBtn.onclick = function () {
    var txt = (inp && inp.value || '').trim();
    if (!txt) { status.textContent = tr('Paste a message or screenshot first.'); return; }
    var hasZh = /[\u4e00-\u9fff]/.test(txt);
    var reqLang = (hasZh || (typeof uiLang !== 'undefined' && uiLang === 'zh-HK')) ? 'zh-HK' : 'en';
    runBtn.disabled = true; status.textContent = tr('Checking on this PC...');
    sendJSON('POST', '/api/scam-check', {text: txt, lang: reqLang}).then(function (r) {
      runBtn.disabled = false; status.textContent = '';
      if (r.httpOk === false) { status.textContent = tr(r.message || 'Could not check that message.'); return; }
      r.lang = reqLang;
      renderScamResult(r);
    }).catch(function (e) {
      runBtn.disabled = false; status.textContent = tr('Could not check that message: ' + e.message);
    });
  };
})();
function loadHome() {
  clearTimeout(homeTimer);
  getJSON('/api/home').then(renderHome).catch(function () { renderHome(null); })
    .then(function () { if (typeof loadHomeLife === 'function') loadHomeLife(); });  // after the week, so a bill is not listed twice
}
setInterval(tick, 30000);
setInterval(function () { if (S.view === 'home' && !document.hidden) loadHome(); }, 60000);
function refreshHomeSoon() { clearTimeout(homeTimer); homeTimer = setTimeout(function () { if (S.view === 'home') loadHome(); }, 1500); }
