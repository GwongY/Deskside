/* ---------------------------------------------------------------- data panels: Schedule, Vault, Settings */
function sec(parent, title, tagText, tagCls) {
  var s = el('div', 'sec'), h = el('div', 'sec-head'); h.appendChild(el('h2', null, title));
  if (tagText) h.appendChild(el('span', 'tag ' + (tagCls || 'quiet'), tagText));
  s.appendChild(h); parent.appendChild(s); return s;
}
function table(cols, rows, parent) {
  var w = el('div', 'tscroll'); w.tabIndex = 0; w.setAttribute('aria-label', 'Table, scrollable');
  var t = el('table', 't'), hd = el('tr');
  cols.forEach(function (c) { hd.appendChild(el('th', null, c[0])); });
  t.appendChild(hd);
  rows.forEach(function (r) {
    var tr = el('tr');
    cols.forEach(function (c) {
      var v = r[c[1]]; if (c[2]) v = c[2](v, r);
      tr.appendChild(el('td', null, v === null || v === undefined || v === '' ? '-' : v));
    });
    t.appendChild(tr);
  });
  w.appendChild(t); parent.appendChild(w);
}
/* A "Show more" button with a hidden box under it: the box is returned so sections can go into it. */
function moreBlock(host, showText, hideText, hint) {
  var wrap = el('div', 'adv'), b = el('button', 'btn adv-toggle', showText), h = el('div', 'muted small', hint), box = el('div');
  b.type = 'button'; b.setAttribute('aria-expanded', 'false'); box.hidden = true;
  b.onclick = function () { var on = box.hidden; box.hidden = !on; b.textContent = on ? hideText : showText; b.setAttribute('aria-expanded', String(on)); h.hidden = on; };
  wrap.appendChild(b); wrap.appendChild(h); host.appendChild(wrap); host.appendChild(box); return box;
}
function empty(parent, text) { parent.appendChild(el('div', 'empty', text)); }
function loadError(parent, e) { empty(parent, 'This part could not be loaded (' + (e && e.message ? e.message : 'error') + ').'); }

