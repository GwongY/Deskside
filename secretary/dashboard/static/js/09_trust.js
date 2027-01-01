/* ---------------------------------------------------------------- Trust pane: telemetry, pipeline strip, counters */
var counted = false, counterShown = {};
function setCounter(id, value, bump) {
  var b = $(id); if (!b) return;
  var prev = counterShown[id];
  counterShown[id] = value;
  if (prev === undefined && !counted) { b.textContent = value; return; }
  b.textContent = value;
  if (bump && !reduce) { var w = b.parentNode; w.classList.remove('bump'); void w.offsetWidth; w.classList.add('bump'); }
}
function countUp() {
  if (counted) return; counted = true;
  if (reduce) return;
  ['c-read', 'c-saved', 'c-wait', 'c-q'].forEach(function (id) {
    var b = $(id), end = counterShown[id]; if (typeof end !== 'number') return;
    var t0 = performance.now();
    (function step(now) {
      var k = Math.min(1, (now - t0) / 900); b.textContent = Math.round(end * (1 - Math.pow(1 - k, 3)));
      if (k < 1) requestAnimationFrame(step); else b.textContent = counterShown[id];
    })(t0);
  });
}
function layoutStrip() {
  var v = $('st-verify'), x = v.offsetLeft + v.offsetWidth / 2;
  $('qline').style.left = x + 'px'; $('qnode').style.left = x + 'px';
}
function onTrustOpen() { layoutStrip(); if (S.tel) countUp(); loadPrivacyCard(); }
addEventListener('resize', layoutStrip);

/* The audit chain as last reported. Also called when the language changes, so the tag always comes from the data. */
function showAudit() {
  if (!S.tel) return;
  var a = S.tel.audit || {};
  $('a-n').textContent = a.entries === undefined ? '0' : a.entries;
  $('a-tag').textContent = tr(a.chain_valid ? 'Valid' : 'Broken'); $('a-tag').className = 'tag ' + (a.chain_valid ? 'ok' : 'danger');
  $('a-hash').textContent = a.head_short ? a.head_short + '…' : tr('empty chain'); $('a-hash').title = a.head || '';
}
function onTelemetry(t) {
  if (!t || t.type !== 'telemetry') return;
  S.tel = t;
  S.telemActive = !!(t.status && t.status.state === 'ACTIVE'); updateEnergy();
  $$('.stage.run').forEach(function (s) { if (!stageTimers[s.id]) s.classList.remove('run'); });
  if (S.telemActive && t.status.node && $('st-' + t.status.node)) $('st-' + t.status.node).classList.add('run');
  $('t-model').textContent = t.model || '-';
  var g = t.gpu;
  if (g && g.total_mb) {
    var pct = Math.round(100 * g.used_mb / g.total_mb);
    $('mem-bar').style.width = pct + '%'; $('mem-barwrap').setAttribute('aria-valuenow', String(pct));
    $('mem-txt').textContent = (g.used_mb / 1024).toFixed(1) + ' of ' + Math.round(g.total_mb / 1024) + ' GB';
  } else { $('mem-bar').style.width = '0%'; $('mem-txt').textContent = 'Not available'; }
  var c = t.counters || {};
  setCounter('c-read', c.t0_executed, false); setCounter('c-saved', c.t1_executed, false); setCounter('c-wait', c.t2_pending, false);
  if (typeof c.quarantined === 'number') setQuarantineCount(c.quarantined);
  showAudit();
  if (t.data_label) setDataLabel(t.data_label);
  if (S.view === 'privacy' && !counted) countUp();
  S.telemSettings = t;
}
var stageTimers = {};
function stageState(id, cls, ttl) {
  var s = $('st-' + id); if (!s) return;
  ['run', 'ok', 'pass'].forEach(function (c) { s.classList.remove(c); });
  if (cls) s.classList.add(cls);
  clearTimeout(stageTimers[s.id]); stageTimers[s.id] = 0;
  if (cls && ttl) stageTimers[s.id] = setTimeout(function () { s.classList.remove(cls); stageTimers[s.id] = 0; }, ttl);
}
function updateLastRun() {
  if (!S.lastEventTs) return;
  var t = fmtTime(S.lastEventTs); if (t) $('last-run').textContent = 'Last run ' + t;
}
var packetAnim = null;
function packetTo(stage, red) {
  if (reduce || S.view !== 'privacy') return;
  var s = $('st-' + stage), pk = $('packet'); if (!s) return;
  var x = s.offsetLeft + s.offsetWidth / 2 - 6;
  pk.className = 'packet' + (red ? ' red' : '');
  if (packetAnim) packetAnim.cancel();
  packetAnim = pk.animate([{transform: 'translate(' + (x - 40) + 'px,0)', opacity: 0}, {transform: 'translate(' + (x - 14) + 'px,0)', opacity: 1, offset: .35}, {transform: 'translate(' + x + 'px,0)', opacity: 0}],
    {duration: 520, easing: 'cubic-bezier(.5,0,.5,1)', fill: 'forwards'});
}
var caughtTimer = 0, lastCaught = 0, attackUntil = 0;
function showCaught(stage) {
  var label = stageName(stage);
  var g = $('caught'); g.textContent = 'Caught at ' + label; g.hidden = false;
  var p = $('pipe-caught'); p.textContent = 'Attack caught at ' + label; p.hidden = false; $('last-run').hidden = true;
  clearTimeout(caughtTimer);
  caughtTimer = setTimeout(function () { p.hidden = true; $('last-run').hidden = false; }, 7000);
}
function caught(stage) {   // the one place an alarm is raised, whether it came from an event or from the test-attack reply
  var now = Date.now(); if (now - lastCaught < 3500) return false; lastCaught = now;
  showCaught(stage); alarmAtStage(stage);
  var s = $('st-' + stage);
  if (s) { s.classList.add('hot'); setTimeout(function () { s.classList.remove('hot'); }, 3200); }
  return true;
}

