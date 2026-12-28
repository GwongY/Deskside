/* ---------------------------------------------------------------- state shared by the parts below */
var S = {view: 'home', dataLabel: null, simulated: false, telemActive: false, chatBusy: false,
         skew: 0, quarantined: null, lastEventTs: null, tel: null, chatHistory: []};
var STAGES = ['ingest', 'triage', 'extract', 'verify', 'scout_propose', 'commit'];
var STAGE_LABEL = {ingest: 'Ingest', triage: 'Triage', extract: 'Extract', verify: 'Verify', scout_propose: 'Scout', commit: 'Commit', quarantine: 'Quarantine', dead_letter: 'Failed'};
function stageName(n) { return STAGE_LABEL[n] || cap(n); }

function updateEnergy() { Water.energyT = (S.telemActive || S.chatBusy) ? 1 : 0; }
function pendingCount() { return document.querySelectorAll('.region.live').length; }
function updateWarm() {
  var r = $('home-panel').getBoundingClientRect(), x = (r.left + r.width / 2) / innerWidth;
  Water.warmX = (x > 0 && x < 1) ? x : .8;
  var n = pendingCount();
  root.classList.toggle('pending', n > 0);
  Water.warmT = (n > 0 && S.view === 'ask') ? .85 : 0;
  if (reduce) { Water.warm = Water.warmT; Water.redraw(); }
}
function screenPosOf(stage) {
  if (S.view === 'graph') { var p = Graph.screenPos(stage); if (p) return p; }
  var s = $('st-' + stage);
  if (s && S.view === 'privacy') { var r = s.getBoundingClientRect(); if (r.width) return {x: r.left + r.width / 2, y: r.top + r.height / 2}; }
  var sd = document.querySelector('.view:not([hidden])').getBoundingClientRect();
  return {x: sd.left + sd.width / 2, y: sd.top + 80};
}
function alarmAtStage(stage) {
  var p = screenPosOf(stage);
  Water.alarmAt(Math.min(Math.max(p.x / innerWidth, 0), 1), 1 - Math.min(Math.max(p.y / innerHeight, 0), 1));
}

/* ---------------------------------------------------------------- views and hash routes */
var nav = $('nav');
var VIEWS = ['home', 'ask', 'schedule', 'vault', 'friends', 'settings', 'privacy', 'graph'];
function viewBox(v) { return $(v === 'ask' ? 'v-home' : 'v-' + v); }  // Home and Ask are one panel (one message box)
function placeLenses() {
  var mb = document.querySelector('#motion-seg [aria-pressed="true"]');
  if (mb) placeLens($('motion-seg'), mb, 'lens-motion');
  var wb = document.querySelector('#width-seg [aria-pressed="true"]');
  if (wb) placeLens($('width-seg'), wb, 'lens-width');
  var bb = document.querySelector('#background-seg [aria-pressed="true"]');
  if (bb) placeLens($('background-seg'), bb, 'lens-background');
  var vb = document.querySelector('#voice-seg [aria-pressed="true"]');
  if (vb) placeLens($('voice-seg'), vb, 'lens-voice');
}
function showView(name) {
  var prev = S.view; S.view = name;
  VIEWS.forEach(function (v) { viewBox(v).hidden = true; });
  viewBox(name).hidden = false;
  var navName = name === 'graph' || name === 'privacy' ? 'settings' : name;
  $$('#nav button').forEach(function (b) { if (b.dataset.view === navName) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); });
  root.classList.toggle('graphmode', name === 'graph');
  root.classList.toggle('askmode', name === 'ask');
  if (prev === 'graph' && name !== 'graph') Graph.stop();
  if (name === 'graph') { requestAnimationFrame(function () { Graph.start(); }); }
  if (name === 'home') loadHome();
  if (name === 'ask') log.scrollTop = log.scrollHeight;
  if (name === 'privacy') onTrustOpen();
  if (name === 'schedule') loadSchedule();
  if (name === 'vault') loadVault();
  if (name === 'friends' && typeof loadFriends === 'function') loadFriends();
  if (name === 'settings') loadSettings();
  requestAnimationFrame(function () { placeLenses(); updateWarm(); Water.redraw(); });
}
function route() {
  var h = (location.hash || '').replace('#', '') || 'home';
  if (h === 'trust') h = 'privacy';
  showView(VIEWS.indexOf(h) < 0 ? 'home' : h);
}
nav.addEventListener('click', function (e) { var b = e.target.closest('button'); if (b) location.hash = '#' + b.dataset.view; });
segKeys(nav, function () { return $$('#nav button'); }, function () { return nav.querySelector('[aria-current="page"]') || nav.querySelector('button'); },
  function (b) { location.hash = '#' + b.dataset.view; });
addEventListener('hashchange', route);
addEventListener('resize', function () { placeLenses(); updateWarm(); });
$('privacy-back').addEventListener('click', function () { location.hash = '#settings'; });