function loadSchedule() {
  var host = $('p-schedule'); clear(host);
  loadCalendar(host);
  var sp = sec(host, word('Study plan', 'Plan my time')), spBody = el('div'); sp.appendChild(spBody); loadStudyPlan(spBody);
  var cal = sec(host, 'Found in your mail and sites'), calBody = el('div'); cal.appendChild(calBody);
  getJSON('/api/calendar').then(function (d) {
    if (!d.upcoming.length) { empty(calBody, 'Nothing coming up.'); drawNotForYou(calBody, d.not_for_you); return; }
    var rows = el('div', 'rows');
    d.upcoming.forEach(function (u) {
      var row = el('div', 'row');
      var day = el('div', 'day num'); day.appendChild(document.createTextNode(new Date(u.due_at).toLocaleDateString('en-GB', {timeZone: HKT, weekday: 'short'})));
      day.appendChild(el('b', 'num', new Date(u.due_at).toLocaleDateString('en-GB', {timeZone: HKT, day: 'numeric'})));
      row.appendChild(day); row.appendChild(sourceTitle(withCourse(u.course, u.title), u.id));
      row.appendChild(el('div', 'meta', cap(u.type))); row.appendChild(el('div', 'time', noTime(u) ? '' : fmtTime(u.due_at)));
      if (u.type === 'deadline') sourceBlock({item_id: u.id, source_label: u.source_label, received_at: u.received_at, conflict_count: u.conflict_count, uncertainty: u.uncertainty}).forEach(function (n) { row.appendChild(n); });
      if (u.type === 'deadline' || u.type === 'event') {
        var pb = btn('Prepare this'), pbox = el('div'); pb.classList.add('row-act'); pbox.className = 'row-act'; pb.onclick = function () { showPrepared(pbox, 'item_id=' + encodeURIComponent(u.id)); };
        row.appendChild(pb); row.appendChild(pbox);
      }
      itemTools(u).forEach(function (n) { row.appendChild(n); });
      rows.appendChild(row);
    });
    calBody.appendChild(rows); drawNotForYou(calBody, d.not_for_you);
  }).catch(function (e) { loadError(calBody, e); });
  loadLife(host);
  var oppBody = el('div');  // scholarships and competitions: students only (the box stays off the page for others)
  if (isStudent()) sec(host, 'Opportunities').appendChild(oppBody);
  getJSON('/api/opportunities').then(function (d) {
    var list = d.opportunities || [];
    if (!list.length) { empty(oppBody, 'No open opportunities. They appear here when a mail announces one.'); return; }
    table([
      ['Name', 'name'], ['Organiser', 'organiser'],
      ['Deadline', 'deadline', function (v) { var d = new Date(v); return v && !isNaN(d) ? d.toLocaleDateString('en-GB', {timeZone: HKT, day: 'numeric', month: 'short'}) + ', ' + fmtTime(v) : ''; }],
      ['Fit', 'fit_score', function (v) { return typeof v === 'number' ? Math.round(v * 100) + '%' : ''; }],
      ['Status', 'status', function (v) { return cap(v || ''); }],
      ['Link', 'official_url']
    ], list, oppBody);
    var pw = el('div', 'plan-btns'), pbox = el('div');
    list.slice(0, 10).forEach(function (o) {
      var b = btn('Prepare: ' + String(o.name || '').slice(0, 40)); b.onclick = function () { showPrepared(pbox, 'opp_id=' + encodeURIComponent(o.id)); };
      pw.appendChild(b);
    });
    oppBody.appendChild(pw); oppBody.appendChild(pbox);
  }).catch(function (e) { loadError(oppBody, e); });
  var inbox = sec(host, 'Mail read'), inBody = el('div'); inbox.appendChild(inBody);
  getJSON('/api/inbox').then(function (d) {
    var kv = el('dl', 'kvl');
    [['Read', d.raw_items], ['Filtered out', d.filtered]].forEach(function (p) { kv.appendChild(el('dt', null, p[0])); kv.appendChild(el('dd', 'num', p[1])); });
    inBody.appendChild(kv);
    if (d.recent && d.recent.length) {
      var gap = el('div'); gap.style.height = '10px'; inBody.appendChild(gap);
      table([['Type', 'type', cap], ['Course', 'course'], ['Title', 'title'], ['Due', 'due_at', function (v) { return v ? fmtWhen(v) : ''; }], ['Status', 'status']].filter(function (c) { return isStudent() || c[1] !== 'course'; }), d.recent, inBody);
    }
  }).catch(function (e) { loadError(inBody, e); });
  if (isStudent() && typeof loadLectureTips === 'function') loadLectureTips(host);
}

/* Message warnings (docs/TRUST_UPGRADES_SPEC.md U3). Sender, subject, reasons and evidence come from the message:
   textContent only, and nothing here is a link (host names are plain text). "This is fine" is the owner's override
   for that one message: POST with X-Secretary-Request, audited on the server. */
