/* ---------------------------------------------------------------- Health summary card & settings (encrypted vault only, textContent only) */
function fmtHealthMinutes(min) {
  var total = Math.round(Math.max(0, Number(min) || 0));
  var h = Math.floor(total / 60), m = total % 60;
  return h ? (h + ' h ' + m + ' min') : (m + ' min');
}
function fmtHealthValue(val, unit, approx) {
  var n = Number(val) || 0;
  if (unit === 'min') return fmtHealthMinutes(n);
  if (unit === 'count') return (approx ? 'about ' : '') + Math.round(n).toLocaleString('en-GB') + ' steps';
  if (unit === 'bpm') return Math.round(n) + ' bpm';
  if (unit === 'sessions') return plural(Math.round(n), 'session', 'sessions');
  return String(val);
}

/* Numbers the owner types: [key, label, lowest, highest]. Sleep is asked as hours and minutes. */
var HEALTH_TYPED = [['steps', 'Steps', 0, 100000], ['exercise_min', 'Exercise minutes', 0, 1440],
  ['resting_hr', 'Resting heart rate', 25, 200], ['heart_rate', 'Heart rate', 25, 250]];

function typedText(key, v) {
  if (key === 'sleep_min') return 'Sleep ' + fmtHealthMinutes(v);
  if (key === 'steps') return Math.round(v).toLocaleString('en-GB') + ' steps';
  if (key === 'exercise_min') return 'Exercise ' + fmtHealthMinutes(v);
  return (key === 'resting_hr' ? 'Resting heart rate ' : 'Heart rate ') + Math.round(v);
}

/* The form for one day. `entry` is a typed day being edited, or null for a new one. */
function healthDayForm(box, entry, done) {
  clear(box);
  var now = new Date(), today = now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0');
  var card = el('div', 'card'), inputs = {}, had = entry ? entry.values : {};
  card.appendChild(el('h3', null, entry ? 'Edit ' + entry.day : 'Add a day'));
  card.appendChild(el('p', 'small muted', 'Fill in what you know. Leave the rest empty.'));
  function field(key, label, type, value, low, high) {
    var row = el('label', 'pd-row'), inp = el('input', 'field');
    inp.type = type;
    if (type === 'number') { inp.min = low; inp.max = high; inp.step = 1; inp.inputMode = 'numeric'; }
    if (value !== undefined && value !== null) inp.value = value;
    row.appendChild(el('span', null, label)); row.appendChild(inp); card.appendChild(row);
    inputs[key] = inp;
    return inp;
  }
  var day = field('day', 'Date', 'date', entry ? entry.day : today);
  day.max = today; day.disabled = !!entry;
  var sleep = had.sleep_min;
  field('h', 'Sleep hours', 'number', sleep === undefined ? '' : Math.floor(sleep / 60), 0, 24);
  field('m', 'Sleep minutes', 'number', sleep === undefined ? '' : Math.round(sleep % 60), 0, 59);
  HEALTH_TYPED.forEach(function (f) { field(f[0], f[1], 'number', had[f[0]], f[2], f[3]); });
  var row = el('div', 'pd-btns'), save = btn('Save', 'primary'), no = btn('Cancel'), msg = el('div', 'pl-msg');
  msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  no.onclick = function () { clear(box); };
  save.onclick = function () {
    var values = {};
    if (inputs.h.value !== '' || inputs.m.value !== '') values.sleep_min = Number(inputs.h.value) * 60 + Number(inputs.m.value);
    HEALTH_TYPED.forEach(function (f) { if (inputs[f[0]].value !== '') values[f[0]] = Number(inputs[f[0]].value); });
    if (!day.value) { msg.textContent = 'Choose a date.'; return; }
    if (!Object.keys(values).length) { msg.textContent = 'Type at least one number.'; return; }
    save.disabled = true;
    sendJSON('POST', '/api/health/typed', {day: day.value, values: values, replace: !!entry}).then(function (r) {
      save.disabled = false;
      if (!r.httpOk) { msg.textContent = r.message; return; }
      done(r.message);
    }).catch(function () { save.disabled = false; msg.textContent = 'Could not save that.'; });
  };
  row.appendChild(save); row.appendChild(no); card.appendChild(row); card.appendChild(msg);
  box.appendChild(card);
  (entry ? inputs.h : day).focus();
}

