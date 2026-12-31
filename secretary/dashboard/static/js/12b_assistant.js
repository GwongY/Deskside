/* The chat's own record, what the assistant learned, how it behaves, scheduled tasks and the approval history.
   Every text goes in through textContent. */
function said(node) { node.setAttribute('role', 'status'); node.setAttribute('aria-live', 'polite'); return node; }
function change(url, body, status, done) {
  status.textContent = '';
  return sendJSON('POST', url, body).then(function (r) {
    if (!r.httpOk || r.ok === false) { status.textContent = r.detail || r.message || 'Not saved. Try again.'; return r; }
    if (done) done(r); return r;
  }).catch(function () { status.textContent = 'Not saved. Try again.'; });
}
function dayTime(iso) { return new Date(iso).toLocaleString([], {weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}); }

/* ---- chat: earlier messages come back when the app opens, and what arrived by itself is added ---- */
var chatSeen = 0;
function scheduledBubble(t) {
  var b = el('div', 'msg-bot seq'); rich(b, t.reply); b.insertBefore(el('div', 'muted small', 'Scheduled task. ' + t.said), b.firstChild); return b;
}
function startChatRecord() {
  getJSON('/api/chat/history').then(function (d) {
    var turns = d.turns || [], first = log.firstChild;
    turns.forEach(function (t) { chatSeen = Math.max(chatSeen, t.id); });
    if (turns.length) {
      var head = el('div', 'chat-past seq'), wipe = btn('Clear chat', 'small');
      head.appendChild(el('span', 'muted small', 'Earlier messages. They stay on this PC for ' + d.kept_days + ' days.'));
      wipe.onclick = function () {
        confirmBox(head, {title: 'Clear the chat?', lines: ['All messages kept here are deleted. This cannot be undone.'], label: 'Clear', onConfirm: function () {
          return sendJSON('POST', '/api/chat/clear', {}).then(function (r) { if (r.ok) { clear(log); S.chatHistory = []; add(el('div', 'msg-bot seq', 'The chat is cleared.')); } return r; });
        }});
      };
      head.appendChild(wipe); log.insertBefore(head, first);
      turns.forEach(function (t) {
        if (t.via === 'scheduled') { log.insertBefore(scheduledBubble(t), first); return; }
        log.insertBefore(el('div', 'msg-user', t.said), first);
        var b = el('div', 'msg-bot'); rich(b, t.reply); log.insertBefore(b, first);
      });
      var hello = $('chat-hello'); if (hello) hello.remove();
      log.scrollTop = log.scrollHeight;
    }
  }).catch(function () {}).then(function () { setInterval(chatNews, 45000); });
}
function chatNews() {
  if (S.chatBusy) return;
  sendJSON('POST', '/api/chat/news', {after: chatSeen}).then(function (d) {
    (d.turns || []).forEach(function (t) { chatSeen = Math.max(chatSeen, t.id); add(scheduledBubble(t)); });
    if (d.learned) {
      var n = add(el('div', 'msg-bot notice-note seq', 'I remembered ' + plural(d.learned, 'new thing', 'new things') + ' about you. ')), b = btn('See and change', 'small');
      b.onclick = function () { openSettingsSection('Memory'); }; n.appendChild(b);
    }
  }).catch(function () {});
}

