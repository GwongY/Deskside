/* ---------------------------------------------------------------- study plan: timeline, item list, settings (every string from the API goes through textContent) */
var HKFMT = new Intl.DateTimeFormat('en-CA', {timeZone: HKT, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
function hkParts(iso) {
  var d = new Date(iso); if (isNaN(d)) return null;
  var p = {}; HKFMT.formatToParts(d).forEach(function (x) { p[x.type] = x.value; });
  return {day: p.year + '-' + p.month + '-' + p.day, min: (+p.hour) * 60 + (+p.minute)};
}
function dayKeyPlus(key, n) {
  var a = key.split('-'), d = new Date(Date.UTC(+a[0], +a[1] - 1, +a[2] + n));
  return d.getUTCFullYear() + '-' + String(d.getUTCMonth() + 1).padStart(2, '0') + '-' + String(d.getUTCDate()).padStart(2, '0');
}
function dayLabel(key) {
  var a = key.split('-'), d = new Date(Date.UTC(+a[0], +a[1] - 1, +a[2]));
  return {wd: d.toLocaleDateString('en-GB', {timeZone: 'UTC', weekday: 'short'}), dn: String(+a[2]), mo: d.toLocaleDateString('en-GB', {timeZone: 'UTC', month: 'short'})};
}
function hueOf(s) { var h = 7; s = String(s || ''); for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360; return h; }
function fmtH(h) { return String(Math.round((+h || 0) * 10) / 10); }
function hhmm(min) { return String(Math.floor(min / 60)).padStart(2, '0') + ':' + String(min % 60).padStart(2, '0'); }
function btn(text, cls) { var b = el('button', 'btn' + (cls ? ' ' + cls : ''), text); b.type = 'button'; return b; }

/* One timeline for the chat card and the Schedule view. opts.onBlock(block) makes study blocks buttons. */
function planTimeline(v, opts) {
  opts = opts || {};
  var n = Math.min(14, Math.max(1, v.horizon_days || 7)), start = hkParts(v.horizon_start), wrap = el('div');
  if (!start) return wrap;
  var days = [], i; for (i = 0; i < n; i++) days.push(dayKeyPlus(start.day, i));
  var first = {}; days.forEach(function (k, j) { first[k] = j; });
  var lo = 8 * 60, hi = 22 * 60, evs = [];
  (v.classes || []).forEach(function (c) { var a = hkParts(c.start), b = hkParts(c.end); if (a && b && a.day === b.day && first[a.day] !== undefined) evs.push({k: 'c', a: a, b: b, src: c}); });
  (v.blocks || []).forEach(function (c) { var a = hkParts(c.start), b = hkParts(c.end); if (a && b && a.day === b.day && first[a.day] !== undefined) evs.push({k: 'b', a: a, b: b, src: c}); });
  evs.forEach(function (e) { lo = Math.min(lo, Math.floor(e.a.min / 60) * 60); hi = Math.max(hi, Math.ceil(e.b.min / 60) * 60); });
  var HH = 24, H = (hi - lo) / 60 * HH, today = hkParts(new Date().toISOString());
  var sc = el('div', 'tl'); sc.tabIndex = 0; sc.setAttribute('aria-label', word('Study timeline', 'Timeline') + ', scrollable');
  var g = el('div', 'tl-grid'); g.style.setProperty('--n', n); sc.appendChild(g);
  g.appendChild(el('div', 'tl-h'));
  days.forEach(function (k) { var l = dayLabel(k), h = el('div', 'tl-h', l.wd); h.appendChild(el('b', null, l.dn + ' ' + l.mo)); g.appendChild(h); });
  var ax = el('div', 'tl-axis'); ax.style.height = H + 'px'; ax.setAttribute('aria-hidden', 'true');
  for (var m = lo; m <= hi; m += 120) { var sp = el('span', null, hhmm(m)); sp.style.top = (m - lo) / (hi - lo) * 100 + '%'; ax.appendChild(sp); }
  g.appendChild(ax);
  var cols = {};
  days.forEach(function (k) {
    var c = el('div', 'tl-col' + (today && today.day === k ? ' today' : '')); c.style.height = H + 'px'; c.style.setProperty('--hh', HH + 'px');
    cols[k] = c; g.appendChild(c);
  });
  function place(node, a, b, minH) {
    var top = (Math.max(a.min, lo) - lo) / (hi - lo) * 100, ht = Math.max((Math.min(b.min, hi) - Math.max(a.min, lo)) / (hi - lo) * 100, minH || 0);
    node.style.top = top + '%'; node.style.height = ht + '%';
  }
  evs.forEach(function (e) {
    var s = e.src, col = cols[e.a.day], when = hhmm(e.a.min) + ' to ' + hhmm(e.b.min), node;
    if (e.k === 'c') {
      node = el('div', 'tl-cls'); node.appendChild(el('span', null, s.label || 'Class')); node.setAttribute('role', 'img'); node.setAttribute('aria-label', 'Class ' + (s.label || '') + ', ' + when);
      node.title = 'Class ' + (s.label || '') + ', ' + when;
    } else {
      var lab = withCourse(s.course, s.title || 'Study') + ', ' + fmtDay(s.start) + ' ' + when + ', ' + (s.status || 'planned');
      if (opts.onBlock) { node = el('button', 'tl-blk' + ' ' + (s.status || '')); node.type = 'button'; node.setAttribute('aria-pressed', 'false'); node.onclick = function () { opts.onBlock(s, node); }; }
      else { node = el('div', 'tl-blk ' + (s.status || '')); node.setAttribute('role', 'img'); }
      node.setAttribute('aria-label', lab); node.title = lab;
      node.style.setProperty('--h', hueOf(s.course || s.title));
      if (e.b.min - e.a.min >= 40) node.textContent = s.course || s.title || '';
    }
    place(node, e.a, e.b, 2); col.appendChild(node);
  });
  (v.items || []).forEach(function (it) {
    var d = hkParts(it.due_at); if (!d || first[d.day] === undefined) return;
    var mk = el('div', 'tl-due'), pos = (d.min - lo) / (hi - lo) * 100;
    if (pos >= 99) mk.style.bottom = '0'; else mk.style.top = Math.max(0, pos) + '%';
    var lab = 'Deadline: ' + withCourse(it.course, it.title) + ', ' + fmtWhen(it.due_at);
    mk.setAttribute('role', 'img'); mk.setAttribute('aria-label', lab); mk.title = lab;
    cols[d.day].appendChild(mk);
  });
  var mx = v.max_hours_per_day || 0;
  g.appendChild(el('div'));
  days.forEach(function (k) {
    var ld = (v.day_load || {})[k] || 0, bar = el('div', 'tl-load' + (mx && ld > mx + 1e-6 ? ' over' : ''));
    var f = el('i'); f.style.width = Math.min(100, mx ? ld / mx * 100 : 0) + '%'; bar.appendChild(f);
    bar.setAttribute('role', 'img'); bar.setAttribute('aria-label', fmtH(ld) + ' of ' + fmtH(mx) + ' hours planned on ' + k); g.appendChild(bar);
  });
  g.appendChild(el('div'));
  days.forEach(function (k) { var ld = (v.day_load || {})[k] || 0; g.appendChild(el('div', 'tl-lt', ld ? fmtH(ld) + '/' + fmtH(mx) + ' h' : '')); });
  wrap.appendChild(sc);
  var key = el('div', 'tl-key'); key.setAttribute('aria-hidden', 'true');
  key.appendChild(el('span', 'k-blk', word('Study block', 'Planned time'))); if (isStudent() || (v.classes || []).length) key.appendChild(el('span', null, 'Class')); key.appendChild(el('span', 'k-due', 'Deadline'));
  wrap.appendChild(key);
  return wrap;
}

function planItems(v, opts) {
  opts = opts || {};
  var w = el('div', 'items');
  (v.items || []).forEach(function (it) {
    var row = el('div', 'pl-item');
    row.appendChild(el('div', 't', withCourse(it.course, it.title)));
    var side = el('div', 'stepper num');
    if (opts.stepper) {
      var minus = btn('−'), plus = btn('+');
      minus.setAttribute('aria-label', 'Less time for ' + (it.title || 'this task') + ' (0.5 h)'); plus.setAttribute('aria-label', 'More time for ' + (it.title || 'this task') + ' (0.5 h)');
      var set = function (delta) {
        var h = Math.min(60, Math.max(0.5, Math.round(((+it.effort_hours || 0) + delta) * 2) / 2));
        minus.disabled = plus.disabled = true;
        fetch('/api/student/items/' + encodeURIComponent(it.item_id) + '/effort', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({hours: h})})
          .then(function (r) { return r.json().catch(function () { return {}; }); })
          .then(function (b) { if (b && b.ok === false) { sub.textContent = b.message || 'Could not change the estimate.'; minus.disabled = plus.disabled = false; } else ask('plan my week'); })
          .catch(function (e) { sub.textContent = 'Could not change the estimate: ' + e.message; minus.disabled = plus.disabled = false; });
      };
      minus.onclick = function () { set(-0.5); }; plus.onclick = function () { set(0.5); };
      side.appendChild(minus); side.appendChild(el('span', null, fmtH(it.effort_hours) + ' h')); side.appendChild(plus);
    } else side.appendChild(el('span', null, fmtH(it.effort_hours) + ' h'));
    row.appendChild(side);
    var sub = el('div', 'sub', 'Due ' + fmtWhen(it.due_at) + (it.time_known ? '' : ' (time not given)') + '. Estimated ' + fmtH(it.effort_hours) + ' h, planned ' + fmtH(it.planned_hours) + ' h' + (it.done_hours ? ', done ' + fmtH(it.done_hours) + ' h' : '') + (it.is_exam ? '. Exam' : '') + '.');
    row.appendChild(sub);
    if (it.shortfall_hours > 0) row.appendChild(el('div', 'warnline', fmtH(it.shortfall_hours) + " h don't fit before " + fmtWhen(it.due_at) + '. Free up time or raise the daily cap.'));
    w.appendChild(row);
  });
  return w;
}

function openAsk(text) {
  if (location.hash !== '#ask') location.hash = '#ask';
  route();
  if (getComputedStyle($('sheetbar')).display !== 'none' && !root.classList.contains('sheet-open')) $('sheetbar').click();
  ask(text);
}

function planCard(d) {
  if (!d.blocks) { var o = card((d.horizon_days || '') + word('-day study plan', '-day plan')); o.appendChild(el('pre', 'plan', d.markdown || '')); return o; }
  var c = card((d.horizon_days || 7) + word('-day study plan', '-day plan'));
  var sum = el('div', 'pl-sum'); sum.appendChild(el('span', 'num', fmtH(d.total_hours) + ' h planned'));
  sum.appendChild(el('span', 'tag ' + (d.status === 'approved' ? 'ok' : d.status === 'proposed' ? 'notice' : 'quiet'), d.status === 'approved' ? 'Approved' : d.status === 'proposed' ? 'Proposed, not in your calendar' : cap(d.status)));
  c.appendChild(sum);
  c.appendChild(planTimeline(d));
  if (!(d.items || []).length) c.appendChild(el('div', 'muted', 'Nothing with a deadline needs planning.'));
  else c.appendChild(planItems(d, {stepper: d.status === 'proposed'}));
  if (d.cancelled_blocks > 0) c.appendChild(el('div', 'muted small', 'Also removes ' + plural(d.cancelled_blocks, 'earlier block', 'earlier blocks') + ' from your calendar.'));
  var row = el('div', 'plan-btns');
  if (d.status === 'proposed' && d.blocks.some(function (b) { return b.status === 'planned'; })) {
    var add = btn('Add to calendar', 'primary'); add.prepend(icon('calendar'));
    add.onclick = function () { add.disabled = true; ask('Add study plan #' + d.plan_id + ' to my calendar'); };
    row.appendChild(add);
  }
  var rp = btn('Re-plan'); rp.onclick = function () { rp.disabled = true; ask('plan my week'); };
  row.appendChild(rp);
  var st = btn('Settings'); st.setAttribute('aria-label', word('Study', 'Plan') + ' settings (opens the Schedule view)');
  st.onclick = function () { S.focusStudySettings = true; if (location.hash === '#schedule') route(); else location.hash = '#schedule'; };
  row.appendChild(st); c.appendChild(row);
  return c;
}

function postJSON(path, body) {
  return fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})})
    .then(function (r) { return r.json().catch(function () { return {}; }).then(function (b) { if (!r.ok && !b.message) b.message = b.detail || ('HTTP ' + r.status); return b; }); });
}