/* The days the owner typed, each with Edit and Remove. */
function healthTypedList(body, days, formBox, done) {
  if (!days.length) return;
  body.appendChild(el('h3', null, 'Days you added'));
  days.forEach(function (d) {
    var keys = ['sleep_min'].concat(HEALTH_TYPED.map(function (f) { return f[0]; }));
    var said = keys.filter(function (k) { return d.values[k] !== undefined; }).map(function (k) { return typedText(k, d.values[k]); });
    var other = keys.filter(function (k) { return d.imported[k] !== undefined; }).map(function (k) { return typedText(k, d.imported[k]); });
    var row = el('div', 'pd-row'), what = el('div'), acts = el('div', 'pd-btns');
    what.appendChild(el('div', null, said.join(', ')));
    what.appendChild(el('div', 'small muted', 'You typed this' + (other.length ? '. It is used instead of the Apple file (' + other.join(', ') + ').' : '')));
    var edit = btn('Edit'), remove = btn('Remove');
    edit.onclick = function () { healthDayForm(formBox, d, done); };
    remove.onclick = function () {
      confirmBox(body, {
        title: 'Remove what you typed for ' + d.day + '?',
        lines: [said.join(', ')],
        label: 'Remove',
        onConfirm: function () {
          return sendJSON('POST', '/api/health/typed/delete', {day: d.day, confirm: true}).then(function (r) {
            if (r.httpOk) done(r.message);
            return r;
          });
        }
      });
    };
    acts.appendChild(edit); acts.appendChild(remove);
    row.appendChild(el('div', null, d.day)); row.appendChild(what); row.appendChild(acts);
    body.appendChild(row);
  });
}

function renderHealthSuggestion(sg) {
  var box = $('health-suggestion');
  if (!box) return;
  if (!sg || !sg.show) { clear(box); box.hidden = true; return; }
  clear(box);
  box.hidden = false;
  var head = el('div', 'srcline');
  head.appendChild(el('span', 'tag quiet', 'Lighter day suggestion'));
  box.appendChild(head);
  box.appendChild(el('div', 'small', sg.message || word('Want a lighter study day today?', 'Want a lighter day today?')));
  var row = el('div', 'pd-btns'), msg = el('span', 'muted small');
  var yes = btn("Move today's study blocks", 'primary'), no = btn('Not today');
  yes.onclick = function () {
    yes.disabled = no.disabled = true;
    sendJSON('POST', '/api/health/lighter-day/accept', {}).then(function (r) {
      msg.textContent = (r && r.message) || 'Updated.';
      if (r && r.httpOk) refreshDeadlineViews();
      else yes.disabled = no.disabled = false;
    }).catch(function () { yes.disabled = no.disabled = false; msg.textContent = 'Could not move blocks.'; });
  };
  no.onclick = function () {
    yes.disabled = no.disabled = true;
    sendJSON('POST', '/api/health/lighter-day/dismiss', {}).then(function () {
      box.hidden = true; clear(box);
    }).catch(function () { yes.disabled = no.disabled = false; });
  };
  row.appendChild(yes); row.appendChild(no); row.appendChild(msg);
  box.appendChild(row);
}