/* ---- Settings, Memory: facts learned from chats, mail and the calendar ---- */
var FROM = {you: 'You added it', chat: 'You said it', mail: 'From your mail, not checked', calendar: 'From your calendar'};
function loadFacts(host, status) {
  var box = el('div', 'mydata-list'); host.insertBefore(box, host.children[1] || null);
  function save(body) { return change('/api/memory-facts', body, status, render); }
  function render() {
    getJSON('/api/memory-facts').then(function (d) {
      clear(box); box.appendChild(el('h3', null, 'Things I learned'));
      box.appendChild(el('div', 'muted small', 'I pick these up when it is quiet, word for word, and use them as background only. Health, ID numbers, passwords, links and long numbers are never kept.'));
      [['chat', 'Learn from our chats'], ['mail', 'Learn from mail that looks safe'], ['calendar', 'Learn from my calendar']].forEach(function (x) {
        var l = el('label', 'crow'), c = el('input'); c.type = 'checkbox'; c.checked = !!d.sources[x[0]];
        c.onchange = function () { save({do: 'source', source: x[0], on: c.checked}); };
        l.appendChild(el('span', null, x[1])); l.appendChild(c); box.appendChild(l);
      });
      d.facts.forEach(function (f) {
        var r = el('div', 'crow'), left = el('span', null, f.text), b = el('div', 'pd-btns'), ed = btn('Edit'), no = btn('Forget');
        left.style.minWidth = '0';
        b.style.flexShrink = '0'; b.style.flexWrap = 'nowrap';
        left.appendChild(el('div', 'muted small', (FROM[f.origin] || '') + (f.origin === 'mail' && f.source_label ? ' (' + f.source_label.replace(/^mail from (?:outlook:)?/, '') + ')' : '')));
        ed.setAttribute('aria-label', 'Edit: ' + f.text); no.setAttribute('aria-label', 'Forget: ' + f.text);
        ed.onclick = function () { box.replaceChild(line(f.text, 'Save', function (t) { save({do: 'edit', id: f.id, text: t}); }), r); };
        no.onclick = function () { no.disabled = true; save({do: 'forget', id: f.id}); };
        b.appendChild(ed); b.appendChild(no); r.appendChild(left); r.appendChild(b); box.appendChild(r);
      });
      if (!d.facts.length) box.appendChild(el('div', 'muted small', 'Nothing yet.'));
      box.appendChild(line('', 'Remember', function (t) { save({do: 'add', text: t}); }));
      if (d.facts.length > 1) {
        var all = btn('Forget everything here');
        all.onclick = function () { confirmBox(box, {title: 'Forget everything here?', lines: ['All ' + d.facts.length + ' lines are deleted. This cannot be undone.'], label: 'Forget all', onConfirm: function () { return save({do: 'forget all'}); }}); };
        box.appendChild(all);
      }
    }).catch(function (e) { loadError(box, e); });
  }
  function line(text, label, done) {
    var f = el('form', 'crow'), i = el('input', 'field'), b = btn(label); i.maxLength = 200; i.value = text; i.placeholder = typeof tr === 'function' ? tr('Such as: I study best in the morning') : 'Such as: I study best in the morning';
    i.setAttribute('aria-label', 'Something to remember'); b.type = 'submit';
    f.onsubmit = function (e) { e.preventDefault(); if (i.value.trim()) done(i.value); }; f.appendChild(i); f.appendChild(b); return f;
  }
  render();
}

/* ---- Settings, How I behave ---- */
function loadAboutAi(host) {
  var s = sec(host, 'How I behave', 'My name, my character and my habits'), body = el('div'), status = said(el('div', 'pl-msg'));
  s.appendChild(body); s.appendChild(status);
  getJSON('/api/about-ai').then(function (d) {
    [['ai_name', 'Name'], ['ai_character', 'Character'], ['ai_persona', 'Habits']].forEach(function (x) {
      var key = x[0], f = el('form', 'about-ai'), l = el('label', null, x[1]), i = el(key === 'ai_name' ? 'input' : 'textarea', 'field'), b = btn('Save'), old = btn('Put the original back');
      i.maxLength = d.longest[key]; i.value = d.parts[key]; if (i.tagName === 'TEXTAREA') i.rows = key === 'ai_persona' ? 7 : 3;
      l.appendChild(el('div', 'muted small', d.about[key])); l.appendChild(i); b.type = 'submit';
      function save(text) { change('/api/about-ai', {part: key, text: text}, status, function (r) { i.value = r.text; status.textContent = 'Saved.'; }); }
      f.onsubmit = function (e) { e.preventDefault(); save(i.value); }; old.onclick = function () { save(''); };
      var row = el('div', 'pd-btns'); row.appendChild(b); row.appendChild(old); f.appendChild(l); f.appendChild(row); body.appendChild(f);
    });
    body.appendChild(el('div', 'muted small', 'This changes how I talk. It never changes what I may do or what I ask you first.'));
  }).catch(function (e) { loadError(body, e); });
}

