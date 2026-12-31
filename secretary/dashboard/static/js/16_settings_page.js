/* The background switch: light checks all day, the AI only at reading times (docs/BACKGROUND_SPEC.md). */
function loadBackground(s) {  // the first row of Reminders
  var body = el('div'); s.appendChild(body);
  var line = el('div', 'crow'), text = el('span'), seg = el('div', 'seg'), btns = {};
  seg.id = 'background-seg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'Work in the background');
  seg.appendChild(el('span', 'lens')).setAttribute('aria-hidden', 'true');
  var said = el('div'); said.appendChild(el('div', null, 'Work in the background')); text.className = 'muted small'; said.appendChild(text);
  line.appendChild(said); line.appendChild(seg); body.appendChild(line);
  body.appendChild(el('div', 'muted small', 'Checks your mail and websites and reminds you with Windows notifications (and on Discord, if you use it), starting when you sign in to this computer. The AI is loaded only to read new messages: shortly before your morning summary and once in the evening. It waits while a game is using the graphics card.'));
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite'); body.appendChild(status);
  ['On', 'Off'].forEach(function (lab) {
    var b = el('button', null, lab); b.type = 'button'; b.setAttribute('aria-pressed', 'false'); btns[lab] = b; seg.appendChild(b);
    b.onclick = function () {
      btns.On.disabled = btns.Off.disabled = true; status.textContent = 'Working...';
      sendJSON('POST', '/api/background', {on: lab === 'On'}).then(function (x) {
        status.textContent = x.message || x.detail || ''; setTimeout(render, 1500);
      }).catch(function (e) { status.textContent = 'Not changed: ' + e.message; render(); });
    };
  });
  function render() {
    getJSON('/api/discord-bot').then(function (d) {
      var on = d.autostart === true;
      var stTxt = d.running ? (on ? 'Running, and starts when you sign in.' : 'Running until you turn off the PC.')
        : on ? 'Starts the next time you sign in.' : 'Off. Nothing is checked while the app is closed.';
      text.textContent = typeof tr === 'function' ? tr(stTxt) : stTxt;
      btns.On.setAttribute('aria-pressed', String(on)); btns.Off.setAttribute('aria-pressed', String(!on));
      btns.On.disabled = d.autostart === null; btns.Off.disabled = d.autostart === null;
      placeLenses();
    }).catch(function (e) { text.textContent = ''; loadError(status, e); });
  }
  render();
}

/* Settings: four short parts, then four folds. A fold is filled when it is opened for the first time.
   Each fold: name, what is in it, [heading, what draws it]. The headings let openSettingsSection find the right fold. */
var SETTINGS_FOLDS = [
  ['Assistant', 'Name, style and what I remember', [['How I behave', loadAboutAi], ['Memory', loadMemory]]],
  ['Websites & Mail', 'Mail filters, held back and grades', [
    ['Newsletters and promo senders', loadPromoSenders], ['Skipped mail \u2014 was this right?', loadSkippedReview],
    ['Held back', loadHeldBack], ['What I\u2019ve learned', loadLessons], ['Grades', loadGrades, 'student']]],
  ['Discord', 'Talk to me from your phone', [['Discord bot', loadDiscordBot], ['Discord detail', loadDiscordDetail], ['Who can talk to your bot', loadPairing]]],
  ['Advanced', 'AI files, updates, skills and diagnostics', [['App updates', loadAppUpdate], ['Model', loadModelServer], ['Mail sorting expert', loadExperts],
    ['Mail account', loadMailAccount], ['Email sending and notes folder', loadSendingAndNotes], ['Account vaults', loadAccountVaults], ['Skills', loadSkills],
    ['Lecture transcripts', loadTranscripts], ['Portal test pages', loadPortalPages],
    ['Setup checklist', function (h) { loadSetupChecklist(h, true); }], ['This PC', loadThisPc],
    ['Data-protection check', loadComplianceCheck], ['Pipeline runs', loadPipelineRuns]]]
];
var openFolds = {};  // stays open while the owner goes to another page and back
var OLD_HEADINGS = {'talk to the ai': 'AI', 'work in the background': 'Reminders', 'moving background': 'Look', 'page width': 'Look',
  'recording transcripts': 'Lecture transcripts', 'ai files': 'Advanced', 'websites': 'Websites & Mail', 'mail': 'Websites & Mail',
  'for experts': 'Advanced', 'connectors (mcp)': 'Sites'};
