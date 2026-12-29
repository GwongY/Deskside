function loadMemory(host) {
  var s = sec(host, 'Memory', 'What I remember about you'), body = el('div'); s.appendChild(body);
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  function forgetBtn(kind, key, label) {
    var b = btn('Forget');
    b.setAttribute('aria-label', 'Forget ' + label);
    b.onclick = function () {
      confirmBox(body, {title: 'Forget this?', lines: ['I will forget ' + label + '. You can undo this from the timeline.'], label: 'Forget', onConfirm: function () {
        return sendJSON('POST', '/api/remembered/forget', {kind: kind, key: String(key)}).then(function (r) {
          status.textContent = r.message || ''; if (r.ok) render(); return r;
        });
      }});
    };
    return b;
  }
  function row(text, button) {
    var r = el('div', 'crow'); r.appendChild(el('span', null, text));
    if (button) { var bt = el('div', 'pd-btns'); bt.appendChild(button); r.appendChild(bt); }
    return r;
  }
  function block(title, rows) {
    var b = el('div', 'mydata-list'); b.appendChild(el('h3', null, title));
    if (!rows.length) b.appendChild(el('div', 'muted small', 'None.'));
    rows.forEach(function (r) { b.appendChild(r); });
    body.appendChild(b);
  }
  // optional mail (career talks, club events...) is the student's own choice; course and warning mail is never skipped
  function topicForm() {
    var f = el('form', 'crow'), inp = el('input', 'field'), bt = el('div', 'pd-btns'), keep = btn('Keep'), skip = btn('Skip');
    inp.type = 'text'; inp.maxLength = 40; inp.placeholder = 'Topic, such as career talks'; inp.setAttribute('aria-label', 'Mail topic to keep or skip');
    function save(choice) {
      if (!inp.value.trim()) { status.textContent = 'Type a topic first.'; inp.focus(); return; }
      keep.disabled = skip.disabled = true;
      sendJSON('POST', '/api/remembered/interest', {choice: choice, term: inp.value}).then(function (r) {
        status.textContent = r.message || ''; if (r.ok) render();
      }).catch(function () { status.textContent = 'Could not save. Try again.'; })
        .then(function () { keep.disabled = skip.disabled = false; });
    }
    keep.onclick = function () { save('keep'); }; skip.onclick = function () { save('skip'); };
    f.onsubmit = function (e) { e.preventDefault(); status.textContent = 'Choose Keep or Skip.'; };
    bt.appendChild(keep); bt.appendChild(skip); f.appendChild(inp); f.appendChild(bt);
    return f;
  }
  function pre(title, text) {
    var b = el('div', 'mydata-list'); b.appendChild(el('h3', null, title));
    var p = el('pre', 'small'); p.textContent = text || '(nothing)'; p.style.whiteSpace = 'pre-wrap'; b.appendChild(p);
    body.appendChild(b);
  }
  function render() {
    clear(body);
    getJSON('/api/remembered').then(function (d) {
      body.appendChild(el('div', 'muted small', d.rule || ''));
      body.appendChild(status);
      block('Profile', (d.profile || []).map(function (p) { return row(p.key.replace(/_/g, ' ') + ': ' + p.value, forgetBtn('profile', p.key, 'your ' + p.key.replace(/_/g, ' '))); }));
      block('Mail topics you keep or skip', [topicForm()].concat((d.interests.keep || []).map(function (t) { return row('Keep mail about: ' + t, forgetBtn('keep_term', t, '"' + t + '"')); })
        .concat((d.interests.skip || []).map(function (t) { return row('Skip mail about: ' + t, forgetBtn('skip_term', t, '"' + t + '"')); }))));
      block('Lessons and sender rules', (d.lessons || []).map(function (l) { return row('#' + l.id + ' ' + l.text, forgetBtn('lesson', l.id, 'lesson #' + l.id)); }));
      block('Saved contacts', (d.contacts || []).map(function (c) { return row((c.name ? c.name + ' ' : '') + c.address); }));
      var sp = d.study_prefs;
      block(word('Study preferences', 'Planning preferences'), sp ? [row(sp.window + ' on ' + sp.days + ', up to ' + sp.max_hours_per_day + ' h a day, ' + sp.block_minutes + '-minute blocks')] : []);
      block('Settings you changed', (d.overrides || []).map(function (o) { return row(o.name.replace(/_/g, ' ') + ': ' + String(o.value)); }));
      block('Sites', (d.sites || []).map(function (x) { return row(x.name + ' (' + x.kind + ')' + (x.enabled ? '' : ', off')); }));
      block('Personal details (masked)', (d.personal_details || []).map(function (x) { return row(x.label + ': ' + x.masked); }));
      var m = d.model_preview || {};
      body.appendChild(el('h3', null, 'What the model is told about you'));
      body.appendChild(el('div', 'muted small', m.note || ''));
      pre('In the mail-sorting instructions', m.owner_block);
      pre('Mail-sorting examples you approved', m.triage_lessons);
      pre('Item-type examples you approved', m.extract_lessons);
      body.appendChild(el('div', 'muted small', 'Contacts, sites and personal details are edited in My data and Settings.'));
    }).catch(function (e) { loadError(body, e); });
  }
  render();
  loadFacts(s, status);
}

