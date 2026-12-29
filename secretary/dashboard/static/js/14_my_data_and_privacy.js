function loadMyData(host) {
  var s = sec(host, 'My data', 'On this PC'), body = el('div'); s.appendChild(body);
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  function say(t) { status.textContent = t || ''; }

  function askDelete(scope, key, title, extraLine) {
    say('');
    sendJSON('POST', '/api/my-data/delete', {scope: scope, key: String(key), confirm: false}).then(function (p) {
      if (p.httpOk === false) { say(p.message); return; }
      var lines = ['This will delete ' + p.label + ': ' + p.counts_line + '. It cannot be undone.'];
      if (p.mutes_sender) lines.push('That sender will be skipped from now on.');
      if (extraLine) lines.push(extraLine);
      confirmBox(body, {title: title, lines: lines, label: 'Delete', onConfirm: function () {
        return sendJSON('POST', '/api/my-data/delete', {scope: scope, key: String(key), confirm: true}).then(function (r) {
          if (r.httpOk) { say(r.message || 'Deleted.'); render(); }
          return r;
        });
      }});
    }).catch(function (e) { say('Could not check that: ' + e.message); });
  }

  function listBlock(title, rows, line) {
    var b = el('div', 'mydata-list'); b.appendChild(el('h3', null, title));
    if (!rows.length) b.appendChild(el('div', 'muted small', 'None.'));
    rows.forEach(function (r) { b.appendChild(line(r)); });
    return b;
  }
  function rowWith(text, buttons) {
    var r = el('div', 'crow'); r.appendChild(el('span', null, text));
    var bt = el('div', 'pd-btns'); buttons.forEach(function (b) { bt.appendChild(b); }); r.appendChild(bt); return r;
  }

  function draw(d) {
    clear(body);
    body.appendChild(el('div', 'muted small', 'What is stored on this PC about you. Correct it, download it, or delete it. Nothing here leaves this PC.'));
    body.appendChild(status);
    var t = d.totals || {};
    body.appendChild(el('div', 'muted small', plural(t.messages || 0, 'message', 'messages') + ', ' + plural(t.items || 0, 'item', 'items') + ' and ' + plural(t.opportunities || 0, 'opportunity', 'opportunities') + ' stored. ' + (d.groups && d.groups[0] ? d.groups[0].retention : '')));

    (d.groups || []).forEach(function (g) {
      var r = el('div', 'crow'), left = el('span', null, g.label + ': ' + plural(g.messages, 'message', 'messages') + ', ' + plural(g.items, 'item', 'items') + ', ' + plural(g.opportunities, 'opportunity', 'opportunities'));
      r.appendChild(left);
      r.appendChild(el('span', 'muted small num', (g.oldest ? fmtShortDay(g.oldest) : '-') + ' to ' + (g.newest ? fmtShortDay(g.newest) : '-')));
      body.appendChild(r);
    });
    if (d.timetable && d.timetable.uploaded) body.appendChild(el('div', 'muted small', 'Timetable: ' + plural(d.timetable.events, 'class', 'classes') + ' uploaded.'));

    // senders: forget everything from one
    body.appendChild(listBlock('Forget a sender', d.senders || [], function (x) {
      var b = btn('Forget'); b.setAttribute('aria-label', 'Forget everything from ' + x.sender);
      b.onclick = function () { askDelete('source', x.source_id, 'Forget everything from this sender?'); };
      return rowWith(x.sender + ' (' + plural(x.messages, 'message', 'messages') + ')', [b]);
    }));

    // items: correct the title or course, or delete one
    body.appendChild(listBlock('Items (correct or delete)', d.recent_items || [], function (it) {
      var wrap = el('div'), editBtn = btn('Edit'), delBtn = btn('Delete');
      var row = rowWith('#' + it.id + ' ' + withCourse(it.course, it.title), [editBtn, delBtn]);
      var form = el('div', 'pd-row'); form.hidden = true;
      var ti = el('input', 'field'), co = el('input', 'field'), save = btn('Save', 'primary'), m = el('div', 'pl-msg');
      ti.value = it.title; co.value = it.course || ''; ti.maxLength = co.maxLength = 120;
      ti.setAttribute('aria-label', 'Title of item ' + it.id); co.setAttribute('aria-label', 'Course of item ' + it.id);
      co.placeholder = 'Course code (optional)';
      form.appendChild(ti); form.appendChild(co); form.appendChild(save);
      editBtn.onclick = function () { form.hidden = !form.hidden; };
      save.onclick = function () {
        save.disabled = true; m.textContent = 'Saving...';
        sendJSON('PATCH', '/api/items/' + encodeURIComponent(it.id), {title: ti.value, course: co.value}).then(function (r) {
          m.textContent = r.httpOk ? 'Saved.' : r.message; save.disabled = false; if (r.httpOk) { say('Saved.'); refreshDeadlineViews(); render(); }
        }).catch(function (e) { m.textContent = 'Could not save: ' + e.message; save.disabled = false; });
      };
      delBtn.onclick = function () { askDelete('item', it.id, 'Delete this item?'); };
      wrap.appendChild(row); wrap.appendChild(form); wrap.appendChild(m); return wrap;
    }));

    // contacts
    body.appendChild(listBlock('Saved contacts', d.contacts || [], function (c) {
      var b = btn('Delete'); b.setAttribute('aria-label', 'Delete contact ' + c.name);
      b.onclick = function () { askDelete('contact', c.address, 'Delete this contact?'); };
      return rowWith(c.name + ' <' + c.address + '>', [b]);
    }));

    // profile, interests, personal details: the existing editors
    var pk = el('div', 'crow'); pk.appendChild(el('span', null, 'Profile: ' + plural((d.profile_keys || []).length, 'saved field', 'saved fields') + (d.profile_keys && d.profile_keys.length ? ' (' + d.profile_keys.join(', ') + ')' : '')));
    var pb = btn('Edit in Ask'); pb.onclick = function () { openAsk('show my profile'); }; pk.appendChild(pb); body.appendChild(pk);
    var ik = el('div', 'crow'); ik.appendChild(el('span', null, 'Interests, skip lists and routine'));
    var ib = btn('Edit in Ask'); ib.onclick = function () { openAsk('what is my routine'); }; ik.appendChild(ib); body.appendChild(ik);
    var v = d.vault || {}, pd = v.personal_details || [];
    var pr = el('div', 'crow'); pr.appendChild(el('span', null, v.available === false ? 'Personal details: the private vault is not open.' : 'Personal details: ' + plural(pd.length, 'saved', 'saved') + (pd.length ? ' (' + pd.map(function (x) { return x.label + ' ' + x.masked; }).join(', ') + ')' : '')));
    var pdb = btn('Edit above'); pdb.onclick = function () {
      var h = Array.prototype.filter.call(document.querySelectorAll('#p-settings .sec-head h2'), function (x) { return x.textContent === 'Personal details'; })[0];
      if (h) h.scrollIntoView({block: 'start'});
    }; pr.appendChild(pdb); body.appendChild(pr);
    if (v.statements) body.appendChild(el('div', 'muted small', 'Bank statements in the vault: ' + plural(v.statements.files, 'file', 'files') + ', ' + plural(v.statements.transactions, 'transaction', 'transactions') + ' (aggregates only on screen).'));
    if (v.health && v.health.rows) {
      var hr = el('div', 'crow');
      hr.appendChild(el('span', null, 'Health summaries: ' + plural(v.health.days, 'day', 'days') + ' stored in the encrypted vault.'));
      var hb = btn('Delete my health data');
      hb.onclick = function () { askDelete('health', 'all', 'Delete my health data?', 'This app never deletes your export file. The file is not encrypted, so you can delete it once imported.'); };
      hr.appendChild(hb);
      body.appendChild(hr);
    }
    if (d.study_plans && d.study_plans.length) body.appendChild(el('div', 'muted small', 'Study plans: ' + d.study_plans.length + ' (latest is ' + d.study_plans[0].status + ').'));

    // notes
    var n = d.notes || {}, nr = el('div', 'crow');
    nr.appendChild(el('span', null, n.configured ? 'Notes folder "' + (n.folder || '') + '": ' + plural(n.files, 'file', 'files') + ' indexed' : 'Notes: no folder set up'));
    if (n.files) { var nb = btn('Delete index'); nb.onclick = function () { askDelete('notes_index', 'all', 'Delete the notes index?', 'Your notes files are not touched.'); }; nr.appendChild(nb); }
    body.appendChild(nr);

    // export and delete everything
    var act = el('div', 'pd-btns'); act.style.marginTop = '14px';
    var ex = btn('Download my data', 'primary');
    ex.onclick = function () {
      var cats = d.export_categories || [], boxes = {}, encOn = null, pw = null, manifest = el('div', 'muted small');
      function chosen() { return cats.filter(function (c) { return boxes[c.key].checked; }).map(function (c) { return c.key; }); }
      confirmBox(body, {title: 'Download your data', lines: [d.export_warning || 'This file contains your personal details. Keep it safe.'],
        label: 'Download',
        build: function (box) {
          box.appendChild(el('p', 'small', 'Choose what goes in the file:'));
          cats.forEach(function (c) {
            var lab = el('label', 'small'), cb = document.createElement('input');
            cb.type = 'checkbox'; cb.checked = c.default_selected !== false; boxes[c.key] = cb; lab.appendChild(cb); lab.appendChild(document.createTextNode(' ' + c.label));
            lab.style.display = 'block';
            cb.onchange = function () {
              if (cb.checked) (c.requires || []).forEach(function (r) { if (boxes[r]) boxes[r].checked = true; });
              else cats.forEach(function (o) { if ((o.requires || []).indexOf(c.key) >= 0) boxes[o.key].checked = false; });
              manifest.textContent = '';
            };
            box.appendChild(lab);
          });
          var pv = btn('Show what is in the file');
          pv.onclick = function () {
            manifest.textContent = 'Counting...';
            sendJSON('POST', '/api/my-data/export/preview', {categories: chosen()}).then(function (m) {
              if (m.httpOk === false) { manifest.textContent = m.message; return; }
              var parts = Object.keys(m.tables || {}).filter(function (t) { return m.tables[t]; }).map(function (t) { return m.tables[t] + ' ' + t.replace(/_/g, ' '); });
              manifest.textContent = 'The file would hold ' + (parts.length ? parts.join(', ') : 'nothing') + '. Personal details included: ' + (m.contains_personal_details ? 'yes' : 'no') +
                (m.vault_closed ? ' (the private vault is closed, so it is left out)' : '') + '.';
            }).catch(function (e) { manifest.textContent = 'Could not count: ' + e.message; });
          };
          box.appendChild(pv); box.appendChild(manifest);
          var el1 = el('label', 'small'); encOn = document.createElement('input'); encOn.type = 'checkbox'; encOn.checked = true;
          el1.appendChild(encOn); el1.appendChild(document.createTextNode(' Lock the file with a password')); el1.style.display = 'block';
          pw = el('input', 'field'); pw.type = 'password'; pw.autocomplete = 'new-password'; pw.minLength = 8;
          pw.setAttribute('aria-label', 'Password for the file (at least 8 characters)'); pw.placeholder = 'Password, at least 8 characters';
          encOn.onchange = function () { pw.hidden = !encOn.checked; warn.hidden = !encOn.checked; };
          var warn = el('p', 'small', d.export_password_warning || 'Lose the password and the file cannot be opened. We cannot recover it.');
          box.appendChild(el1); box.appendChild(pw); box.appendChild(warn);
        },
        onConfirm: function () {
          var sel = chosen();
          if (!sel.length) return {httpOk: false, message: 'Choose at least one thing to put in the file.'};
          if (encOn.checked && pw.value.length < 8) return {httpOk: false, message: 'Use a password of at least 8 characters.'};
          return fetch('/api/my-data/export', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Secretary-Request': '1'},
            body: JSON.stringify({confirm: true, categories: sel, encrypt: encOn.checked, password: encOn.checked ? pw.value : null})})
            .then(function (r) {
              if (!r.ok) return r.json().catch(function () { return {}; }).then(function (b) { return {httpOk: false, message: typeof b.detail === 'string' ? b.detail : 'Could not make the file.'}; });
              var name = (/filename="([^"]+)"/.exec(r.headers.get('Content-Disposition') || '') || [])[1] || 'my-data.json';
              return r.blob().then(function (blob) {
                pw.value = '';
                var a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.click();
                setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
                say('Saved ' + name + ' to your downloads.'); return {httpOk: true};
              });
            });
        }});
    };
    var wp = btn('Delete everything');
    wp.onclick = function () {
      confirmBox(body, {title: 'Delete everything?', lines: [
        'This wipes every message, item, setting and audit row on this PC, and your private vault (personal details and bank statements), and destroys the vault key.',
        'It also removes the saved Discord token and mail password, and every Discord account you approved.',
        'It cannot be undone. Your notes files and downloads are not touched.'], word: 'DELETE', label: 'Delete everything',
        onConfirm: function (typedWord) {
          return sendJSON('POST', '/api/my-data/wipe', {confirm_text: typedWord}).then(function (r) {
            if (r.httpOk) { say(r.message || 'Everything was deleted.'); render(); }
            return r;
          });
        }});
    };
    // restore from an export file: choose a file -> counts card (what it holds, what stays out) -> Approve
    var rs = btn('Restore from a file'), pick = document.createElement('input');
    pick.type = 'file'; pick.accept = '.json,.zip,.secretary-export,application/json,application/zip,application/octet-stream'; pick.style.display = 'none';
    rs.onclick = function () { pick.value = ''; pick.click(); };
    pick.onchange = function () {
      var f = pick.files && pick.files[0]; if (!f) return;
      say('Reading ' + f.name + '...');
      f.arrayBuffer().then(function (buf) { previewRestore(f, buf, ''); })
        .catch(function (e) { say('Could not read that file: ' + e.message); });
    };
    function b64utf8(text) { var bytes = new TextEncoder().encode(text), bin = ''; bytes.forEach(function (c) { bin += String.fromCharCode(c); }); return btoa(bin); }
    function previewRestore(f, buf, password) {
      var OCT = {'Content-Type': 'application/octet-stream', 'X-Secretary-Request': '1'};
      if (password) OCT['X-Export-Password-B64'] = b64utf8(password);
      return fetch('/api/my-data/restore/preview', {method: 'POST', headers: OCT, body: buf}).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (r.status === 409 && typeof j.detail === 'string' && /password/i.test(j.detail)) {
            say('');
            var pwIn = null;
            confirmBox(body, {title: 'Password for ' + f.name, lines: [password ? j.detail : 'This file is password-protected. Enter its password to restore it.'], label: 'Open file',
              build: function (box) {
                pwIn = el('input', 'field'); pwIn.type = 'password'; pwIn.autocomplete = 'current-password';
                pwIn.setAttribute('aria-label', 'Password for the file'); box.appendChild(pwIn);
              },
              onConfirm: function () { var v = pwIn.value; pwIn.value = ''; previewRestore(f, buf, v); return {httpOk: true}; }});
            return;
          }
          if (!r.ok) { say(typeof j.detail === 'string' ? j.detail : 'That file cannot be restored (HTTP ' + r.status + ').'); return; }
          say('');
          var p = j.plan || {}, pv = j.preview || {}, lines = [p.counts_line ? 'This file holds: ' + p.counts_line + '.' : ''];
          if (p.exported_at) lines.push('Exported at ' + p.exported_at + '.');
          if (p.encrypted) lines.push('The file is password-protected; it is opened in memory only.');
          if (p.notes_skipped) lines.push('The notes index (' + p.notes_skipped + ' entries) is not restored; it is rebuilt from your folder.');
          if (p.vault && !p.vault_available) lines.push('The private vault is closed, so its rows will be skipped.');
          if (p.ignored_tables && p.ignored_tables.length) lines.push('Ignored: ' + p.ignored_tables.join(', ') + '.');
          var cols = Object.keys(p.dropped_columns || {});
          if (cols.length) lines.push('Ignored columns: ' + cols.map(function (t) { return t + ' (' + p.dropped_columns[t].join(', ') + ')'; }).join('; ') + '.');
          lines.push((pv.destination || 'Stays on this PC.') + ' Restore works on a fresh start and cannot be undone.');
          var ack = false;
          confirmBox(body, {title: 'Restore from ' + f.name + '?', lines: lines.filter(Boolean), label: 'Approve restore',
            onConfirm: function () {
              var h = {'Content-Type': 'application/octet-stream', 'X-Secretary-Request': '1', 'X-Restore-Token-Id': j.token_id, 'X-Restore-Signature': j.signature};
              if (password) h['X-Export-Password-B64'] = b64utf8(password);
              if (ack) h['X-Diff-Acknowledged'] = '1';
              return fetch('/api/my-data/restore', {method: 'POST', headers: h, body: buf}).then(function (r2) {
                return r2.json().catch(function () { return {}; }).then(function (b) {
                  if (r2.status === 428) { ack = true; return {httpOk: false, message: 'That was very quick. Read the counts, then press Approve restore again.'}; }
                  if (!r2.ok) return {httpOk: false, message: typeof b.detail === 'string' ? b.detail : 'Not restored (HTTP ' + r2.status + ').'};
                  say(b.message || 'Restored.'); render(); return {httpOk: true};
                });
              });
            }});
        });
      });
    }
    act.appendChild(ex); act.appendChild(rs); act.appendChild(wp); act.appendChild(pick); body.appendChild(act);
  }

  function render() {
    getJSON('/api/my-data').then(draw).catch(function (e) {
      clear(body);
      empty(body, /403/.test(e.message) ? 'My data is off in the public sandbox.' : 'This part could not be loaded (' + e.message + ').');
    });
  }
  render();
}