function loadSettings() {
  var host = $('p-settings'); clear(host);
  loadSetupChecklist(host);
  loadTalk(host);
  loadSites(host);
  loadReminders(host);
  loadLook(host);
  var folds = el('div', 'folds'); host.appendChild(folds);
  SETTINGS_FOLDS.forEach(function (f) {
    var d = document.createElement('details'), sm = el('summary'), body = el('div', 'fold-body'), filled = false;
    d.className = 'fold'; d.dataset.fold = f[0];
    sm.appendChild(el('span', 'fold-name', f[0])); sm.appendChild(el('span', 'muted small', f[1]));
    d.appendChild(sm); d.appendChild(body); folds.appendChild(d);
    d.fill = function () {
      if (filled) return; filled = true;
      f[2].forEach(function (p) { if (p[2] !== 'student' || isStudent()) p[1](body); });
    };
    d.addEventListener('toggle', function () { openFolds[f[0]] = d.open; if (d.open) { d.fill(); placeLenses(); } Water.redraw(); });
    if (openFolds[f[0]]) { d.open = true; d.fill(); }
  });
  if (S.pendingSettingsSection) jumpToPendingSettingsSection();
}
/* Opens the fold that holds this heading. */
function openFoldFor(title) {
  var want = String(title || '').trim().toLowerCase(), hit = false;
  SETTINGS_FOLDS.forEach(function (f) {
    if (hit || !(f[0].toLowerCase() === want || f[2].some(function (p) { return p[0].toLowerCase() === want; }))) return;
    Array.prototype.forEach.call(document.querySelectorAll('#p-settings details.fold'), function (d) {
      if (d.dataset.fold === f[0]) { d.fill(); d.open = true; hit = d; }
    });
  });
  return hit;
}

function loadReminders(host) {
  var s = sec(host, 'Reminders');
  loadBackground(s); loadWinNotifySettings(s);
}

/* The look: the same settings the chat can change. The page changes at once and goes back when it could not be saved. */
var savedLook = null;  // what the server has, to go back to
function saveLook(change, said) {
  var before = savedLook || look; said.textContent = '';
  if (change.theme || change.water != null) setLook({theme: change.theme || look.theme, water: change.water == null ? look.water : change.water});
  requestAnimationFrame(placeLenses);
  return sendJSON('PUT', '/api/look', change).then(function (r) { if (!r.httpOk) throw new Error(r.message || 'not saved'); savedLook = {theme: r.theme, water: r.water}; })
    .catch(function (e) { setLook(before); requestAnimationFrame(placeLenses); said.textContent = 'Not changed: ' + e.message; throw e; });
}
function choiceRow(s, name, label, options, now, pick) {
  var row = el('div', 'crow'), seg = el('div', 'seg');
  row.appendChild(el('span', null, label));
  seg.id = name + '-seg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', label);
  seg.appendChild(el('span', 'lens')).setAttribute('aria-hidden', 'true');
  options.forEach(function (o) {
    var b = el('button', null, o[1]); b.type = 'button'; b.dataset.value = o[0]; b.setAttribute('aria-pressed', String(o[0] === now));
    b.onclick = function () { pick(o[0]); }; seg.appendChild(b);
  });
  segKeys(seg, function () { return $$('#' + name + '-seg button'); }, function () { return seg.querySelector('[aria-pressed="true"]'); }, function (b) { pick(b.dataset.value); });
  row.appendChild(seg); s.appendChild(row); return row;
}
function loadLook(host) {
  var s = sec(host, 'Look'), said = el('div', 'muted small'); said.setAttribute('role', 'status');
  var quiet = function () {};
  choiceRow(s, 'theme', 'Colours', [['system', 'Same as Windows'], ['dark', 'Dark'], ['white', 'White'], ['own', 'My colour']], tint ? 'own' : look.theme, function (v) {
    saveLook({theme: v === 'own' ? colour.value : v}, said).catch(quiet); show();
  });
  var own = el('div', 'crow'), lab = el('label', null, 'Choose your colour'), colour = document.createElement('input');
  colour.type = 'color'; colour.id = 'own-colour'; lab.htmlFor = 'own-colour'; colour.value = tint ? look.theme : storeGet('cs.colour') || '#1e4d5f';
  colour.oninput = function () { setLook({theme: colour.value, water: look.water}); };  // shown while choosing, saved when chosen
  colour.onchange = function () { saveLook({theme: colour.value}, said).catch(quiet); };
  own.appendChild(lab); own.appendChild(colour); s.appendChild(own);
  function show() { own.hidden = !tint; }
  show();
  choiceRow(s, 'study-tools', 'Study tools', [['on', 'On'], ['off', 'Off']], isStudent() ? 'on' : 'off', function (v) {
    var on = v === 'on';
    sendJSON('POST', '/api/about-you', {show_study_tools: on}).then(function (x) {
      if (!x.httpOk) { said.textContent = tr('Not changed: ' + (x.message || x.detail || 'error')); return; }
      applyUserKind(x.user_kind, x.show_study_tools);
      requestAnimationFrame(placeLenses);
    }).catch(function (e) { said.textContent = tr('Not changed: ' + e.message); });
  });
  choiceRow(s, 'lang', 'Language', [['en', 'English'], ['zh-HK', '繁體中文']], typeof uiLang !== 'undefined' ? uiLang : 'en', function (v) {
    if (typeof setUiLang === 'function') setUiLang(v);
  });
  var moreLook = document.createElement('details'), moreSum = el('summary', null, 'More look options'), moreBody = el('div', 'fold-body');
  moreLook.className = 'fold';
  moreLook.appendChild(moreSum); moreLook.appendChild(moreBody);
  choiceRow(moreBody, 'water', 'Moving water', [['on', 'On'], ['off', 'Off']], look.water ? 'on' : 'off', function (v) { saveLook({water: v === 'on'}, said).catch(quiet); });
  if (!Water.ok) moreBody.appendChild(el('div', 'muted small', 'This window cannot draw the moving water, so a still background is used.'));
  choiceRow(moreBody, 'width', 'Page width', [['normal', 'Normal'], ['wide', 'Wide']], root.dataset.width, function (v) {
    var before = root.dataset.width; setPageWidth(v);
    saveLook({width: v}, said).catch(function () { setPageWidth(before); requestAnimationFrame(placeLenses); });
  });
  moreLook.addEventListener('toggle', function () { if (moreLook.open) placeLenses(); Water.redraw(); });
  s.appendChild(moreLook);
  s.appendChild(said);
}