function loadHealthCard(host) {
  var s = sec(host, 'Health', 'Encrypted vault only', 'quiet'), body = el('div'); s.appendChild(body);
  var statusLine = el('div', 'pl-msg'); statusLine.setAttribute('role', 'status'); statusLine.setAttribute('aria-live', 'polite');
  var pollTimer = null;

  function pollImport() {
    getJSON('/api/health/import-status').then(function (st) {
      if (!document.body.contains(body)) return;
      renderProgress(st);
      if (st.state === 'running') {
        clearTimeout(pollTimer);
        pollTimer = setTimeout(pollImport, 1000);
      } else {
        refresh();
      }
    }).catch(function () {});
  }

  var progWrap = el('div'); progWrap.hidden = true;
  var progMsg = el('div', 'muted small');
  var cancelBtn = btn('Cancel');
  cancelBtn.onclick = function () {
    cancelBtn.disabled = true;
    sendJSON('POST', '/api/health/import/cancel', {}).then(function () {
      progMsg.textContent = 'Cancelling...';
    }).catch(function () { cancelBtn.disabled = false; });
  };
  progWrap.appendChild(progMsg); progWrap.appendChild(cancelBtn);

  function renderProgress(st) {
    if (!st || st.state === 'idle') { progWrap.hidden = true; return; }
    progWrap.hidden = false;
    if (st.state === 'running') {
      var pct = st.total_bytes > 0 ? Math.min(100, Math.round(st.progress_bytes * 100 / st.total_bytes)) : 0;
      progMsg.textContent = 'Importing... ' + (st.total_bytes > 0 ? (pct + '%') : (Math.round(st.progress_bytes / 1048576) + ' MB read'));
      cancelBtn.hidden = false; cancelBtn.disabled = false;
    } else {
      cancelBtn.hidden = true;
      progMsg.textContent = st.message || '';
    }
  }

  function render(d) {
    clear(body);
    if (!d.encrypted_ok) {
      empty(body, d.encrypt_reason || 'Health data is not stored because the encryption add-on is missing.');
      return;
    }
    var headTag = s.querySelector('.sec-head .tag');
    if (headTag) headTag.textContent = typeof tr === 'function' ? tr(d.export_date ? ('Up to ' + d.export_date) : 'No data yet') : (d.export_date ? ('Up to ' + d.export_date) : 'No data yet');

    function done(message) { statusLine.textContent = message || 'Saved.'; refresh(); }
    var formBox = el('div', 'pd-form'), add = btn('Add a day', 'primary');
    add.onclick = function () { healthDayForm(formBox, null, done); };
    var addRow = el('div', 'pd-btns'); addRow.appendChild(add);
    body.appendChild(addRow); body.appendChild(formBox);

    if (!d.has_data) {
      body.appendChild(el('div', 'muted small', 'Type a day yourself, or tell the chat, for example "I slept 7 hours last night".'));
    } else {
      body.appendChild(el('div', 'muted small', 'Last 14 days, up to ' + d.export_date + '. ' + (d.disclaimer || '')));
      if (d.in_bed_only_days > 0) {
        body.appendChild(el('div', 'muted small', plural(d.in_bed_only_days, 'day', 'days') + " recorded only 'in bed' (shown separately from asleep stages)."));
      }
      var mRows = (d.measures || []).map(function (m) {
        return {
          label: m.label,
          latest: fmtHealthValue(m.latest, m.unit, m.approximate) + ' (' + m.latest_day + (m.latest_typed ? ', you typed this' : '') + ')',
          avg: fmtHealthValue(m.avg_14d, m.unit, m.approximate),
          usual: m.usual !== null && m.usual !== undefined ? fmtHealthValue(m.usual, m.unit, m.approximate) : m.usual_status
        };
      });
      table([
        ['Measure', 'label'],
        ['Latest', 'latest'],
        ['14-day average', 'avg'],
        ['Your usual', 'usual']
      ], mRows, body);
      healthTypedList(body, d.typed_days || [], formBox, done);
    }

    var phone = moreBlock(body, 'Bring in from an iPhone', 'Hide');
    phone.appendChild(el('p', 'muted small', 'This also brings in what an Apple Watch recorded.'));
    var ol = el('ol', 'small');
    (d.export_steps || []).forEach(function (step) { ol.appendChild(el('li', null, step)); });
    phone.appendChild(ol);
    var acts = el('div', 'pd-btns'); acts.style.marginTop = '10px';
    var pick = document.createElement('input');
    pick.type = 'file'; pick.accept = '.zip,.xml,application/zip,text/xml,application/xml'; pick.style.display = 'none';
    var upBtn = btn('Choose the file', 'primary');
    upBtn.onclick = function () { pick.value = ''; pick.click(); };
    pick.onchange = function () {
      var f = pick.files && pick.files[0]; if (!f) return;
      statusLine.textContent = 'Uploading ' + f.name + '...';
      fetch('/api/health/upload', {
        method: 'POST',
        headers: {'X-Secretary-Request': '1', 'X-Filename': encodeURIComponent(f.name), 'Content-Type': 'application/octet-stream'},
        body: f
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) { statusLine.textContent = j.detail || 'Could not start import.'; return; }
          statusLine.textContent = '';
          pollImport();
        });
      }).catch(function () { statusLine.textContent = 'Could not upload that file.'; });
    };
    acts.appendChild(upBtn); acts.appendChild(pick); phone.appendChild(acts); phone.appendChild(el('div', 'muted small', d.file_note || '')); acts = el('div', 'pd-btns');

    if (d.drop_dir_configured) {
      var scanBtn = btn('Scan Health folder');
      scanBtn.onclick = function () {
        scanBtn.disabled = true;
        sendJSON('POST', '/api/health/scan', {}).then(function (r) {
          scanBtn.disabled = false;
          if (r && r.started) pollImport();
          else statusLine.textContent = (r && r.message) || 'Nothing imported.';
        }).catch(function () { scanBtn.disabled = false; statusLine.textContent = 'Could not scan folder.'; });
      };
      acts.appendChild(scanBtn);
    }

    if (d.has_data) {
      var delBtn = btn('Delete my health data');
      delBtn.onclick = function () {
        confirmBox(body, {
          title: 'Delete my health data?',
          lines: ['Removes all stored daily health summaries from the encrypted vault on this PC.', d.file_note || ''],
          label: 'Delete',
          onConfirm: function () {
            return sendJSON('POST', '/api/health/delete', {confirm: true}).then(function (r) {
              if (r.httpOk) { statusLine.textContent = r.message || 'Deleted.'; refresh(); }
              return r;
            });
          }
        });
      };
      acts.appendChild(delBtn);
    }
    body.appendChild(acts);
    body.appendChild(progWrap);
    body.appendChild(statusLine);
    if (typeof loadHealthSettings === 'function') {
      var impFold = document.createElement('details'), impSum = el('summary', null, 'Import Apple Health / sleep data'), impBody = el('div', 'fold-body'), impFilled = false;
      impFold.className = 'fold';
      impFold.appendChild(impSum); impFold.appendChild(impBody);
      impFold.addEventListener('toggle', function () {
        if (impFold.open && !impFilled) { impFilled = true; loadHealthSettings(impBody); }
        Water.redraw();
      });
      body.appendChild(impFold);
    }
    renderProgress(d.import_status);
    if (d.import_status && d.import_status.state === 'running') {
      clearTimeout(pollTimer);
      pollTimer = setTimeout(pollImport, 1000);
    }
  }

  function refresh() {
    getJSON('/api/health').then(render).catch(function (e) { clear(body); loadError(body, e); });
  }
  refresh();
}