/* ---- Schedule, Tasks ---- */
var DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
function loadScheduled(host) {
  var intro = el('div', 'muted', 'At a set time I remind you, or look something up and tell you in the chat. I only read: I never send, change or press anything for a task. The app or its background part must be running.');
  var list = el('div'), status = said(el('div', 'pl-msg')), form = el('div'); host.appendChild(intro); host.appendChild(list); host.appendChild(status); host.appendChild(form);
  function save(body, done) { return change('/api/scheduled', body, status, function () { render(); if (done) done(); }); }
  function render() {
    getJSON('/api/scheduled').then(function (d) {
      clear(list);
      if (!d.tasks.length) list.appendChild(el('div', 'muted', 'No tasks yet.'));
      d.tasks.forEach(function (t) {
        var r = el('div', 'crow'), left = el('span', null, t.text), b = el('div', 'pd-btns'), off = t.status === 'paused', p = btn(off ? 'Resume' : 'Pause'), ed = btn('Edit'), del = btn('Delete');
        left.appendChild(el('div', 'muted small', t.when + (t.kind === 'ask' ? ', look it up' : ', remind me') + (off ? '. Paused.' : t.next_at ? '. Next: ' + dayTime(t.next_at) + '.' : '')));
        if (t.last_run) left.appendChild(el('div', 'muted small', 'Last time, ' + dayTime(t.last_run) + ': ' + t.last_text.slice(0, 160)));
        [p, ed, del].forEach(function (x) { x.setAttribute('aria-label', x.textContent + ': ' + t.text); b.appendChild(x); });
        p.onclick = function () { save({do: off ? 'resume' : 'pause', id: t.id}); };
        ed.onclick = function () { draw(t); form.scrollIntoView({block: 'nearest'}); };
        del.onclick = function () { confirmBox(list, {title: 'Delete this task?', lines: [t.text], label: 'Delete', onConfirm: function () { return save({do: 'delete', id: t.id}); }}); };
        r.appendChild(left); r.appendChild(b); list.appendChild(r);
      });
    }).catch(function (e) { loadError(list, e); });
  }
  function draw(t) {
    clear(form);
    var f = el('form', 'task-form'), what = el('input', 'field'), kind = el('select', 'field'), at = el('input', 'field'), days = el('div', 'task-days'), row = el('div', 'pd-btns'), go = btn(t ? 'Save' : 'Add', 'primary');
    f.appendChild(el('h3', null, t ? 'Change the task' : 'New task'));
    what.maxLength = 300; what.placeholder = word('What is due this week?', 'What is on today?'); what.setAttribute('aria-label', 'What to do'); what.value = t ? t.text : '';
    [['ask', 'Look it up and tell me'], ['remind', 'Remind me']].forEach(function (k) { var o = el('option', null, k[1]); o.value = k[0]; kind.appendChild(o); });
    kind.setAttribute('aria-label', 'Kind of task'); kind.value = t ? t.kind : 'ask'; at.type = 'time'; at.setAttribute('aria-label', 'Time'); at.value = t ? t.at : '08:30';
    days.setAttribute('role', 'group'); days.setAttribute('aria-label', 'Days');
    DAY_NAMES.forEach(function (n, i) { var l = el('label'), c = el('input'); c.type = 'checkbox'; c.value = i; c.checked = t ? t.days.indexOf(i) >= 0 : true; l.appendChild(c); l.appendChild(document.createTextNode(' ' + n)); days.appendChild(l); });
    go.type = 'submit'; row.appendChild(go);
    if (t) { var no = btn('Cancel'); no.onclick = function () { draw(null); }; row.appendChild(no); }
    f.onsubmit = function (e) {
      e.preventDefault();
      var on = $$('input', days).filter(function (c) { return c.checked; }).map(function (c) { return Number(c.value); });
      save({do: 'save', id: t ? t.id : null, text: what.value, kind: kind.value, at: at.value, days: on}, function () { draw(null); });
    };
    [what, kind, at, days, row].forEach(function (x) { f.appendChild(x); }); form.appendChild(f);
  }
  render(); draw(null);
}

/* ---- Privacy, approval history ---- */
function loadApprovalHistory(host) {
  var h = el('div', 'sec-head'), list = el('div'), more = btn('Show older'), last = null; h.appendChild(el('h3', null, 'Approval history')); host.appendChild(h);
  host.appendChild(el('div', 'muted small', 'Every card you said yes or no to, since this version. What I did without a card is under Settings, What I did.'));
  host.appendChild(list); host.appendChild(more); more.hidden = true;
  function load() {
    getJSON('/api/approval-history' + (last ? '?before=' + last : '')).then(function (d) {
      if (!last && !d.rows.length) list.appendChild(el('div', 'muted small', 'Nothing yet.'));
      d.rows.forEach(function (x) {
        var r = el('div', 'crow'), left = el('span', null, x.summary);
        left.appendChild(el('div', 'muted small', dayTime(x.ts) + (x.via === 'discord' ? ', on Discord' : '')));
        r.appendChild(left); r.appendChild(el('span', 'tag ' + (x.decision === 'approved' ? 'ok' : 'quiet'), {approved: 'You approved', declined: 'You said no', expired: 'Ran out of time'}[x.decision]));
        list.appendChild(r); last = x.id;
      });
      more.hidden = !d.more;
    }).catch(function (e) { loadError(list, e); });
  }
  more.onclick = load; load();
}