/* App updates from GitHub Releases (only called when the owner clicks the button). */
function loadAppUpdate(host) {
  var s = sec(host, 'App updates'), body = el('div'); s.appendChild(body);
  var info = el('p', 'muted small', 'Check GitHub Releases for a newer version of Deskside.');
  var verRow = el('div', 'crow'), verLabel = el('span', null, 'Current version'), verVal = el('span', 'num muted', '-');
  verRow.appendChild(verLabel); verRow.appendChild(verVal);
  var bar = el('div', 'dl-bar'), fill = el('b'); bar.hidden = true; bar.appendChild(fill);
  bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', 'Update download');
  bar.setAttribute('aria-valuemin', '0'); bar.setAttribute('aria-valuemax', '100');
  var notes = el('div', 'muted small'); notes.hidden = true;
  var btns = el('div', 'pd-btns');
  var checkBtn = btn('Check for updates'), dlBtn = btn('Download update', 'primary'), instBtn = btn('Install update', 'primary');
  var openLink = el('a', 'btn', 'Open release page'); openLink.target = '_blank'; openLink.rel = 'noopener noreferrer'; openLink.hidden = true;
  dlBtn.hidden = true; instBtn.hidden = true;
  btns.appendChild(checkBtn); btns.appendChild(dlBtn); btns.appendChild(instBtn); btns.appendChild(openLink);
  var msg = el('div', 'pl-msg'); msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  [verRow, info, notes, bar, btns, msg].forEach(function (n) { body.appendChild(n); });
  var timer = null;

  function render(d) {
    clearTimeout(timer);
    if (!body.isConnected || !d) return;
    verVal.textContent = d.current_version || '-';
    if (d.html_url) openLink.href = d.html_url;
    var pct = d.total_bytes ? Math.floor(100 * d.done_bytes / d.total_bytes) : 0;
    bar.hidden = !d.running; fill.style.width = pct + '%'; bar.setAttribute('aria-valuenow', String(pct));
    checkBtn.disabled = !!d.running || !!d.offline;
    dlBtn.hidden = !d.update_available || !d.has_asset || !!d.downloaded || !!d.running;
    dlBtn.disabled = !!d.offline;
    instBtn.hidden = !d.update_available || !d.downloaded || !!d.running;
    openLink.hidden = !d.checked || !d.html_url;
    if (d.offline) {
      info.textContent = tr('Offline mode is on. Turn it off to check for updates.');
    } else if (d.running) {
      info.textContent = d.phase === 'checking'
        ? tr('Checking the downloaded file...')
        : (tr('Downloading update') + ': ' + pct + '%');
      timer = setTimeout(poll, 1200);
    } else if (d.update_available) {
      info.textContent = tr('New version available') + ': ' + d.latest_version + (d.asset_size ? ' (' + (d.asset_size / 1e6).toFixed(1) + ' MB)' : '');
      if (d.release_notes) { notes.textContent = d.release_notes; notes.hidden = false; } else notes.hidden = true;
      if (d.downloaded) {
        msg.textContent = tr(d.sha256_verified ? 'Update downloaded and verified. Press Install update to open the installer.' : 'Update downloaded. Press Install update to open the installer.');
      }
    } else if (d.checked) {
      info.textContent = tr('You are on the latest version.');
      notes.hidden = true;
    }
    if (d.error) msg.textContent = tr(d.error);
  }
  function poll() {
    getJSON('/api/app-update').then(render).catch(function () {});
  }
  checkBtn.onclick = function () {
    checkBtn.disabled = true; msg.textContent = tr('Checking GitHub...');
    sendJSON('POST', '/api/app-update/check', {}).then(function (r) {
      if (!r.httpOk) { msg.textContent = tr(r.message || r.detail || 'Could not check for updates.'); checkBtn.disabled = false; return; }
      msg.textContent = ''; render(r);
    }).catch(function () { msg.textContent = tr('Could not reach GitHub. Check your internet connection.'); checkBtn.disabled = false; });
  };
  dlBtn.onclick = function () {
    dlBtn.disabled = true; msg.textContent = '';
    sendJSON('POST', '/api/app-update/download', {}).then(function (r) {
      if (!r.httpOk) { msg.textContent = tr(r.message || r.detail || 'Could not start the download.'); dlBtn.disabled = false; return; }
      render(r);
    }).catch(function () { msg.textContent = tr('Could not start the download.'); dlBtn.disabled = false; });
  };
  instBtn.onclick = function () {
    instBtn.disabled = true;
    sendJSON('POST', '/api/app-update/install', {}).then(function (r) {
      instBtn.disabled = false;
      msg.textContent = tr(r.message || r.detail || '');
    }).catch(function () { instBtn.disabled = false; msg.textContent = tr('Could not open the installer.'); });
  };
  poll();
}
/* What the server has. "Water off" used to be kept only in this window: it moves to the server once. */
function lookFromServer(l) {
  var old = storeGet('cs.motion');
  if (old === 'off' && l.water !== false) {
    l = {theme: l.theme, water: false};
    sendJSON('PUT', '/api/look', {water: false}).then(function (r) { if (r.httpOk) storeDrop('cs.motion'); }).catch(function () {});
  } else if (old !== null) storeDrop('cs.motion');
  savedLook = l; setLook(l);
}