var TL_DAYS = 7;
function loadTimeline(host) {
  var s = sec(host, 'What I did', null), body = el('div'); s.appendChild(body);
  var head = s.querySelector('.sec-head'), seg = el('select', 'field'); seg.setAttribute('aria-label', 'How far back');
  seg.style.maxWidth = '180px'; seg.style.height = '36px';
  [[1, 'Today'], [7, 'Last 7 days'], [30, 'Last 30 days']].forEach(function (o) { var op = el('option', null, o[1]); op.value = o[0]; if (o[0] === TL_DAYS) op.selected = true; seg.appendChild(op); });
  head.appendChild(seg);
  function render() {
    getJSON('/api/timeline?days=' + encodeURIComponent(TL_DAYS)).then(function (d) {
      clear(body);
      if (!d.days.length) { empty(body, 'Nothing yet for this period.'); return; }
      body.appendChild(el('div', 'muted small', 'One line per thing the agent or you did, newest first. Model use is shown as a count only.'));
      d.days.forEach(function (day) {
        body.appendChild(el('h3', null, day.label));
        day.events.forEach(function (e) {
          var r = el('div', 'crow'), tag = el('span', 'tag ' + (e.who === 'you' ? 'ok' : 'quiet'), e.who === 'you' ? 'You' : 'Agent');
          var t = el('span', 'muted small num', e.time); t.style.marginRight = '10px';
          var left = el('span'); left.appendChild(t); left.appendChild(el('span', null, e.text.replace(/^(Agent|You) /, '')));
          if (e.undo_note) { var nt = el('div', 'undo-note', e.undo_note); left.appendChild(nt); }
          var right = el('span'); right.style.display = 'flex'; right.style.gap = '10px'; right.style.alignItems = 'center';
          if (e.undo_id) {
            var ub = btn('Undo'); ub.setAttribute('aria-label', 'Undo: ' + e.text);
            ub.onclick = function () {
              ub.disabled = true;
              sendJSON('POST', '/api/timeline/undo/' + encodeURIComponent(e.undo_id), {confirm: true}).then(function (res) {
                var msg = el('span', 'muted small', res.message || (res.ok ? 'Undone.' : 'Not undone.')); msg.setAttribute('role', 'status');
                right.replaceChild(msg, ub);
                if (res.ok) { refreshDeadlineViews(); setTimeout(render, 900); }
              }).catch(function (err) { ub.disabled = false; right.appendChild(el('span', 'muted small', 'Could not undo: ' + err.message)); });
            };
            right.appendChild(ub);
          }
          right.appendChild(tag);
          r.appendChild(left); r.appendChild(right); body.appendChild(r);
        });
      });
    }).catch(function (e) { clear(body); loadError(body, e); });
  }
  seg.onchange = function () { TL_DAYS = parseInt(seg.value, 10) || 7; render(); };
  render();
}