function loadStudyPlan(body) {
  clear(body);
  getJSON('/api/study-plan').then(function (d) {
    var pick = el('div', 'pl-pick'); pick.setAttribute('aria-live', 'polite');
    function markDone(id, status, msgNode) {
      postJSON('/api/study-plan/blocks/' + encodeURIComponent(id) + '/' + status, {}).then(function (r) {
        if (r && r.ok === false) { msgNode.textContent = r.message || 'Could not update.'; return; }
        loadStudyPlan(body);
      }).catch(function (e) { msgNode.textContent = 'Could not update: ' + e.message; });
    }
    function actions(parent, id, label) {
      var lb = el('span', 'lbl', label), dn = btn('Done'), sk = btn('Skip');
      dn.onclick = function () { dn.disabled = sk.disabled = true; markDone(id, 'done', lb); };
      sk.onclick = function () { dn.disabled = sk.disabled = true; markDone(id, 'skipped', lb); };
      parent.appendChild(lb); parent.appendChild(dn); parent.appendChild(sk);
    }
    if (d.replan_notice) {
      var n = el('div', 'pl-notice'); n.setAttribute('role', 'status'); n.appendChild(el('span', null, d.replan_notice));
      var rp = btn('Re-plan', 'primary'); rp.onclick = function () { openAsk('plan my week'); }; n.appendChild(rp); body.appendChild(n);
    }
    if (d.approved && d.approved.blocks) {
      var v = d.approved, sum = el('div', 'pl-sum'); sum.appendChild(el('span', 'tag ok', 'Approved'));
      sum.appendChild(el('span', 'num', fmtH(v.total_hours) + ' h over ' + v.horizon_days + ' days')); body.appendChild(sum);
      body.appendChild(planTimeline(v, {onBlock: function (b, node) {
        $$('.tl-blk[aria-pressed="true"]').forEach(function (x) { x.setAttribute('aria-pressed', 'false'); });
        node.setAttribute('aria-pressed', 'true'); clear(pick);
        var label = withCourse(b.course, b.title) + ', ' + fmtWhen(b.start) + ' to ' + fmtTime(b.end) + ' (' + (b.status || 'planned') + ')';
        if (b.status === 'planned' || b.status === 'stale') actions(pick, b.id, label); else pick.appendChild(el('span', 'lbl muted', label));
      }}));
      body.appendChild(pick);
      if ((v.items || []).length) body.appendChild(planItems(v, {}));
    } else {
      body.appendChild(el('div', 'empty', word('No approved study plan yet. A plan puts study blocks around your classes, before each deadline.', 'No plan yet. A plan sets aside time before each deadline.') + ' Nothing is added to your calendar until you approve it.'));
      var pm = btn('Plan my week', 'primary'); pm.onclick = function () { openAsk('plan my week'); }; body.appendChild(pm);
    }
    var tg = el('h3', null, word('Today’s study', 'Today’s plan')); tg.style.cssText = 'margin-top:22px;font-size:20px;font-weight:600';
    body.appendChild(tg);
    if (!(d.today || []).length) body.appendChild(el('div', 'muted', word('No study blocks today.', 'Nothing planned for today.')));
    (d.today || []).forEach(function (b) {
      var row = el('div', 'pl-today'), label = fmtTime(b.start) + ' to ' + fmtTime(b.end) + ' ' + withCourse(b.course, b.title);
      if (b.status === 'planned' || b.status === 'stale') actions(row, b.id, label);
      else { row.appendChild(el('span', 'lbl', label)); row.appendChild(el('span', 'tag ' + (b.status === 'done' ? 'ok' : 'quiet'), cap(b.status))); }
      body.appendChild(row);
    });
    studySettings(body, d);
  }).catch(function (e) { loadError(body, e); });
}

var DAYKEYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'], DAYNAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
function labelled(text, input) { var l = el('label'); l.appendChild(el('span', null, text)); l.appendChild(input); return l; }
function studySettings(body, d) {
  var p = d.prefs || {}, h = el('h3', null, word('Study settings', 'Plan settings')); h.style.cssText = 'margin-top:26px;font-size:20px;font-weight:600'; h.tabIndex = -1; body.appendChild(h);
  if (S.focusStudySettings) { S.focusStudySettings = false; requestAnimationFrame(function () { h.scrollIntoView({block: 'start'}); h.focus({preventScroll: true}); }); }  // the plan card's Settings button
  var f = el('form', 'pl-form'); f.addEventListener('submit', function (e) { e.preventDefault(); });
  function field(type, v) { var i = el('input', 'field'); i.type = type; if (v !== undefined && v !== null) i.value = v; return i; }
  var ws = field('time', p.window_start), we = field('time', p.window_end), mh = field('number', p.max_hours_per_day);
  ws.step = we.step = 1800; mh.min = 0.5; mh.max = 12; mh.step = 0.5;
  var pr = el('select', 'field'); ['morning', 'afternoon', 'evening'].forEach(function (o) { var op = el('option', null, cap(o)); op.value = o; pr.appendChild(op); }); pr.value = p.prefer || 'morning';
  f.appendChild(labelled(word('Study from', 'From'), ws)); f.appendChild(labelled(word('Study until', 'Until'), we)); f.appendChild(labelled('Max hours a day', mh)); f.appendChild(labelled('Prefer', pr));
  var fs = el('fieldset', 'grp pl-days'); fs.appendChild(el('legend', null, word('Study days', 'Days'))); var dl = el('div', 'dl'), cbs = [];
  DAYKEYS.forEach(function (k, i) {
    var cb = el('input'); cb.type = 'checkbox'; cb.checked = (p.study_days || [0, 1, 2, 3, 4, 5, 6]).indexOf(i) >= 0; cbs.push(cb);
    var l = el('label'); l.appendChild(cb); l.appendChild(document.createTextNode(DAYNAMES[i])); dl.appendChild(l);
  });
  fs.appendChild(dl); f.appendChild(fs); body.appendChild(f);
  var msg = el('div', 'pl-msg'); msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  var save = btn('Save settings', 'primary');
  save.onclick = function () {
    var days = DAYKEYS.filter(function (k, i) { return cbs[i].checked; }).join(',');
    if (!days) { msg.textContent = 'Pick at least one day.'; return; }
    save.disabled = true;
    postJSON('/api/study-prefs', {window_start: ws.value, window_end: we.value, days: days, max_hours_per_day: parseFloat(mh.value), prefer: pr.value}).then(function (r) {
      msg.textContent = r.message || (r.ok ? 'Saved.' : 'Could not save.'); save.disabled = false;
    }).catch(function (e) { msg.textContent = 'Could not save: ' + e.message; save.disabled = false; });
  };
  var br = el('div', 'plan-btns'); br.appendChild(save); body.appendChild(br); body.appendChild(msg);
  if (!isStudent()) return;  // the class timetable is a school thing
  var th = el('h3', null, 'Class timetable'); th.style.cssText = 'margin-top:22px;font-size:20px;font-weight:600'; body.appendChild(th);
  var tt = d.timetable;
  body.appendChild(el('div', 'muted', tt ? plural(tt.event_count, 'class', 'classes') + ', uploaded ' + fmtDay(tt.uploaded_at) : 'No timetable uploaded. Upload an .ics file so study blocks avoid your classes.'));
  var fw = el('div', 'pl-file'), fi = el('input'); fi.type = 'file'; fi.accept = '.ics,text/calendar'; fi.setAttribute('aria-label', 'Upload class timetable (.ics)');
  var tm = el('div', 'pl-msg'); tm.setAttribute('role', 'status'); tm.setAttribute('aria-live', 'polite');
  fi.onchange = function () {
    var file = fi.files && fi.files[0]; if (!file) return;
    tm.textContent = 'Uploading...';
    file.arrayBuffer().then(function (buf) {
      return fetch('/api/timetable', {method: 'POST', headers: {'Content-Type': 'text/calendar'}, body: buf});
    }).then(function (r) { return r.json().catch(function () { return {}; }).then(function (b) { return {ok: r.ok, b: b}; }); })
      .then(function (r) { tm.textContent = r.ok ? (r.b.message || 'Saved.') : (r.b.detail || r.b.message || 'Upload failed.'); if (r.ok) setTimeout(function () { loadStudyPlan(body); }, 1200); })
      .catch(function (e) { tm.textContent = 'Upload failed: ' + e.message; });
  };
  fw.appendChild(fi); body.appendChild(fw); body.appendChild(tm);
}

