/* The AI helper in plain words: is it on, and one button to turn it on or off. File paths, experts and the
   screen-reading helper stay in Advanced settings, Model. */
function loadAiHelper(host) {
  var s = sec(host, 'AI helper'), body = el('div'); s.appendChild(body);
  var line = el('div', 'crow'), text = el('span'), tg = el('span', 'tag quiet', '...');
  line.appendChild(text); line.appendChild(tg); body.appendChild(line);
  var note = el('div', 'muted small'), btns = el('div', 'pd-btns'), go = btn('Turn on', 'primary'), off = btn('Turn off');
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  btns.appendChild(go); btns.appendChild(off); body.appendChild(note); body.appendChild(btns); body.appendChild(status);
  var timer = null, setup = el('div'); body.appendChild(setup);
  var speed = el('div'); speed.hidden = true; body.appendChild(speed);  // offered only when the AI is set up without its speed-up file
  aiSetupBox(speed, {what: 'speed', label: 'Make the AI faster', intro: 'Optional. A small extra file that lets the AI write faster. The answers stay the same.',
    doneText: 'The speed-up file is on this PC. It is used the next time the AI starts.',
    onChange: function (x) { if (!x.installed) getJSON('/api/ai-setup').then(function (m) { speed.hidden = !m.installed || !x.supported; }).catch(function () {}); }});
  function render() {
    getJSON('/api/model-server').then(function (d) {
      var on = d.up && !d.crashed;
      text.textContent = on ? 'On. It reads your mail and answers your questions, all on this PC.'
        : d.loading ? 'Starting... this can take a minute.'
        : d.crashed ? 'It stopped unexpectedly.'
        : d.on_demand ? 'Resting. It loads again when you chat, unless you turned it off.'
        : 'Off. The app still works, but answers are simpler.';
      tg.className = 'tag ' + (on ? 'ok' : d.loading || d.crashed ? 'notice' : 'quiet');
      tg.textContent = on ? 'On' : d.loading ? 'Starting' : d.crashed ? 'Stopped' : d.on_demand ? 'Resting' : 'Off';
      var canStart = d.crashed ? d.can_restart : d.can_start_base;
      go.textContent = d.crashed ? 'Restart' : 'Turn on';
      go.hidden = on || d.loading || !canStart; go.disabled = false;
      off.hidden = !d.started_here || (!on && !d.loading);
      if (!on && !d.loading && !canStart && !setup.childNodes.length) aiSetupBox(setup, {onChange: function (x) { if (x.installed && !x.running) { clear(setup); render(); } }});
      if (d.loading || (d.started_here && !d.up && !d.crashed)) { clearTimeout(timer); timer = setTimeout(render, 3000); }
    }).catch(function (e) { text.textContent = ''; loadError(body, e); });
  }
  go.onclick = function () {
    go.disabled = true; status.textContent = 'Turning on...';
    var crashed = go.textContent === 'Restart';
    sendJSON('POST', crashed ? '/api/model-server/restart' : '/api/model-server/start', crashed ? {} : {experts: false}).then(function (x) { status.textContent = x.message || ''; render(); });
  };
  off.onclick = function () { off.disabled = true; status.textContent = 'Turning off...'; sendJSON('POST', '/api/model-server/stop', {}).then(function (x) { status.textContent = x.message || ''; off.disabled = false; render(); }); };
  render();
}

/* The background switch: light checks all day, the AI only at reading times (docs/BACKGROUND_SPEC.md). */
function loadBackground(host) {
  var s = sec(host, 'Work in the background'), body = el('div'); s.appendChild(body);
  var line = el('div', 'crow'), text = el('span'), seg = el('div', 'seg'), btns = {};
  seg.id = 'background-seg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'Work in the background');
  seg.appendChild(el('span', 'lens')).setAttribute('aria-hidden', 'true');
  line.appendChild(text); line.appendChild(seg); body.appendChild(line);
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
      text.textContent = d.running ? (on ? 'Running, and starts when you sign in.' : 'Running until you turn off the PC.')
        : on ? 'Starts the next time you sign in.' : 'Off. Nothing is checked while the app is closed.';
      btns.On.setAttribute('aria-pressed', String(on)); btns.Off.setAttribute('aria-pressed', String(!on));
      btns.On.disabled = d.autostart === null; btns.Off.disabled = d.autostart === null;
      placeLenses();
    }).catch(function (e) { text.textContent = ''; loadError(status, e); });
  }
  render();
}

/* Settings shows only what a student needs; everything else loads under one "Show advanced settings" button
   (the full list with its jump bar is unchanged there). */