function loadPrivacyLink(host) {
  var pv = sec(host, 'Privacy'), go = btn('Open the privacy page');
  pv.appendChild(el('p', 'muted small', 'What the AI did, what left this PC, and how your mail is checked.'));
  go.onclick = function () { location.hash = '#privacy'; }; pv.appendChild(go);
}
function loadThisPc(host) {
  var sys = sec(host, 'This PC'), sBody = el('div'); sys.appendChild(sBody);
  var t = S.tel;
  var checks = t && t.systems && t.systems.checks ? Object.keys(t.systems.checks).map(function (k) { return cap(k) + ': ' + (t.systems.checks[k] ? 'running' : 'not running'); }).join(', ') : '-';
  kvl({'Runs on': 'This PC only, 127.0.0.1', Model: t ? t.model : '-', 'Parts running': t && t.systems ? t.systems.linked + ' of ' + t.systems.total : '-', Detail: checks}, sBody);
}
function loadComplianceCheck(host) {
  var cp = sec(host, 'Data-protection check', null), cBody = el('div'); cp.appendChild(cBody);
  getJSON('/api/compliance').then(function (d) {
    cp.querySelector('.sec-head').appendChild(el('span', 'tag quiet num', d.score));
    (d.checks || []).forEach(function (k) {
      var row = el('div', 'crow'), left = el('span', null, k.id + ': ' + k.control);
      row.appendChild(left); row.appendChild(el('span', 'tag ' + (k.passed === null ? 'quiet' : k.passed ? 'ok' : 'danger'), k.passed === null ? 'No data yet' : k.passed ? 'Pass' : 'Fail'));
      cBody.appendChild(row);
    });
    if (d.disclaimer) cBody.appendChild(el('div', 'muted small', d.disclaimer));
  }).catch(function (e) { loadError(cBody, e); });
}
function loadPipelineRuns(host) {
  var pl = sec(host, 'Pipeline runs', null), pBody = el('div'); pl.appendChild(pBody);
  getJSON('/api/pipeline').then(function (d) {
    if (!d.stages || !d.stages.length) { empty(pBody, 'No runs recorded yet.'); return; }
    table([['Stage', 'stage', stageName], ['Step', 'node_name'], ['Runs', 'runs'], ['Average ms', 'avg_ms'], ['Not ok', 'non_ok']], d.stages, pBody);
    pBody.appendChild(el('div', 'muted small', 'Failed items waiting: ' + d.dead_letters));
  }).catch(function (e) { loadError(pBody, e); });
}

