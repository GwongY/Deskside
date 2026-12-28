/* ---------------------------------------------------------------- Home and life (Part 3 & Part 4 notify) */
/* All titles and source labels come from mail and are rendered via textContent only (el() sets textContent). */

var LIFE_GROUPS = [
  ['bills', 'Bills'],
  ['renewals', 'Renewals'],
  ['appointments', 'Appointments'],
  ['pickups', 'To collect']
];

function _lifeAddForm(parent, onSaved) {
  var wrap = el('div', 'life-add-wrap');
  var toggle = btn('Add one myself');
  var form = el('form', 'life-add-form');
  form.hidden = true;
  var titleIn = document.createElement('input');
  titleIn.type = 'text'; titleIn.placeholder = 'Title (e.g. Electricity bill)'; titleIn.required = true; titleIn.maxLength = 120;
  titleIn.setAttribute('aria-label', 'Title');
  var kindSel = document.createElement('select');
  kindSel.setAttribute('aria-label', 'Kind');
  [['bill', 'Bill'], ['renewal', 'Renewal'], ['appointment', 'Appointment'], ['pickup', 'To collect']].forEach(function (pair) {
    var opt = document.createElement('option'); opt.value = pair[0]; opt.textContent = pair[1]; kindSel.appendChild(opt);
  });
  var dateIn = document.createElement('input');
  dateIn.type = 'date'; dateIn.required = true; dateIn.setAttribute('aria-label', 'Date');
  var saveBtn = btn('Save'); saveBtn.type = 'submit'; saveBtn.className = 'btn primary';
  var msg = el('span', 'muted small');
  form.appendChild(titleIn); form.appendChild(kindSel); form.appendChild(dateIn); form.appendChild(saveBtn); form.appendChild(msg);
  toggle.onclick = function () { form.hidden = !form.hidden; if (!form.hidden) titleIn.focus(); };
  form.onsubmit = function (ev) {
    ev.preventDefault();
    if (!titleIn.value.trim() || !dateIn.value) { msg.textContent = 'Enter a title and a date.'; return; }
    saveBtn.disabled = true; msg.textContent = 'Saving...';
    postJSON('/api/life', {title: titleIn.value.trim(), kind: kindSel.value, due_date: dateIn.value}).then(function (r) {
      saveBtn.disabled = false;
      if (r && r.ok) { titleIn.value = ''; dateIn.value = ''; form.hidden = true; msg.textContent = ''; onSaved(); }
      else msg.textContent = (r && r.detail) || 'Could not save.';
    }).catch(function (e) { saveBtn.disabled = false; msg.textContent = 'Could not save: ' + e.message; });
  };
  wrap.appendChild(toggle); wrap.appendChild(form);
  parent.appendChild(wrap);
}

function _lifeRow(it, onChanged) {
  var row = el('div', 'row life-row');
  var info = el('div', 'life-info');
  info.appendChild(el('div', 'title', it.title));
  var sub = el('div', 'muted small');
  sub.appendChild(document.createTextNode(it.due_words + (it.due_time ? ' at ' + it.due_time : '') + ' · ' + (it.source_label || 'Mail')));
  if (it.is_bill && it.bill_note) sub.appendChild(document.createTextNode(' · ' + it.bill_note));
  info.appendChild(sub);
  var acts = el('div', 'life-acts');
  var status = el('span', 'muted small');
  function act(label, path, body, said) {
    var b = btn(label);
    b.onclick = function () {
      acts.querySelectorAll('button').forEach(function (x) { x.disabled = true; });
      postJSON(path, body || {}).then(function (r) {
        if (r && r.ok) onChanged(said, r.undo_id);
        else { status.textContent = (r && (r.message || r.detail)) || 'Could not do that.'; acts.querySelectorAll('button').forEach(function (x) { x.disabled = false; }); }
      }).catch(function (e) {
        status.textContent = 'Error: ' + e.message;
        acts.querySelectorAll('button').forEach(function (x) { x.disabled = false; });
      });
    };
    acts.appendChild(b);
  }
  act('Done', '/api/life/' + encodeURIComponent(it.id) + '/done', {}, 'Marked as done.');
  act('Add to calendar', '/api/life/' + encodeURIComponent(it.id) + '/calendar', {}, 'Added to your calendar.');
  act('Remind me later', '/api/life/' + encodeURIComponent(it.id) + '/snooze', {hours: 24}, 'Hidden until tomorrow.');
  act('This is wrong', '/api/life/' + encodeURIComponent(it.id) + '/wrong', {}, 'Taken off the list.');
  acts.appendChild(status);
  row.appendChild(info); row.appendChild(acts);
  return row;
}

