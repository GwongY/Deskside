/* ---------------------------------------------------------------- state shared by the parts below */
var S = {view: 'home', pane: 'ask', dataLabel: null, simulated: false, telemActive: false, chatBusy: false,
         skew: 0, quarantined: null, lastEventTs: null, tel: null, chatHistory: []};
var STAGES = ['ingest', 'triage', 'extract', 'verify', 'scout_propose', 'commit'];
var STAGE_LABEL = {ingest: 'Ingest', triage: 'Triage', extract: 'Extract', verify: 'Verify', scout_propose: 'Scout', commit: 'Commit', quarantine: 'Quarantine', dead_letter: 'Failed'};
function stageName(n) { return STAGE_LABEL[n] || cap(n); }

function updateEnergy() { Water.energyT = (S.telemActive || S.chatBusy) ? 1 : 0; }
function pendingCount() { return document.querySelectorAll('.region.live').length; }
function updateWarm() {
  var r = $('side').getBoundingClientRect(), x = (r.left + r.width / 2) / innerWidth;
  Water.warmX = (x > 0 && x < 1) ? x : .8;
  var n = pendingCount();
  root.classList.toggle('pending', n > 0);
  Water.warmT = (n > 0 && S.view === 'home') ? .85 : 0;
  if (reduce) { Water.warm = Water.warmT; Water.redraw(); }
}
function screenPosOf(stage) {
  if (S.view === 'graph') { var p = Graph.screenPos(stage); if (p) return p; }
  var s = $('st-' + stage);
  if (s && S.view === 'home' && S.pane === 'trust') { var r = s.getBoundingClientRect(); if (r.width) return {x: r.left + r.width / 2, y: r.top + r.height / 2}; }
  var sd = $('side').getBoundingClientRect();
  return {x: sd.left + sd.width / 2, y: sd.top + 80};
}
function alarmAtStage(stage) {
  var p = screenPosOf(stage);
  Water.alarmAt(Math.min(Math.max(p.x / innerWidth, 0), 1), 1 - Math.min(Math.max(p.y / innerHeight, 0), 1));
}

/* ---------------------------------------------------------------- views and hash routes */
var nav = $('nav'), sw = $('switch');
var VIEWS = ['home', 'schedule', 'vault', 'friends', 'settings', 'graph'];
function placeLenses() {
  placeLens(nav, nav.querySelector('[aria-current="page"]'), 'lens-nav');
  placeLens(sw, sw.querySelector('[aria-selected="true"]'), 'lens-switch');
  var mb = document.querySelector('#motion-seg [aria-pressed="true"]');
  if (mb) placeLens($('motion-seg'), mb, 'lens-motion');
  var bb = document.querySelector('#background-seg [aria-pressed="true"]');
  if (bb) placeLens($('background-seg'), bb, 'lens-background');
  var vb = document.querySelector('#voice-seg [aria-pressed="true"]');
  if (vb) placeLens($('voice-seg'), vb, 'lens-voice');
}
function showView(name) {
  var prev = S.view; S.view = name;
  VIEWS.forEach(function (v) { $('v-' + v).hidden = v !== name; });
  var navName = name === 'graph' ? 'home' : name;
  $$('#nav button').forEach(function (b) { if (b.dataset.view === navName) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); });
  root.classList.toggle('graphmode', name === 'graph');
  root.classList.toggle('flatview', name !== 'home' && name !== 'graph');
  root.classList.remove('sheet-open'); $('sheetbar').setAttribute('aria-expanded', 'false');
  if (prev === 'graph' && name !== 'graph') Graph.stop();
  if (name === 'graph') { requestAnimationFrame(function () { Graph.start(); }); }
  if (name === 'home') loadHome();
  if (name === 'schedule') loadSchedule();
  if (name === 'vault') loadVault();
  if (name === 'friends' && typeof loadFriends === 'function') loadFriends();
  if (name === 'settings') loadSettings();
  requestAnimationFrame(function () { placeLenses(); updateWarm(); Water.redraw(); });
}
function showPane(name) {
  S.pane = name;
  $$('#switch [role=tab]').forEach(function (b) { b.setAttribute('aria-selected', String(b.dataset.pane === name)); });
  $$('.pane').forEach(function (p) { p.classList.toggle('on', p.id === 'pane-' + name); });
  placeLens(sw, sw.querySelector('[data-pane="' + name + '"]'), 'lens-switch');
  if (name === 'trust') onTrustOpen();
  updateWarm();
}
function route() {
  var h = (location.hash || '').replace('#', '') || 'home', pane = null;
  if (h === 'trust' || h === 'ask') { pane = h; h = 'home'; }
  if (VIEWS.indexOf(h) < 0) h = 'home';
  showView(h);
  if (pane) showPane(pane);
}
nav.addEventListener('click', function (e) { var b = e.target.closest('button'); if (b) location.hash = '#' + b.dataset.view; });
segKeys(nav, function () { return $$('#nav button'); }, function () { return nav.querySelector('[aria-current="page"]') || nav.querySelector('button'); },
  function (b) { location.hash = '#' + b.dataset.view; });
sw.addEventListener('click', function (e) { var b = e.target.closest('[role=tab]'); if (b) showPane(b.dataset.pane); });
segKeys(sw, function () { return $$('#switch [role=tab]'); }, function () { return sw.querySelector('[aria-selected="true"]'); },
  function (b) { showPane(b.dataset.pane); });
addEventListener('hashchange', route);
addEventListener('resize', function () { placeLenses(); updateWarm(); });
$('sheetbar').addEventListener('click', function () {
  root.classList.add('sheet-open'); this.setAttribute('aria-expanded', 'true');
  requestAnimationFrame(function () { placeLenses(); updateWarm(); $('chat-input').focus({preventScroll: true}); });
});
function closeSheet() { root.classList.remove('sheet-open'); $('sheetbar').setAttribute('aria-expanded', 'false'); requestAnimationFrame(updateWarm); }
$('sheet-close').addEventListener('click', function () { closeSheet(); $('sheetbar').focus(); });
addEventListener('keydown', function (e) { if (e.key === 'Escape' && root.classList.contains('sheet-open')) { closeSheet(); $('sheetbar').focus(); } });