function loadMailWarnings(host) {
  var ws = sec(host, 'Message warnings', null), body = el('div'); ws.appendChild(body);
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  function held(m) { return m.severity === 'high' || m.warnings.some(function (w) { return w.code === 'asks_to_email'; }); }
  function draw(d) {
    clear(body); body.appendChild(status);
    var mails = d.mails || [];
    var head = ws.querySelector('.sec-head'), old = head.querySelector('.tag'); if (old) old.remove();
    var high = mails.filter(function (m) { return m.severity === 'high'; }).length;
    head.appendChild(el('span', 'tag ' + (high ? 'danger' : mails.length ? 'notice' : 'ok'),
      mails.length ? plural(mails.length, 'message', 'messages') + (high ? ', ' + high + ' held back' : '') : 'None'));
    if (!mails.length) { empty(body, 'No message has a warning.'); return; }
    body.appendChild(el('div', 'muted small', 'I never open links or attachments. Host names below are plain text, not links.'));
    /* what is held back first and open; the lighter notes wait in one fold */
    var light = mails.filter(function (m) { return !held(m); }), fold = null;
    if (light.length) { fold = el('details', 'mw-light'); fold.appendChild(el('summary', null, plural(light.length, 'message', 'messages') + ' to be a little careful with')); }
    mails.filter(held).concat(light).forEach(function (m) {
      var card = el('div', 'mw-card' + (m.severity === 'high' ? ' high' : ''));
      card.appendChild(el('h3', null, m.title || '(no subject)'));
      card.appendChild(el('div', 'muted small', 'From ' + (m.sender || 'unknown sender')));
      m.warnings.forEach(function (w) {
        var line = el('div', 'mw-line');
        line.appendChild(el('span', 'tag ' + (w.severity === 'high' ? 'danger' : 'notice'), '\u26A0 ' + w.headline));
        line.appendChild(document.createTextNode(w.reason));
        card.appendChild(line);
        if (w.evidence) card.appendChild(el('div', 'muted small mw-evidence', w.evidence));
      });
      if (m.link_hosts && m.link_hosts.length) card.appendChild(el('div', 'muted small', 'Link hosts (not opened): ' + m.link_hosts.join(', ')));
      if (m.item_ids && m.item_ids.length && m.severity === 'high') card.appendChild(el('div', 'muted small', plural(m.item_ids.length, 'item', 'items') + ' from it are held back.'));
      var row = el('div', 'pd-btns'), fine = btn('This is fine');
      fine.setAttribute('aria-label', 'This is fine: ' + (m.title || 'this message'));
      fine.onclick = function () {
        fine.disabled = true; status.textContent = '';
        sendJSON('POST', '/api/mail-warnings/' + encodeURIComponent(m.raw_item_id) + '/dismiss', {confirm: true}).then(function (r) {
          if (r.httpOk === false) { status.textContent = r.message || 'Not done.'; fine.disabled = false; return; }
          status.textContent = r.message || 'Marked as fine.'; refresh();
        }).catch(function (e) { status.textContent = 'Could not do that: ' + e.message; fine.disabled = false; });
      };
      row.appendChild(fine);
      if (held(m)) {
        var keep = btn('Keep it hidden');
        keep.onclick = function () {
          fine.disabled = keep.disabled = true; status.textContent = '';
          sendJSON('POST', '/api/mail-warnings/' + encodeURIComponent(m.raw_item_id) + '/keep', {confirm: true}).then(function (r) {
            status.textContent = r.message || (r.httpOk ? 'It stays hidden.' : 'Not done.'); refresh();
          }).catch(function (e) { status.textContent = 'Could not do that: ' + e.message; fine.disabled = keep.disabled = false; });
        };
        row.appendChild(keep);
      }
      card.appendChild(row); (held(m) ? body : fold).appendChild(card);
    });
    if (fold) body.appendChild(fold);
  }
  function refresh() { getJSON('/api/mail-warnings').then(draw).catch(function (e) { clear(body); loadError(body, e); }); }
  refresh();
}

