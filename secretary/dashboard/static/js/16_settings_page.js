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
  loadTalk(host);
  loadBackground(host);
  if (typeof loadWinNotifySettings === 'function') loadWinNotifySettings(host);
  loadSetupChecklist(host);
  loadMailAccount(host);
  loadPageWidth(host);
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

function loadPageWidth(host) {
  var s = sec(host, 'Page width'), row = el('div', 'crow'), seg = el('div', 'seg'), said = el('div', 'muted small');
  row.appendChild(el('span', null, 'How wide the middle of the screen is'));
  seg.id = 'width-seg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'Page width'); said.setAttribute('role', 'status');
  seg.appendChild(el('span', 'lens')).setAttribute('aria-hidden', 'true');
  [['normal', 'Normal'], ['wide', 'Wide']].forEach(function (o) {
    var b = el('button', null, o[1]); b.type = 'button'; b.dataset.width = o[0]; b.setAttribute('aria-pressed', String(root.dataset.width === o[0]));
    b.onclick = function () {
      var before = root.dataset.width; said.textContent = '';
      setPageWidth(o[0]); requestAnimationFrame(placeLenses);
      sendJSON('PUT', '/api/look', {width: o[0]}).then(function (r) { if (!r.httpOk) throw new Error(r.message || 'not saved'); })
        .catch(function (e) { setPageWidth(before); requestAnimationFrame(placeLenses); said.textContent = 'Not changed: ' + e.message; });
    };
    seg.appendChild(b);
  });
  row.appendChild(seg); s.appendChild(row); s.appendChild(said);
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

