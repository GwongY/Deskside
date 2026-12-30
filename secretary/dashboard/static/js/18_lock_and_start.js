/* ---------------------------------------------------------------- vault PIN lock UI & boot */
var appBooted = false;
var lockScope = 'vault';
function updateLockBtn(st) {
  var b = $('lock-btn'); if (!b) return;
  b.hidden = !(st && st.passphrase_enabled && !st.locked);
}
function showLockScreen() {
  if (typeof clearCodesBanner === 'function') clearCodesBanner();
  var ov = $('lock-screen'), pass = $('lock-pass'), msg = $('lock-msg'), cancel = $('lock-cancel'), desc = $('lock-desc');
  if (!ov) return;
  ov.hidden = false; msg.textContent = ''; updateLockBtn({passphrase_enabled: true, locked: true});
  if (cancel) cancel.hidden = (lockScope === 'full');
  if (desc) desc.textContent = (lockScope === 'full')
    ? 'Your databases and saved secrets are encrypted on disk. Enter your PIN or passphrase to unlock.'
    : 'Enter your PIN to unlock Finance, Personal details, and saved secrets. Home and Chat stay open.';
  setTimeout(function () { if (pass) pass.focus(); }, 30);
}
function hideLockScreen() {
  var ov = $('lock-screen'), pass = $('lock-pass'), msg = $('lock-msg');
  if (ov) ov.hidden = true;
  if (pass) pass.value = '';
  if (msg) msg.textContent = '';
}
function bootUnlocked() {
  if (appBooted) { route(); return; }
  appBooted = true;
  getJSON('/api/first-start').then(function (d) { if (d.show) Guide.open(0); }).catch(function () {});
  loadUserKind();
  route(); placeLenses();
  layoutStrip();
  startTelemetry();
  startGraphFeed();
  startVoiceLine();
  startChatRecord();
  if (typeof startCodesPoll === 'function') startCodesPoll();
}
onVaultLocked = showLockScreen;
if ($('lock-cancel')) {
  $('lock-cancel').onclick = function () {
    hideLockScreen();
    if (location.hash === '#vault') location.hash = '#home';
  };
}
if ($('lock-btn')) {
  $('lock-btn').onclick = function () {
    sendJSON('POST', '/api/vault/lock', {}).then(function (r) {
      lockScope = r.scope || lockScope; updateLockBtn(r);
      if (r.locked && (lockScope === 'full' || location.hash === '#vault')) showLockScreen();
    });
  };
}
if ($('lock-form')) {
  $('lock-form').onsubmit = function (ev) {
    ev.preventDefault();
    var pass = $('lock-pass'), sub = $('lock-submit'), msg = $('lock-msg');
    if (!pass.value) { msg.textContent = 'Enter your PIN.'; return; }
    sub.disabled = true; msg.textContent = 'Unlocking...';
    sendJSON('POST', '/api/vault/unlock', {passphrase: pass.value}).then(function (r) {
      sub.disabled = false; pass.value = '';
      if (!r.httpOk) { msg.textContent = r.message || 'Incorrect PIN.'; pass.focus(); return; }
      lockScope = r.scope || lockScope; hideLockScreen(); updateLockBtn(r);
      if (!appBooted) bootUnlocked();
      else if (location.hash === '#vault') loadVault();
    }).catch(function () { sub.disabled = false; msg.textContent = 'Could not reach the local server.'; });
  };
}

$('home-setup').onclick = function () { Guide.open(0); };

/* ---------------------------------------------------------------- transports: WebSocket first, polling fallback */
function wsUrl(path) { return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + path; }
function startTelemetry() {
  var gotFrame = false, pollTimer = null;
  function poll() { getJSON('/api/telemetry').then(onTelemetry).catch(function () {}); pollTimer = setTimeout(poll, 2000); }
  try {
    var ws = new WebSocket(wsUrl('/ws/telemetry'));
    ws.onmessage = function (m) { gotFrame = true; try { onTelemetry(JSON.parse(m.data)); } catch (e) { /* skip */ } };
    ws.onclose = ws.onerror = function () { if (!pollTimer) poll(); };
    setTimeout(function () { if (!gotFrame && !pollTimer) { try { ws.close(); } catch (e) { /* closed */ } poll(); } }, 3000);
  } catch (e) { poll(); }
}
function startGraphFeed() {
  var seq = 0, chain = 0, pollTimer = null, gotHello = false, first = true;
  function poll() {
    getJSON('/api/graph/events?since_seq=' + seq + '&since_chain=' + chain).then(function (d) {
      seq = d.last_seq; chain = d.last_chain;
      var live = !first; first = false;
      d.events.forEach(function (e) { onGraphEvent(e, live); });
    }).catch(function () {});
    pollTimer = setTimeout(poll, 2000);
  }
  try {
    var ws = new WebSocket(wsUrl('/ws/graph'));
    ws.onmessage = function (m) {
      var d; try { d = JSON.parse(m.data); } catch (e) { return; }
      if (d.type === 'hello') { gotHello = true; (d.backlog || []).slice().reverse().forEach(function (e) { onGraphEvent(e, false); }); } else onGraphEvent(d, true);
    };
    ws.onclose = ws.onerror = function () { if (!pollTimer) poll(); };
    setTimeout(function () { if (!gotHello && !pollTimer) { try { ws.close(); } catch (e) { /* closed */ } poll(); } }, 3000);
  } catch (e) { poll(); }
}

/* ---------------------------------------------------------------- theme changes, start */
if (typeof initUiLang === 'function') initUiLang();
themeMQ.addEventListener('change', function () { if (look.theme === 'system') setLook(look); });
getJSON('/health').then(function (h) { setDataLabel(h.data_label); }).catch(function () {});
getJSON('/api/vault/lock').then(function (st) {
  lockScope = (st && st.scope) || 'vault';
  updateLockBtn(st);
  if (st && st.locked && lockScope === 'full') { showLockScreen(); return; }
  bootUnlocked();
}).catch(function () { bootUnlocked(); });
if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { placeLenses(); layoutStrip(); Water.redraw(); });
if (document.fonts && document.fonts.addEventListener) document.fonts.addEventListener('loadingdone', function () { placeLenses(); layoutStrip(); });
})();