function loadVaultLock(host) {
  var s = sec(host, 'PIN lock'), body = el('div'); s.appendChild(body);
  function draw(d) {
    clear(body);
    var enabled = !!d.passphrase_enabled;
    var scopeLabel = d.scope === 'full' ? 'Full app' : 'Vault only (Home & Chat stay open)';
    var headTag = el('span', 'tag ' + (enabled ? 'ok' : 'quiet'), enabled ? (d.locked ? 'Locked' : 'Unlocked') : 'No PIN');
    var sh = s.querySelector('.sec-head'); var oldTag = sh.querySelector('.tag'); if (oldTag) oldTag.remove(); sh.appendChild(headTag);
    var facts = {
      'What it locks': enabled ? scopeLabel : 'Not set',
      'Messages and dates': d.campus_db_encrypted ? 'Encrypted' : 'Not encrypted (opens without PIN)',
      'Finance vault': d.finance_db_encrypted ? 'Encrypted' : 'Not created yet',
      'Auto-lock': enabled ? (d.auto_lock_minutes > 0 ? d.auto_lock_minutes + ' min idle' : 'Manual only (0)') : 'Off',
      'Bank files after reading': d.shred_drop === false ? 'Kept' : 'Erased',
      'Who can open the data folder': d.acl_hardened ? 'Only your user account' : 'The usual Windows rules'
    };
    body.appendChild(el('p', 'muted', enabled ? 'Your bank, health and personal details open only with your PIN.' : 'Anyone using this computer account can open your bank, health and personal details. A PIN stops that.'));
    var msg = el('div', 'pl-msg'); msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
    if (!enabled) {
      var box = moreBlock(body, 'Set a PIN', 'Not now');
      box.appendChild(el('p', 'muted small', 'Home, Schedule and chat stay open without it. Write the PIN down: if you forget it, nobody can get the locked data back.'));
      var f = el('form'); f.autocomplete = 'off'; f.style.display = 'grid'; f.style.gap = '8px'; f.style.marginTop = '10px';
      var p1 = el('input', 'field'); p1.type = 'password'; p1.inputMode = 'numeric'; p1.placeholder = 'PIN, 4 digits or more'; p1.setAttribute('aria-label', 'New PIN'); p1.autocomplete = 'new-password';
      var p2 = el('input', 'field'); p2.type = 'password'; p2.inputMode = 'numeric'; p2.placeholder = 'The same PIN again'; p2.setAttribute('aria-label', 'Confirm PIN'); p2.autocomplete = 'new-password';
      var mins = el('input', 'field'); mins.type = 'number'; mins.min = '0'; mins.max = '1440'; mins.value = String(d.auto_lock_minutes !== undefined ? d.auto_lock_minutes : 0); mins.setAttribute('aria-label', 'Auto-lock minutes (0 for manual)');
      var row = el('div', 'pd-btns'), go = btn('Lock with this PIN', 'primary'); go.type = 'submit';
      row.appendChild(go); f.appendChild(p1); f.appendChild(p2); f.appendChild(el('div', 'muted small', 'Lock by itself after this many minutes (0 = never):')); f.appendChild(mins); f.appendChild(row); box.appendChild(f); body.appendChild(msg);
      f.onsubmit = function (ev) {
        ev.preventDefault();
        if (p1.value.length < 4) { msg.textContent = 'Use at least 4 digits.'; return; }
        if (p1.value !== p2.value) { msg.textContent = 'PINs do not match.'; return; }
        go.disabled = true; msg.textContent = 'Locking…';
        sendJSON('POST', '/api/vault/lock/setup', {passphrase: p1.value, auto_lock_minutes: parseInt(mins.value || '0', 10), scope: 'vault'}).then(function (r) {
          p1.value = ''; p2.value = ''; go.disabled = false;
          if (!r.httpOk) { msg.textContent = r.message || 'Could not enable PIN lock.'; return; }
          lockScope = r.scope || 'vault'; updateLockBtn(r); draw(r);
        }).catch(function () { go.disabled = false; msg.textContent = 'Could not enable PIN lock.'; });
      };
    } else {
      var btns = el('div', 'pd-btns'); btns.style.marginTop = '10px';
      var lockNow = btn('Lock now', 'primary');
      lockNow.onclick = function () {
        lockNow.disabled = true;
        sendJSON('POST', '/api/vault/lock', {}).then(function (r) { lockNow.disabled = false; lockScope = r.scope || lockScope; updateLockBtn(r); if (r.locked && onVaultLocked) onVaultLocked(); });
      };
      btns.appendChild(lockNow); body.appendChild(btns);
      var chg = moreBlock(body, 'Change PIN', 'Hide PIN form');
      var cf = el('form'); cf.autocomplete = 'off'; cf.style.display = 'grid'; cf.style.gap = '8px';
      var oldp = el('input', 'field'); oldp.type = 'password'; oldp.inputMode = 'numeric'; oldp.placeholder = 'Current PIN'; oldp.setAttribute('aria-label', 'Current PIN');
      var newp = el('input', 'field'); newp.type = 'password'; newp.inputMode = 'numeric'; newp.placeholder = 'New PIN, 4 digits or more'; newp.setAttribute('aria-label', 'New PIN');
      var cm = el('input', 'field'); cm.type = 'number'; cm.min = '0'; cm.max = '1440'; cm.value = String(d.auto_lock_minutes !== undefined ? d.auto_lock_minutes : 0); cm.setAttribute('aria-label', 'Auto-lock minutes');
      var cgo = btn('Update PIN', 'primary'); cgo.type = 'submit';
      cf.appendChild(oldp); cf.appendChild(newp); cf.appendChild(el('div', 'muted small', 'Lock by itself after this many minutes (0 = never):')); cf.appendChild(cm); cf.appendChild(cgo); chg.appendChild(cf);
      cf.onsubmit = function (ev) {
        ev.preventDefault();
        if (newp.value.length < 4) { msg.textContent = 'New PIN must be at least 4 characters.'; return; }
        cgo.disabled = true; msg.textContent = 'Changing the PIN…';
        sendJSON('POST', '/api/vault/lock/change', {old_passphrase: oldp.value, new_passphrase: newp.value, auto_lock_minutes: parseInt(cm.value || '0', 10)}).then(function (r) {
          oldp.value = ''; newp.value = ''; cgo.disabled = false;
          if (!r.httpOk) { msg.textContent = r.message || 'Could not update PIN.'; return; }
          msg.textContent = 'PIN updated.'; draw(r);
        });
      };
      var dis = moreBlock(body, 'Turn off the PIN', 'Keep the PIN');
      dis.appendChild(el('p', 'muted small', 'Without a PIN, anyone using this computer account can open your bank, health and personal details.'));
      var df = el('form'); df.autocomplete = 'off'; df.style.display = 'grid'; df.style.gap = '8px';
      var dp = el('input', 'field'); dp.type = 'password'; dp.inputMode = 'numeric'; dp.placeholder = 'Current PIN'; dp.setAttribute('aria-label', 'Current PIN to disable');
      var dgo = btn('Turn off the PIN'); dgo.type = 'submit';
      df.appendChild(dp); df.appendChild(dgo); dis.appendChild(df);
      df.onsubmit = function (ev) {
        ev.preventDefault(); dgo.disabled = true; msg.textContent = 'Turning it off…';
        sendJSON('POST', '/api/vault/lock/disable', {passphrase: dp.value}).then(function (r) {
          dp.value = ''; dgo.disabled = false;
          if (!r.httpOk) { msg.textContent = r.message || 'Could not disable PIN lock.'; return; }
          lockScope = r.scope || 'vault'; updateLockBtn(r); draw(r);
        });
      };
      body.appendChild(msg);
    }
    kvl(facts, moreBlock(body, 'How it is protected', 'Hide'));
  }
  getJSON('/api/vault/lock').then(function (d) {
    lockScope = d.scope || 'vault';
    updateLockBtn(d);
    if (d.locked && onVaultLocked) { onVaultLocked(); return; }
    draw(d);
  }).catch(function (e) { loadError(body, e); });
}