function loadLife(host) {
  var box = sec(host, 'Home and life'), body = el('div');
  box.appendChild(body);
  function said(note, undoId) {
    if (!note) return;
    var line = el('div', 'crow'), text = el('span', null, note); text.setAttribute('role', 'status');
    line.appendChild(text);
    if (undoId) {
      var ub = btn('Undo');
      ub.onclick = function () {
        ub.disabled = true;
        postJSON('/api/timeline/undo/' + encodeURIComponent(undoId), {confirm: true}).then(function (r) {
          refresh(r.message || (r.ok ? 'Undone.' : 'Not undone.'));
        }).catch(function (e) { text.textContent = 'Could not undo: ' + e.message; });
      };
      line.appendChild(ub);
    }
    body.appendChild(line);
  }
  function refresh(note, undoId) {
    clear(body);
    said(note, undoId);
    getJSON('/api/life').then(function (d) {
      var groups = d.groups || {};
      var total = d.total || 0;
      if (!total) {
        empty(body, 'Bills, renewals, appointments, and things to collect will appear here automatically.');
        _lifeAddForm(body, function () { refresh('Added.'); });
        return;
      }
      LIFE_GROUPS.forEach(function (pair) {
        var items = groups[pair[0]] || [];
        if (!items.length) return;
        var g = el('div', 'life-group');
        g.appendChild(el('h3', 'life-group-head', pair[1]));
        var rows = el('div', 'rows');
        items.forEach(function (it) { rows.appendChild(_lifeRow(it, refresh)); });
        g.appendChild(rows);
        body.appendChild(g);
      });
      _lifeAddForm(body, function () { refresh('Added.'); });
    }).catch(function (e) { loadError(body, e); });
  }
  refresh();
}

function loadHomeLife() {
  var home = $('v-home');
  if (!home) return;
  var left = home.children[0] || home;
  var box = $('home-life-box');
  if (!box) {
    box = el('div', 'sec home-life');
    box.id = 'home-life-box';
    left.appendChild(box);
  }
  clear(box);
  var h = el('div', 'sec-head');
  h.appendChild(el('h2', null, 'Home and life'));
  box.appendChild(h);
  var body = el('div');
  box.appendChild(body);
  getJSON('/api/life').then(function (d) {
    var nearest = d.nearest || [];
    if (!nearest.length) {
      empty(body, 'Bills, renewals, appointments, and things to collect will appear here.');
      _lifeAddForm(body, loadHomeLife);
      return;
    }
    var rows = el('div', 'rows');
    nearest.forEach(function (it) {
      var row = el('div', 'row life-home-row');
      row.appendChild(el('div', 'title', it.title));
      row.appendChild(el('div', 'muted small', it.due_words + (it.due_time ? ' · ' + it.due_time : '') + ' · ' + (it.source_label || 'Mail')));
      rows.appendChild(row);
    });
    body.appendChild(rows);
  }).catch(function () { box.hidden = true; });
}

function loadWinNotifySettings(host) {
  var s = sec(host, 'Reminders'), body = el('div');
  s.appendChild(body);
  getJSON('/api/life').then(function (d) {
    var cfg = (d && d.settings) || {};
    var row0 = el('div', 'crow'), row1 = el('div', 'crow'), row2 = el('div', 'crow'), msg = el('div', 'muted small');
    msg.setAttribute('role', 'status');
    var cb0 = document.createElement('input'); cb0.type = 'checkbox'; cb0.checked = cfg.life_enabled !== false;
    var lb0 = el('label'); lb0.appendChild(cb0); lb0.appendChild(document.createTextNode(' Remind me about bills, renewals, appointments and things to collect'));
    row0.appendChild(lb0);
    var cb1 = document.createElement('input'); cb1.type = 'checkbox'; cb1.checked = cfg.win_notify_enabled !== false;
    var cb2 = document.createElement('input'); cb2.type = 'checkbox'; cb2.checked = !!cfg.win_notify_show_titles;
    var lb1 = el('label'); lb1.appendChild(cb1); lb1.appendChild(document.createTextNode(' Show reminders as Windows notifications'));
    var lb2 = el('label'); lb2.appendChild(cb2); lb2.appendChild(document.createTextNode(' Show the details in them (when off, the lock screen shows only how many)'));
    row1.appendChild(lb1); row2.appendChild(lb2);
    function save() {
      postJSON('/api/life/settings', {life_enabled: cb0.checked, win_notify_enabled: cb1.checked, win_notify_show_titles: cb2.checked}).then(function (r) {
        msg.textContent = r && r.ok ? 'Saved.' : 'Could not save.';
      }).catch(function (e) { msg.textContent = 'Could not save: ' + e.message; });
    }
    cb0.onchange = save; cb1.onchange = save; cb2.onchange = save;
    var testBtn = btn('Send a test');
    testBtn.onclick = function () {
      testBtn.disabled = true; msg.textContent = 'Sending...';
      postJSON('/api/life/notify-test', {}).then(function (r) {
        testBtn.disabled = false;
        msg.textContent = (r && r.message) || 'Done.';
      }).catch(function (e) { testBtn.disabled = false; msg.textContent = 'Error: ' + e.message; });
    };
    body.appendChild(row0); body.appendChild(row1); body.appendChild(row2); body.appendChild(testBtn); body.appendChild(msg);
  }).catch(function (e) { loadError(body, e); });
}