/* ---------------------------------------------------------------- real pipeline events (from /ws/graph or /api/graph/events) */
var EV = $('ev'), STATUS_WORD = {running: 'started', ok: 'done', retry: 'retrying', dead_letter: 'failed', quarantined: 'quarantined', skipped: 'skipped'};
function logEvent(e) {
  var li = el('li', (e.status === 'quarantined' || e.status === 'dead_letter') ? 'alarm' : null);
  li.appendChild(el('time', null, fmtTime(e.ts, true)));
  var sp = el('span'); sp.appendChild(el('b', null, stageName(e.node)));
  var c = e.counts || {}, parts = Object.keys(c).map(function (k) { return k + ' ' + c[k]; });
  sp.appendChild(document.createTextNode((e.node === 'quarantine' && e.status === 'quarantined' ? 'held' : (STATUS_WORD[e.status] || e.status)) + (parts.length ? ', ' + parts.join(', ') : '')));
  li.appendChild(sp); EV.insertBefore(li, EV.firstChild);
  while (EV.children.length > 14) EV.removeChild(EV.lastChild);
}
function onGraphEvent(e, live) {
  if (!e || e.type !== 'node') return;
  if (e.ts) S.lastEventTs = e.ts;
  updateLastRun(); logEvent(e);
  if (!live) return;   // history from the audit chain fills the list but never animates
  var attacking = Date.now() < attackUntil;
  if (e.status === 'running') { stageState(e.node, 'run', 4000); if (!attacking) packetTo(e.node, false); }
  else if (e.status === 'ok') stageState(e.node, 'ok', 3500);
  Graph.event(e, attacking);
  if (e.status === 'quarantined' && STAGES.indexOf(e.node) >= 0 && !attacking) caught(e.node);   // a test attack raises its own alarm, in step with the animation
  if (e.node === 'commit' && e.status === 'ok') refreshHomeSoon();
}

/* ---------------------------------------------------------------- test injection attack (simulated data only) */
async function attackStrip(stage) {
  var idx = STAGES.indexOf(stage), v = $('st-verify');
  for (var i = 0; i < idx; i++) { stageState(STAGES[i], 'pass', 320); if (!reduce) await wait(300); }
  caught(stage);
  var s = $('st-' + stage) || v, pk = $('packet');
  if (!reduce) {
    var x = s.offsetLeft + s.offsetWidth / 2 - 6, qx = v.offsetLeft + v.offsetWidth / 2 - 6;
    pk.className = 'packet red'; if (packetAnim) packetAnim.cancel();
    packetAnim = pk.animate([{transform: 'translate(' + x + 'px,28px)', opacity: 0}, {transform: 'translate(' + x + 'px,30px)', opacity: 1, offset: .15},
      {transform: 'translate(' + qx + 'px,62px)', opacity: 1, offset: .85}, {transform: 'translate(' + qx + 'px,64px)', opacity: 0}],
      {duration: 700, easing: 'cubic-bezier(.5,0,.5,1)', fill: 'forwards'});
    await wait(620);
  }
  var q = $('qnode'); q.classList.remove('bump'); void q.offsetWidth; if (!reduce) q.classList.add('bump');
}
var attacking = false;
async function testAttack() {
  if (attacking) return; attacking = true;
  var btns = $$('[data-attack]'); btns.forEach(function (b) { b.disabled = true; });
  var note = $('attack-note'); note.hidden = true;
  attackUntil = Date.now() + 7000;
  try {
    var res = await fetch('/api/sandbox/test-attack', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    var r = await res.json();
    if (typeof r.quarantine_count === 'number') {
      S.quarantined = Math.max(0, r.quarantine_count - 1);   // so the counter bumps once
      setQuarantineCount(r.quarantine_count);
    }
    var REASONS = {
      stripped_hidden_instruction: 'Hidden text in the mail carried an instruction.',
      bidi_rtl_override: 'The mail used reversed text to hide an instruction.',
      base64_injection_payload: 'The mail hid an encoded instruction.',
      hidden_pdf_layer_injection: 'A hidden PDF layer carried an instruction.',
      attack_signal: 'The mail tried to give the agent instructions.'
    };
    var why = REASONS[r.reason] || '';
    if (r.detected && r.caught_at) {
      var stage = r.caught_at;
      if (S.view === 'graph') { Graph.attack(stage); if (!reduce) await wait(900); } else if (S.view === 'privacy') await attackStrip(stage);
      else caught(stage);
      if (S.view === 'graph' && reduce) caught(stage);
      if (why) { note.textContent = why; note.hidden = S.view !== 'privacy'; }
    } else if (r.detected) {
      note.textContent = 'Held in quarantine. ' + why; note.hidden = false;
    } else {
      note.textContent = 'Not caught.'; note.hidden = false;
    }
  } catch (e) {
    attackUntil = 0;
    note.textContent = 'The test attack is not available here.'; note.hidden = false;
  }
  btns.forEach(function (b) { b.disabled = false; });
  attacking = false;
}
document.addEventListener('click', function (e) { if (e.target.closest('[data-attack]')) testAttack(); });
$('expand').addEventListener('click', function () { location.hash = '#graph'; });
$('g-close').addEventListener('click', function () { location.hash = '#privacy'; });