function loadVault() {
  var host = $('p-vault'); clear(host);
  if (typeof loadHealthCard === 'function') loadHealthCard(host);
  var fin = sec(host, 'Money', 'Read only', 'quiet'), finBody = el('div'); fin.appendChild(finBody);
  getJSON('/api/finance').then(function (d) {
    if (!d.configured) { empty(finBody, 'The finance vault is not set up on this PC.' + (d.reason ? ' ' + d.reason : '')); return; }
    // plain words up front; the raw summary and vault fields go under "Show technical details"
    var sm = d.summary || {}, bills = sm.bills_due_7d || {}, an = sm.anomalies || {}, plain = {};
    if (sm.month) plain['Month'] = sm.month;
    if (sm.total_spend_hkd !== undefined) plain['Spent so far'] = 'HK$' + sm.total_spend_hkd;
    if (bills.count !== undefined) plain['Bills due in the next 7 days'] = bills.count + (bills.next_due_date ? ' (next on ' + bills.next_due_date + ')' : '');
    if (an.total !== undefined) plain['Unusual payments'] = an.total;
    plain['Last updated'] = sm.last_ingest_at ? fmtWhen(sm.last_ingest_at) : 'Not yet';
    kvl(plain, finBody);
    var raw = el('div'); kvl(sm, raw); if (d.vault) kvl(d.vault, raw);
    finTech.appendChild(sec(el('div'), 'Finance details')).appendChild(raw);
  }).catch(function (e) { loadError(finBody, e); });
  var finTech = el('div');

  var warnHost = el('div'); warnHost.id = 'mail-warnings'; host.appendChild(warnHost); loadMailWarnings(warnHost);
  if (S.toWarnings) { S.toWarnings = false; setTimeout(function () { warnHost.scrollIntoView({block: 'start'}); }, 400); }

  var notes = sec(host, 'Notes'), nBody = el('div'); notes.appendChild(nBody);
  loadVaultLock(host);
  var tech = moreBlock(host, 'Show technical details', 'Hide technical details', 'Messages held as suspicious, and developer info.');
  host = tech; host.appendChild(finTech);
  var qs = sec(host, 'Held back', null), qBody = el('div'); qs.appendChild(qBody);
  getJSON('/api/quarantine').then(function (d) {
    qs.querySelector('.sec-head').appendChild(el('span', 'tag ' + (d.items.length ? 'danger' : 'ok'), d.items.length ? plural(d.items.length, 'held back', 'held back') : 'None held'));
    if (!d.items.length) { empty(qBody, 'Nothing is held back.'); return; }
    qBody.appendChild(el('div', 'muted small', 'I never follow instructions found in these.'));
    table([['Id', 'id'], ['Type', 'type', cap], ['Course', 'course'], ['Title', 'title'], ['Created', 'created_at', function (v) { return v ? fmtWhen(v) : ''; }]].filter(function (c) { return isStudent() || c[1] !== 'course'; }), d.items, qBody);
  }).catch(function (e) { loadError(qBody, e); });

  var inp = el('input', 'field search'); inp.type = 'search'; inp.placeholder = 'Search your notes on this PC'; inp.setAttribute('aria-label', 'Search notes');
  var out = el('div'); nBody.appendChild(inp); nBody.appendChild(out);
  getJSON('/api/memory').then(function (d) { if (!d.indexed_notes) out.appendChild(el('div', 'muted', 'No notes are indexed yet.')); else out.appendChild(el('div', 'muted small', plural(d.indexed_notes, 'note', 'notes') + ' indexed.')); }).catch(function () {});
  var tmr = null;
  inp.addEventListener('input', function () {
    clearTimeout(tmr);
    tmr = setTimeout(function () {
      getJSON('/api/notes?q=' + encodeURIComponent(inp.value)).then(function (r) {
        clear(out);
        if (!r.hits.length) { if (inp.value) out.appendChild(el('div', 'muted', 'No matches.')); return; }
        table([['Title', 'title'], ['Path', 'path'], ['Text', 'snippet']], r.hits, out);
      }).catch(function (e) { clear(out); loadError(out, e); });
    }, 250);
  });

  var dev = sec(host, 'Dev', null), dBody = el('div'); dev.appendChild(dBody);
  getJSON('/api/dev').then(function (d) {
    if (d.configured === false) { empty(dBody, 'No developer repository configured.'); return; }
    kvl({Repo: d.repo_name, Branch: d.branch, 'Changed files': d.dirty_files, 'Last failed tests': d.last_failed_tests, 'To-do lines': d.todo_count, Error: d.error}, dBody);
    if (d.commits && d.commits.length) { var g = el('div'); g.style.height = '10px'; dBody.appendChild(g); table([['Commit', 'hash'], ['Subject', 'subject'], ['Date', 'date']], d.commits, dBody); }
  }).catch(function (e) { loadError(dBody, e); });
}