/* Privacy report card (docs/PRIVACY_PROOF_SPEC.md A4). Everything comes from /api/privacy-report; text enters the
   page through textContent only. Numbers carry the [Real] / [Simulated] label the server sets. */
var PRIVACY = {selftest: null};
function loadPrivacyCard() {
  var host = $('privacy-card'); if (!host) return;
  clear(host);
  var head = el('div', 'week-head'); head.appendChild(el('h2', null, 'Privacy report')); host.appendChild(head);
  var it = el('a', 'small', 'For university IT'); it.href = '/api/it-sheet'; it.target = '_blank'; it.rel = 'noopener';
  head.appendChild(it);
  var body = el('div'); host.appendChild(body);
  var past = el('div'); host.insertBefore(past, body); loadApprovalHistory(past);
  getJSON('/api/privacy-report').then(function (d) { drawPrivacy(body, d); })
    .catch(function (e) { body.appendChild(el('div', 'muted small', 'The privacy report could not be loaded (' + (e && e.message ? e.message : 'error') + ').')); });
}
function drawPrivacy(body, d) {
  clear(body);
  var n = d.network || {};
  var h = el('div', 'sec-head'); h.appendChild(el('h3', null, 'Network ledger'));
  h.appendChild(el('span', 'tag quiet', (n.label || '') + ' last ' + d.days + ' days'));
  body.appendChild(h);
  var bad = n.has_data && n.unexpected_count > 0;
  body.appendChild(el('div', bad ? 'warnline' : 'muted', n.headline || ''));
  (n.categories || []).forEach(function (c) {
    var r = el('div', 'crow'), left = el('span', null, c.title + ': ' + plural(c.attempts, 'attempt', 'attempts') + (c.blocked ? ', ' + c.blocked + ' blocked' : ''));
    r.appendChild(left);
    var hosts = (c.hosts || []).slice(0, 3).map(function (x) { return x.port ? x.host + ':' + x.port : x.host; }).join(', ');
    if (hosts) r.appendChild(el('span', 'muted small', hosts));
    body.appendChild(r);
  });
  var ob = d.outbound_blocks || {};
  body.appendChild(el('div', 'muted small', 'Messages held back by the outbound guard ' + (ob.label || '') + ': ' + (ob.total || 0)));

  var ph = el('div', 'sec-head'); ph.appendChild(el('h3', null, 'What can leave this PC')); body.appendChild(ph);
  (d.outbound_paths || []).forEach(function (p) {
    var r = el('div', 'crow'); r.appendChild(el('span', null, p.title));
    r.appendChild(el('span', 'tag ' + (p.on ? 'notice' : 'quiet'), p.state));
    body.appendChild(r); body.appendChild(el('div', 'muted small', p.sends));
  });

  var ch = el('div', 'sec-head'); ch.appendChild(el('h3', null, 'Checks')); body.appendChild(ch);
  (d.static_checks || []).forEach(function (c) {
    var r = el('div', 'crow'); r.appendChild(el('span', null, c.title));
    r.appendChild(el('span', 'tag ' + (c.status === 'PASS' ? 'ok' : c.status === 'FAIL' ? 'danger' : 'quiet'), c.status === 'PASS' ? 'Pass' : c.status === 'FAIL' ? 'Fail' : 'Not applicable'));
    body.appendChild(r); body.appendChild(el('div', 'muted small', c.reason));
  });

  var sh = el('div', 'sec-head'); sh.appendChild(el('h3', null, 'Offline self-test')); sh.appendChild(el('span', 'tag quiet', '[Simulated]')); body.appendChild(sh);
  var stBody = el('div'); body.appendChild(stBody);
  function drawSelftest(st) {
    clear(stBody);
    if (!st) { stBody.appendChild(el('div', 'muted small', 'Not run yet. It runs the main features on simulated data with the network blocked. It never touches your real data.')); }
    else {
      stBody.appendChild(el('div', st.ran && st.passed === st.total ? 'muted' : 'warnline', st.headline || ''));
      (st.probes || []).forEach(function (p) {
        var r = el('div', 'crow'); r.appendChild(el('span', null, p.title + (p.detail ? ' (' + p.detail + ')' : '')));
        r.appendChild(el('span', 'tag ' + (p.status === 'passed' ? 'ok' : p.status === 'failed' ? 'danger' : 'quiet'), cap(p.status) + ', ' + p.attempts + ' connections'));
        stBody.appendChild(r);
      });
      if (st.control) {
        var c = el('div', 'crow'); c.appendChild(el('span', null, st.control.title));
        c.appendChild(el('span', 'tag ' + (st.control.blocked ? 'ok' : 'danger'), st.control.blocked ? 'Blocked, as it should be' : 'NOT blocked'));
        stBody.appendChild(c);
      }
    }
    var b = btn(st ? 'Run it again' : 'Run the offline self-test'); b.onclick = function () {
      b.disabled = true; stBody.appendChild(el('div', 'muted small', 'Running...'));
      sendJSON('POST', '/api/privacy-report/selftest', {confirm: true}).then(function (r) {
        if (r.httpOk === false) { drawSelftest(PRIVACY.selftest); stBody.appendChild(el('div', 'warnline', r.message)); return; }
        PRIVACY.selftest = r; drawSelftest(r); if (PRIVACY.drawFeatures) PRIVACY.drawFeatures(r.features);
      }).catch(function (e) { b.disabled = false; stBody.appendChild(el('div', 'warnline', 'The self-test could not run: ' + e.message)); });
    };
    stBody.appendChild(b);
  }
  drawSelftest(PRIVACY.selftest);

  var fh = el('div', 'sec-head'); fh.appendChild(el('h3', null, 'What each feature needs')); body.appendChild(fh);
  var fBody = el('div'); body.appendChild(fBody);
  var RESULT_TEXT = {passed: 'Tested, passed', failed: 'Tested, failed', skipped: 'Not tested (skipped)', not_run: 'Not tested (self-test not run)', no_probe: 'Not tested (no probe)'};
  function drawFeatures(list) {
    clear(fBody);
    (list || []).forEach(function (f) {
      var r = el('div', 'crow'); r.appendChild(el('span', null, f.title));
      r.appendChild(el('span', 'tag ' + (f.needs === 'offline' ? 'ok' : 'quiet'), f.needs_label));
      r.appendChild(el('span', 'tag ' + (f.result === 'passed' ? 'ok' : f.result === 'failed' ? 'danger' : 'quiet'), RESULT_TEXT[f.result] || f.result));
      fBody.appendChild(r);
      if (f.covers && f.tested) fBody.appendChild(el('div', 'muted small', f.covers));
    });
  }
  drawFeatures(PRIVACY.selftest ? PRIVACY.selftest.features : d.features);
  PRIVACY.drawFeatures = drawFeatures;
  body.insertBefore(el('div', 'muted small', 'App version ' + (d.app_version || 'unknown') + '. Report made ' + (d.generated_at || '') + '. ' + (d.tested_at ? 'Self-test run ' + d.tested_at + '.' : 'Self-test not run.')), body.firstChild);
  var sih = el('div', 'sec-head'); sih.appendChild(el('h3', null, 'Sites the reader opened')); sih.appendChild(el('span', 'tag quiet', '[Real] last ' + d.days + ' days')); body.appendChild(sih);
  if (!(d.sites || []).length) body.appendChild(el('div', 'muted small', 'No sites set up.'));
  (d.sites || []).forEach(function (x) {
    var r = el('div', 'crow'); r.appendChild(el('span', null, x.name + ' (' + x.kind + (x.enabled ? '' : ', off') + ')'));
    r.appendChild(el('span', 'muted small', x.runs ? plural(x.runs, 'run', 'runs') + ', ' + plural(x.requests || 0, 'request', 'requests') : 'Not run in this window'));
    body.appendChild(r);
    body.appendChild(el('div', 'muted small', 'Opened: ' + ((x.hosts || []).join(', ') || 'none') + '. Allowed: ' + ((x.allowed_hosts || []).join(', ') || 'none') + '.'));
  });

  var dr = d.data_at_rest || {}, t = dr.totals || {};
  var dh = el('div', 'sec-head'); dh.appendChild(el('h3', null, 'Stored on this PC')); dh.appendChild(el('span', 'tag quiet', dr.label || '')); body.appendChild(dh);
  body.appendChild(el('div', 'muted small', plural(t.messages || 0, 'message', 'messages') + ', ' + plural(t.items || 0, 'item', 'items') + ', ' + plural(dr.contacts || 0, 'contact', 'contacts') + '. ' + (dr.where || '')));
}