/* Account vaults (docs/LOYAL_UPGRADES_SPEC.md B4). Forget asks first with the counts, then deletes for good. */
function loadAccountVaults(host) {
  var s = sec(host, 'Account vaults', 'One encrypted file per account'), body = el('div'); s.appendChild(body);
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  function render() {
    clear(body);
    getJSON('/api/accounts').then(function (d) {
      body.appendChild(el('div', 'muted small', (d.enabled ? 'On: ' : 'Off: ') + 'message text from each mail or portal account is kept in its own encrypted file. Forgetting an account deletes its file and key.' + (d.encryption ? '' : ' Encryption is not installed on this PC.')));
      body.appendChild(status);
      // turning on/off is a setting (a card shows old and new value); moving old mail and putting it back are here
      var vb = el('div', 'pd-btns');
      var tog = btn(d.enabled ? 'Turn off' : 'Turn on');
      tog.onclick = function () { openAsk(d.enabled ? 'turn off account vaults' : 'turn on account vaults'); };
      var pv = btn('Preview the move'), mv = btn('Move old mail', 'primary'), rb = btn('Put back');
      pv.onclick = function () {
        status.textContent = 'Counting...';
        getJSON('/api/accounts/move-preview').then(function (p) {
          var parts = Object.keys(p.per_account || {}).map(function (k) { return k + ': ' + p.per_account[k]; });
          status.textContent = 'Would move ' + plural(p.total, 'message', 'messages') + (parts.length ? ' (' + parts.join(', ') + ')' : '') + '. Nothing changed.';
        }).catch(function (e) { status.textContent = 'Could not count: ' + e.message; });
      };
      mv.onclick = function () {
        getJSON('/api/accounts/move-preview').then(function (p) {
          confirmBox(body, {title: 'Move ' + plural(p.total, 'message', 'messages') + ' into account vaults?',
            lines: ['A backup of the main database is saved first (data/backup).', 'Close the Discord bot first: it may be collecting mail.', 'You can put everything back with Put back.'],
            label: 'Move', onConfirm: function () {
              return sendJSON('POST', '/api/accounts/move', {confirm: true}).then(function (x) { status.textContent = x.message || ''; if (x.ok) render(); return x; });
            }});
        }).catch(function (e) { status.textContent = 'Could not count: ' + e.message; });
      };
      rb.onclick = function () {
        confirmBox(body, {title: 'Put all message text back into the main database?',
          lines: ['Vault files are deleted only if every message comes back.', 'Close the Discord bot first.'],
          label: 'Put back', onConfirm: function () {
            return sendJSON('POST', '/api/accounts/rollback', {confirm: true}).then(function (x) { status.textContent = x.message || ''; render(); return x; });
          }});
      };
      vb.appendChild(tog); vb.appendChild(pv); vb.appendChild(mv); vb.appendChild(rb); body.appendChild(vb);
      var list = d.accounts || []; if (!list.length) { empty(body, 'No account vaults yet.'); return; }
      list.forEach(function (a) {
        var r = el('div', 'crow');
        r.appendChild(el('span', null, a.label + ': ' + plural(a.bodies, 'message', 'messages') + ', ' + Math.max(1, Math.round(a.size_bytes / 1024)) + ' KB, ' + a.state + ', key ' + a.key));
        var b = btn('Forget this account');
        b.onclick = function () {
          sendJSON('POST', '/api/accounts/forget', {account: a.account, confirm: false}).then(function (p) {
            if (p.httpOk === false) { status.textContent = p.message || 'Could not check that.'; return; }
            var c = p.counts || {}, parts = Object.keys(c).filter(function (k) { return c[k]; }).map(function (k) { return c[k] + ' ' + k.replace(/_/g, ' '); });
            confirmBox(body, {title: 'Forget ' + p.label + '?', lines: ['This deletes ' + (parts.join(', ') || 'no stored rows') + ', and the vault file and its key. It cannot be undone.'], label: 'Forget', onConfirm: function () {
              return sendJSON('POST', '/api/accounts/forget', {account: a.account, confirm: true}).then(function (x) { status.textContent = x.message || ''; if (x.ok) render(); return x; });
            }});
          }).catch(function (e) { status.textContent = 'Could not check that: ' + e.message; });
        };
        var bt = el('div', 'pd-btns'); bt.appendChild(b); r.appendChild(bt); body.appendChild(r);
      });
    }).catch(function (e) { loadError(body, e); });
  }
  render();
}

function loadExperts(host) {
  var s = sec(host, 'Mail sorting expert', word('Campus experts', 'Trained helpers')), body = el('div'); s.appendChild(body);
  getJSON('/api/experts').then(function (d) {
    body.appendChild(el('div', 'muted small', 'Now: ' + (d.value === 'off' ? 'off (the base model does every step)' : d.value) + '. Each step names the expert file by its place in your model server\u2019s --lora list, counted from 0.'));
    var row = el('div', 'pd-row'), inp = el('input', 'field'); inp.type = 'text'; inp.value = d.value === 'off' ? 'triage:1' : d.value;
    inp.setAttribute('aria-label', 'Steps and expert numbers, e.g. triage:1');
    row.appendChild(el('label', null, 'Steps')); row.appendChild(inp); body.appendChild(row);
    var b = el('div', 'pd-btns'), on = btn('Use these experts', 'primary'), off = btn('Turn off');
    on.onclick = function () { openAsk('set campus experts to ' + inp.value.trim()); };
    off.onclick = function () { openAsk('set campus experts to off'); };
    b.appendChild(on); b.appendChild(off); body.appendChild(b);
    body.appendChild(el('div', 'muted small', 'A card in Ask shows the change before it is saved. Restart the app afterwards.'));
  }).catch(function (e) { loadError(body, e); });
}