function loadHealthSettings(host) {
  var s = sec(host, 'Health export'), body = el('div'); s.appendChild(body);
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');

  function draw(d) {
    clear(body);
    var line = el('div', 'crow');
    line.appendChild(el('span', null, word('Suggest a lighter study day on Home after short sleep', 'Suggest a lighter day on Home after short sleep')));
    var cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = Boolean(d.lighter_day_enabled);
    cb.setAttribute('aria-label', word('Suggest a lighter study day on Home after short sleep', 'Suggest a lighter day on Home after short sleep'));
    cb.onchange = function () {
      sendJSON('POST', '/api/health/settings', {lighter_day: cb.checked}).then(function (r) {
        status.textContent = r.httpOk ? (cb.checked ? 'Lighter-day suggestion turned on.' : 'Lighter-day suggestion turned off.') : r.message;
      });
    };
    line.appendChild(cb);
    body.appendChild(line);
    body.appendChild(el('div', 'muted small', 'Off by default. Only suggests when last night is at least 90 minutes under your usual; nothing moves until you accept.'));

    var row = el('div', 'pd-row'); row.style.marginTop = '8px';
    var inp = el('input', 'field'); inp.type = 'text'; inp.value = d.drop_dir || '';
    inp.placeholder = tr('Optional folder containing export.zip or export.xml');
    inp.setAttribute('aria-label', 'Health export folder path');
    var save = btn('Save folder');
    save.onclick = function () {
      save.disabled = true;
      sendJSON('POST', '/api/health/settings', {drop_dir: inp.value}).then(function (r) {
        save.disabled = false;
        status.textContent = r.httpOk ? 'Saved.' : r.message;
      });
    };
    row.appendChild(inp); row.appendChild(save);
    body.appendChild(row);
    body.appendChild(el('div', 'muted small', d.file_note || ''));
    body.appendChild(status);
  }

  getJSON('/api/health').then(draw).catch(function (e) { loadError(body, e); });
}