/* Personal details for filling forms: one input per key. The server returns masked values only; a value
   is typed here, saved by code and never shown again. Everything goes through textContent. */
function loadPersonalDetails(host) {
  var s = sec(host, 'Personal details'), body = el('div'); s.appendChild(body);
  body.appendChild(el('div', 'muted small', 'Used only to fill PDF forms on this PC. Stored in your private vault; the model never sees them, and only a masked form is shown here.'));
  var rows = el('div'); body.appendChild(rows);
  function row(d) {
    var r = el('div', 'pd-row'), lab = el('label', null, d.label), inp = el('input', 'field');
    inp.type = 'text'; inp.autocomplete = 'off'; inp.spellcheck = false; inp.maxLength = 120;
    inp.placeholder = d.saved ? 'Replace it (' + d.hint + ')' : d.hint;
    lab.appendChild(el('div', 'pd-saved', d.saved ? 'Saved: ' + d.masked : 'Not saved'));
    inp.setAttribute('aria-label', d.label);
    var bt = el('div', 'pd-btns'), save = btn('Save', 'primary'), del = btn('Delete'), msg = el('div', 'pl-msg');
    msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
    del.disabled = !d.saved; bt.appendChild(save); bt.appendChild(del);
    function done(res) {
      var detail = (res.body && (res.body.detail || res.body.message)) || '';
      if (!res.ok) { msg.textContent = detail || 'Could not save.'; save.disabled = false; del.disabled = !d.saved; return; }
      refresh(); // redraw from the server: the typed value is gone, only the masked form shows
    }
    save.onclick = function () {
      if (!inp.value.trim()) { msg.textContent = 'Type the value first.'; return; }
      save.disabled = del.disabled = true; msg.textContent = 'Saving...';
      fetch('/api/personal-details/' + encodeURIComponent(d.key), {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({value: inp.value})})
        .then(function (r) { return r.json().catch(function () { return {}; }).then(function (b) { inp.value = ''; return {ok: r.ok, body: b}; }); })
        .then(done).catch(function (e) { msg.textContent = 'Could not save: ' + e.message; save.disabled = false; });
    };
    del.onclick = function () {
      save.disabled = del.disabled = true;
      fetch('/api/personal-details/' + encodeURIComponent(d.key), {method: 'DELETE'})
        .then(function (r) { return r.json().catch(function () { return {}; }).then(function (b) { return {ok: r.ok, body: b}; }); })
        .then(done).catch(function (e) { msg.textContent = 'Could not delete: ' + e.message; del.disabled = false; });
    };
    r.appendChild(lab); r.appendChild(inp); r.appendChild(bt);
    var wrap = el('div'); wrap.appendChild(r); wrap.appendChild(msg); return wrap;
  }
  function refresh() {
    getJSON('/api/personal-details').then(function (d) {
      clear(rows); (d.details || []).forEach(function (x) { rows.appendChild(row(x)); });
    }).catch(function (e) { clear(rows); loadError(rows, e); });
  }
  refresh();
}