var settingsAdvancedOpen = false, openAdvancedSettings = function () {};
function loadSettings() {
  var host = $('p-settings'); clear(host);
  host.appendChild(el('p', 'muted set-intro', 'Just the basics. Most people never need anything else; the rest is under Advanced settings at the bottom.'));
  loadAiHelper(host);
  loadBackground(host);
  loadVoice(host);
  if (typeof loadWinNotifySettings === 'function') loadWinNotifySettings(host);
  loadSetupChecklist(host);
  loadMailAccount(host);
  var bg = sec(host, 'Moving background'), crow = el('div', 'crow');
  crow.appendChild(el('span', null, 'Moving water behind the panels'));
  var seg = el('div', 'seg'); seg.id = 'motion-seg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'Moving background');
  seg.appendChild(el('span', 'lens')).setAttribute('aria-hidden', 'true');
  ['On', 'Off'].forEach(function (lab) {
    var b = el('button', null, lab); b.type = 'button'; b.dataset.motion = lab.toLowerCase();
    b.setAttribute('aria-pressed', String((lab === 'On') === motionOn));
    seg.appendChild(b);
  });
  function setMotion(on) {
    motionOn = on; storeSet('cs.motion', on ? 'on' : 'off'); Water.setEnabled(on);
    $$('#motion-seg button').forEach(function (b) { b.setAttribute('aria-pressed', String((b.dataset.motion === 'on') === on)); });
    placeLenses(); Water.redraw();
  }
  seg.addEventListener('click', function (e) { var b = e.target.closest('button'); if (b) setMotion(b.dataset.motion === 'on'); });
  segKeys(seg, function () { return $$('#motion-seg button'); }, function () { return seg.querySelector('[aria-pressed="true"]'); }, function (b) { setMotion(b.dataset.motion === 'on'); });
  crow.appendChild(seg); bg.appendChild(crow);
  if (!Water.ok) bg.appendChild(el('div', 'muted small', 'This window cannot draw the moving background, so a still one is used.'));

  var advWrap = el('div', 'adv'), advBtn = el('button', 'btn adv-toggle'); advBtn.type = 'button';
  advBtn.setAttribute('aria-expanded', 'false'); advBtn.setAttribute('aria-controls', 'set-advanced');
  var advHint = el('div', 'muted small', word('Model files, Chrome, school sites,', 'Model files, Chrome, websites,') + ' Discord, your data, privacy checks and more.');
  var advHost = el('div'); advHost.id = 'set-advanced'; advHost.hidden = true;
  advWrap.appendChild(advBtn); advWrap.appendChild(advHint); host.appendChild(advWrap); host.appendChild(advHost);
  function showAdv(on) {
    settingsAdvancedOpen = on; advHost.hidden = !on;
    advBtn.textContent = on ? 'Hide advanced settings' : 'Show advanced settings';
    advBtn.setAttribute('aria-expanded', String(on)); advHint.hidden = on;
    if (on && !advHost.childNodes.length) loadAdvancedSettings(advHost);
  }
  advBtn.onclick = function () { showAdv(!settingsAdvancedOpen); if (settingsAdvancedOpen) advBtn.scrollIntoView({behavior: 'smooth', block: 'start'}); };
  openAdvancedSettings = function () { showAdv(true); };
  showAdv(settingsAdvancedOpen);
  if (S.pendingSettingsSection) jumpToPendingSettingsSection();
}

function loadAdvancedSettings(host) {
  var pv = sec(host, 'Privacy'), go = btn('Open the privacy page');
  pv.appendChild(el('p', 'muted small', 'What the AI did, what left this PC, and how your mail is checked.'));
  go.onclick = function () { location.hash = '#privacy'; }; pv.appendChild(go);
  loadModelServer(host); loadAgentChrome(host); loadSendingAndNotes(host); loadSites(host); if (isStudent()) loadGrades(host); loadPromoSenders(host); loadSkippedReview(host); loadLessons(host); loadDiscordBot(host); loadDiscordDetail(host); loadPairing(host); loadPersonalDetails(host);
  loadMemory(host); loadSkills(host); loadMyData(host); loadHealthSettings(host); loadAccountVaults(host); loadExperts(host); loadPortalPages(host); loadTranscripts(host); loadTimeline(host);
  setTimeout(function () { settingsNav(host); }, 0);
  var sys = sec(host, 'This PC'), sBody = el('div'); sys.appendChild(sBody);
  var t = S.tel;
  var checks = t && t.systems && t.systems.checks ? Object.keys(t.systems.checks).map(function (k) { return cap(k) + ': ' + (t.systems.checks[k] ? 'running' : 'not running'); }).join(', ') : '-';
  kvl({'Runs on': 'This PC only, 127.0.0.1', Model: t ? t.model : '-', 'Parts running': t && t.systems ? t.systems.linked + ' of ' + t.systems.total : '-', Detail: checks}, sBody);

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

  var pl = sec(host, 'Pipeline runs', null), pBody = el('div'); pl.appendChild(pBody);
  getJSON('/api/pipeline').then(function (d) {
    if (!d.stages || !d.stages.length) { empty(pBody, 'No runs recorded yet.'); return; }
    table([['Stage', 'stage', stageName], ['Step', 'node_name'], ['Runs', 'runs'], ['Average ms', 'avg_ms'], ['Not ok', 'non_ok']], d.stages, pBody);
    pBody.appendChild(el('div', 'muted small', 'Failed items waiting: ' + d.dead_letters));
  }).catch(function (e) { loadError(pBody, e); });
}

