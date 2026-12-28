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
/* "from: Blackboard · 3 Dec" under a deadline; click to open the quote, history and any disagreement. */
function sourceBlock(rec) {
  if (!rec || !rec.source_label || !rec.item_id) return [];
  var line = el('div', 'srcline'), panel = el('div', 'prov'), loaded = false;
  panel.hidden = true; panel.setAttribute('aria-live', 'polite');
  var b = el('button', 'srcbtn', 'from: ' + rec.source_label + (rec.received_at ? ' \u00B7 ' + fmtShortDay(rec.received_at) : ''));
  b.type = 'button'; b.setAttribute('aria-expanded', 'false');
  var tags = [b];
  if (rec.conflict_count > 0) {
    var warn = el('button', 'tag notice', '\u26A0 ' + plural(rec.conflict_count + 1, 'source', 'sources') + ' disagree');
    warn.type = 'button'; warn.setAttribute('aria-expanded', 'false'); tags.push(warn);
  }
  if (rec.uncertainty && rec.uncertainty.level === 'check') {
    var chk = el('button', 'tag notice', 'Check this');
    chk.type = 'button'; chk.setAttribute('aria-expanded', 'false');
    chk.title = (rec.uncertainty.reasons || []).join(' '); tags.push(chk);
  }
  function toggle() {
    var open = panel.hidden;
    panel.hidden = !open;
    tags.forEach(function (t) { t.setAttribute('aria-expanded', open ? 'true' : 'false'); });
    if (open && !loaded) {
      panel.textContent = 'Loading...';
      getJSON('/api/items/' + encodeURIComponent(rec.item_id) + '/provenance').then(function (d) { loaded = true; renderProvenance(panel, d, refreshDeadlineViews); })
        .catch(function (e) { panel.textContent = 'Could not load where this date came from (' + e.message + ').'; });
    }
  }
  tags.forEach(function (t) { t.onclick = toggle; line.appendChild(t); });
  return [line, panel];
}
/* Held messages (scam check or send-email attack): the owner says yes or no. Message text goes through textContent only. */
function drawHeldQuestions(list) {
  var host = $('h-questions'), key = JSON.stringify(list);
  if (host.dataset.key === key) return; /* keep the buttons (and focus) while nothing changed */
  host.dataset.key = key; clear(host); host.hidden = !list.length;
  list.forEach(function (q) {
    var isScam = q.code === 'ai_scam';
    var card = el('div', isScam ? 'mw-card high' : 'mw-card'), row = el('div', 'pd-btns'), msg = el('div', 'muted small'); msg.setAttribute('role', 'status');
    card.appendChild(el('h3', null, isScam ? 'This looks like a scam' : 'Is this message fine?'));
    card.appendChild(el('div', null, (q.title || '(no subject)') + ' \u00b7 ' + (q.source || 'unknown sender')));
    if (q.quote) card.appendChild(el('div', 'muted small mw-evidence', 'It says: \u201c' + q.quote + '\u201d'));
    if (isScam) {
      card.appendChild(el('div', 'mw-line', q.reason || 'Its items are held back until you check it.'));
    } else {
      card.appendChild(el('div', 'mw-line', 'It asks you to send an email to someone. ' + word('Teachers often write this for enquiries', 'Real messages often say this') + ', but attacks on AI assistants use the same words, so I am holding it back. I have not sent any email.'));
    }
    var yes = btn(isScam ? "It's fine" : 'It is fine, show it', 'primary'), no = btn('Keep it hidden');
    function answer(path) {
      yes.disabled = no.disabled = true; msg.textContent = '';
      sendJSON('POST', '/api/mail-warnings/' + encodeURIComponent(q.raw_item_id) + '/' + path, {confirm: true}).then(function (r) {
        if (r.httpOk === false) { msg.textContent = r.message || 'Not done.'; yes.disabled = no.disabled = false; return; }
        loadHome();
      }).catch(function (e) { msg.textContent = 'Could not do that: ' + e.message; yes.disabled = no.disabled = false; });
    }
    yes.onclick = function () { answer('dismiss'); }; no.onclick = function () { answer('keep'); };
    row.appendChild(yes); row.appendChild(no); card.appendChild(row); card.appendChild(msg); host.appendChild(card);
  });
}
/* One-line AI careful notices on Home (textContent only). */
function drawCarefulLines(list) {
  var host = $('h-careful');
  if (!host) return;
  clear(host); host.hidden = !list.length;
  list.forEach(function (c) {
    var line = el('div', 'careful-line');
    var txt = 'Be careful: ' + (c.title || '(no subject)');
    if (c.source) txt += ' (' + c.source + ')';
    if (c.reason) txt += ' \u2014 ' + c.reason;
    line.textContent = txt;
    host.appendChild(line);
  });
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
  drawCarefulLines((h && h.careful_lines) || []);
  var pro = $('h-proactive');
  if (pro) {
    clear(pro);
    var pitems = (h && h.proactive) || [];
    pitems.forEach(function (p) {
      var card = el('p', 'brief proactive-item');
      card.textContent = String(p.text || '');
      pro.appendChild(card);
    });
    pro.hidden = !pitems.length;
  }
  var nd = h && h.next_deadline, title = $('nd-title');
  if (nd && nd.title) {
    title.className = ''; title.textContent = withCourse(nd.course, nd.title);
    $('nd-date').textContent = fmtWhen(nd.due_at); $('nd-when').hidden = false;
    ND = {due: Date.parse(nd.due_at)};
    var q = $('nd-quote'); clear(q);
    if (nd.quote) {
      q.appendChild(el('q', null, nd.quote));
      if (nd.source) q.appendChild(document.createTextNode(' ' + nd.source));
      q.hidden = false;
    } else q.hidden = true;
    var ns = $('nd-src'); clear(ns);
    sourceBlock({item_id: nd.item_id, source_label: nd.source_label, received_at: nd.received_at, conflict_count: nd.conflict_count, uncertainty: nd.uncertainty}).forEach(function (n) { ns.appendChild(n); });
  } else {
    clear($('nd-src'));
    ND = null; title.className = 'none'; title.textContent = !h ? 'Nothing to show yet' : h.connected === false ? word('Connect your school to see deadlines', 'Connect your email to see what is due') : 'Nothing due soon';
    $('nd-when').hidden = true; $('nd-quote').hidden = true;
  }
  $('home-setup').hidden = !(h && h.connected === false);
  tick();
  var rows = $('wk-rows'); clear(rows);
  var week = (h && h.week) || [];
  $('wk-count').textContent = week.length ? plural(week.length, 'item', 'items') : '';
  if (!week.length) rows.appendChild(el('div', 'empty', 'Nothing planned this week.'));
  week.forEach(function (w) {
    var row = el('div', 'row');
    var day = el('div', 'day num'); day.appendChild(document.createTextNode(new Date(w.start).toLocaleDateString('en-GB', {timeZone: HKT, weekday: 'short'})));
    day.appendChild(el('b', 'num', new Date(w.start).toLocaleDateString('en-GB', {timeZone: HKT, day: 'numeric'})));
    row.appendChild(day);
    row.appendChild(el('div', 'title', w.title));
    row.appendChild(el('div', 'meta', cap(w.kind)));
    row.appendChild(el('div', 'time', w.all_day ? 'All day' : fmtTime(w.start)));
    if (w.moved_from) row.appendChild(el('span', 'tag notice moved', 'Moved, was ' + fmtDay(w.moved_from)));
    if (w.kind === 'deadline') sourceBlock(w).forEach(function (n) { row.appendChild(n); });
    rows.appendChild(row);
  });
  if (h) {
    if (h.data_label) setDataLabel(h.data_label);
    if (typeof h.quarantine_count === 'number') setQuarantineCount(h.quarantine_count);
    var SEND_MODE = {drafts: 'To Outlook Drafts only', send: 'Only after you approve'};
    if (SEND_MODE[h.email_send_mode]) $('sendMode').textContent = SEND_MODE[h.email_send_mode];
    if (typeof renderHealthSuggestion === 'function') renderHealthSuggestion(h.health_suggestion);
  } else if (typeof renderHealthSuggestion === 'function') renderHealthSuggestion(null);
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
  if (runBtn) runBtn.onclick = function () {
    var txt = (inp && inp.value || '').trim();
    if (!txt) { status.textContent = 'Paste a message first.'; return; }
    var hasZh = /[\u4e00-\u9fff]/.test(txt);
    runBtn.disabled = true; status.textContent = 'Checking on this PC...';
    sendJSON('POST', '/api/scam-check', {text: txt, lang: hasZh ? 'zh-HK' : 'en'}).then(function (r) {
      runBtn.disabled = false; status.textContent = '';
      if (r.httpOk === false) { status.textContent = r.message || 'Could not check that message.'; return; }
      r.lang = hasZh ? 'zh-HK' : 'en';
      renderScamResult(r);
    }).catch(function (e) {
      runBtn.disabled = false; status.textContent = 'Could not check that message: ' + e.message;
    });
  };
})();
function loadHome() {
  clearTimeout(homeTimer);
  getJSON('/api/home').then(renderHome).catch(function () { renderHome(null); });
  if (typeof loadHomeLife === 'function') loadHomeLife();
}
setInterval(tick, 30000);
setInterval(function () { if (S.view === 'home' && !document.hidden) loadHome(); }, 60000);
function refreshHomeSoon() { clearTimeout(homeTimer); homeTimer = setTimeout(function () { if (S.view === 'home') loadHome(); }, 1500); }
(function initHomeResizer() {
  var home = document.getElementById('v-home');
  if (!home || home.children.length !== 2 || home.querySelector('.f-resizer')) return;
  var rightW = 480;
  try {
    var saved = parseInt(localStorage.getItem('cs.home.rightW') || '', 10);
    if (saved >= 300 && saved <= 1100) rightW = saved;
  } catch (_e) {}
  var handle = document.createElement('div');
  handle.className = 'f-resizer';
  handle.setAttribute('role', 'separator');
  handle.setAttribute('aria-orientation', 'vertical');
  handle.title = 'Drag to resize Home panels';
  home.insertBefore(handle, home.children[1]);
  function apply() {
    if (window.innerWidth <= 980) {
      home.style.gridTemplateColumns = '';
      handle.hidden = true;
    } else {
      handle.hidden = false;
      var maxW = Math.max(360, Math.floor(home.clientWidth * 0.68));
      rightW = Math.max(300, Math.min(maxW, rightW));
      home.style.gridTemplateColumns = 'minmax(0, 1fr) 8px ' + rightW + 'px';
      home.style.gap = '0px';
    }
  }
  handle.addEventListener('pointerdown', function (ev) {
    ev.preventDefault();
    var startX = ev.clientX;
    var startW = rightW;
    handle.classList.add('dragging');
    handle.setPointerCapture(ev.pointerId);
    function onMove(mv) {
      rightW = startW - (mv.clientX - startX);
      apply();
    }
    function onUp() {
      handle.classList.remove('dragging');
      handle.removeEventListener('pointermove', onMove);
      handle.removeEventListener('pointerup', onUp);
      try { localStorage.setItem('cs.home.rightW', String(rightW)); } catch (_e) {}
    }
    handle.addEventListener('pointermove', onMove);
    handle.addEventListener('pointerup', onUp);
  });
  window.addEventListener('resize', apply);
  apply();
})();