/* My data and What I did (docs/TRUST_UPGRADES_SPEC.md U2). Every export, delete or correct sends the header
   X-Secretary-Request: 1 and a JSON body, so another web page open in this browser cannot trigger it.
   Message text (sender names, titles, quotes) enters the page through textContent only. */
function sendJSON(method, path, body) {
  return fetch(path, {method: method, headers: {'Content-Type': 'application/json', 'X-Secretary-Request': '1'}, body: JSON.stringify(body || {})})
    .then(function (r) {
      if (r.status === 423 && onVaultLocked) onVaultLocked();
      return r.json().catch(function () { return {}; }).then(function (b) {
        b.httpOk = r.ok;
        if (!r.ok) b.message = typeof b.detail === 'string' ? b.detail : (b.message || ('Not accepted (HTTP ' + r.status + ')'));
        return b;
      });
    });
}

/* A confirm panel inside the page: says what will happen, lists counts, optionally wants a typed word. */
function confirmBox(host, opts) {
  var old = host.querySelector('.mydata-confirm'); if (old) old.remove();
  var box = el('div', 'card mydata-confirm'); box.setAttribute('role', 'alertdialog'); box.setAttribute('aria-label', opts.title);
  box.appendChild(el('h3', null, opts.title));
  (opts.lines || []).forEach(function (t) { box.appendChild(el('p', 'small', t)); });
  if (opts.build) opts.build(box);
  var typed = null;
  if (opts.word) {
    typed = el('input', 'field'); typed.type = 'text'; typed.autocomplete = 'off'; typed.spellcheck = false;
    typed.setAttribute('aria-label', 'Type ' + opts.word + ' to confirm'); typed.placeholder = 'Type ' + opts.word;
    box.appendChild(typed);
  }
  var row = el('div', 'pd-btns'), go = btn(opts.label || 'Confirm', 'primary'), no = btn('Cancel'), msg = el('div', 'pl-msg');
  msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  no.onclick = function () { box.remove(); };
  go.onclick = function () {
    if (opts.word && typed.value !== opts.word) { msg.textContent = 'Type ' + opts.word + ' exactly (capital letters).'; return; }
    go.disabled = no.disabled = true; msg.textContent = 'Working...';
    Promise.resolve(opts.onConfirm(typed ? typed.value : '')).then(function (r) {
      if (r && r.httpOk === false) { msg.textContent = r.message || 'Not done.'; go.disabled = no.disabled = false; return; }
      box.remove();
    }).catch(function (e) { msg.textContent = 'Could not do that: ' + e.message; go.disabled = no.disabled = false; });
  };
  row.appendChild(go); row.appendChild(no); box.appendChild(row); box.appendChild(msg);
  host.insertBefore(box, host.firstChild.nextSibling || null);
  go.focus();
  return box;
}

/* 'Prepare this' (docs/LOYAL_UPGRADES_SPEC.md B3): one card, one row per prepared step. Approve sends the step's own
   chat words, so each step opens the same card it would if asked by hand. Nothing here submits, uploads or signs. */
function showPrepared(box, params) {
  clear(box); box.appendChild(el('div', 'muted small', 'Preparing…'));
  getJSON('/api/prepare?' + params).then(function (b) {
    clear(box);
    var c = el('div', 'pl-item'); c.appendChild(el('div', 't', 'Prepared for you: ' + (b.title || '')));
    (b.steps || []).forEach(function (st) {
      var r = el('div', 'sub'); r.appendChild(el('b', null, st.title + '. ')); r.appendChild(document.createTextNode(st.detail));
      (st.quotes || []).forEach(function (q) { var qq = el('div', 'small muted'); qq.appendChild(el('q', null, q)); r.appendChild(qq); });
      if (st.status === 'ready' && st.command) {
        var a = btn('Approve'); a.style.marginLeft = '6px';
        a.onclick = function () { a.disabled = true; openAsk(st.command); };
        r.appendChild(a);
      } else if (st.status === 'not_possible') r.appendChild(el('span', 'tag quiet', 'Not possible'));
      else r.appendChild(el('span', 'tag notice', 'Your step'));
      c.appendChild(r);
    });
    c.appendChild(el('div', 'small muted', b.stays_with_you || ''));
    box.appendChild(c);
  }).catch(function (e) { clear(box); loadError(box, e); });
}

