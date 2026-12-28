/* ---------------------------------------------------------------- talk to the AI: hold a key anywhere and speak
   The listening part (secretary/voice/) hands over the words; they go through ask() like typed ones, so cards and
   rules stay the same. What was heard goes through textContent only (in ask). */
var voiceNext = [], voiceBusy = false, voiceStopped = false, voiceSocket = null;
function voiceSay(outcome, reply, heard) {
  if (voiceSocket && voiceSocket.readyState === 1) voiceSocket.send(JSON.stringify({outcome: outcome, reply: String(reply || '').slice(0, 2000), heard: heard || ''}));
}
function voiceRun() {
  if (voiceBusy || !voiceNext.length) return;
  if (S.chatBusy) { setTimeout(voiceRun, 700); return; }  // something typed or approved is still running
  var text = voiceNext.shift(); voiceBusy = true; voiceStopped = false;
  Promise.resolve(ask(text)).then(function (r) {
    voiceBusy = false;
    if (r && !voiceStopped) voiceSay(r.outcome, r.reply, text);
    voiceRun();
  }, function () { voiceBusy = false; voiceSay('failed', '', text); voiceRun(); });
}
function voiceGot(d) {
  if (d.type === 'stop') {
    var running = activeRunId; voiceNext = [];
    if (running) stopActiveRun(running, 'Stopped.');
    voiceStopped = true;
    if (!running && S.chatBusy) voiceSay('failed', 'A step you approved is still finishing. It cannot be stopped from here.', d.text);
    else voiceSay('stopped', running ? '' : 'Nothing was running.', d.text);
  } else if (d.type === 'ask') {
    if (voiceBusy || S.chatBusy) voiceSay('queued', '', d.text);
    voiceNext.push(String(d.text || '')); voiceRun();
  }
}
function startVoiceLine() {
  var ws;
  try { ws = new WebSocket(wsUrl('/ws/voice')); } catch (e) { return; }
  var opened = false;
  ws.onopen = function () { opened = true; voiceSocket = ws; };
  ws.onmessage = function (m) { try { voiceGot(JSON.parse(m.data)); } catch (e) { /* skip */ } };
  ws.onclose = function (e) { if (voiceSocket === ws) voiceSocket = null; if (opened || e.code !== 1008) setTimeout(startVoiceLine, 3000); };
}

function loadVoice(host) {
  var s = sec(host, 'Talk to the AI'), body = el('div'); s.appendChild(body);
  getJSON('/api/voice').then(function (d) {
    if (!d.supported) { body.appendChild(el('div', 'muted small', 'Holding a key to talk works on Windows only for now.')); return; }
    draw(d);
  }).catch(function (e) { loadError(body, e); });
  function draw(d) {
    clear(body);
    var name = d.button_name || '';
    if (!d.installed) {
      aiSetupBox(body, {what: 'voice', label: 'Get the listening part', intro: 'Hold a key anywhere in Windows and tell the AI what to do, in Cantonese or English, while you go on with your own work.',
        doneText: '', onChange: function (x) { if (x.installed && !x.running) getJSON('/api/voice').then(draw); }});
      return;
    }
    var line = el('div', 'crow'), text = el('span'), seg = el('div', 'seg'), msg = el('div', 'pl-msg');
    seg.id = 'voice-seg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'Talk to the AI');
    seg.appendChild(el('span', 'lens')).setAttribute('aria-hidden', 'true');
    msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
    text.textContent = d.enabled ? 'On. Hold ' + name + ', speak, then let go.' + (d.tap ? ' Or press it once, speak, and press it again.' : '') : 'Off. The microphone is not used.';
    ['On', 'Off'].forEach(function (lab) {
      var b = el('button', null, lab); b.type = 'button'; b.setAttribute('aria-pressed', String((lab === 'On') === d.enabled));
      b.onclick = function () { save({enabled: lab === 'On'}); }; seg.appendChild(b);
    });
    line.appendChild(text); line.appendChild(seg); body.appendChild(line);
    body.appendChild(el('div', 'muted small', 'Works in any window. You see the words first; press ' + name + ' again to cancel. Say \u201cstop\u201d to stop a job. The microphone is on only while you hold the key, and your voice stays on this PC and is not saved. Anything that needs your yes still waits for a button in the app.'));
    if (d.enabled) {
      var row = el('div', 'crow'), pick = el('button', 'btn', 'Change'); pick.type = 'button'; pick.id = 'voice-key';
      row.appendChild(el('span', null, 'Key or button to hold: ' + name)); row.appendChild(pick); body.appendChild(row);
      if (d.caution) body.appendChild(el('div', 'muted small', d.caution));
      pick.onclick = function () { choose(pick); };
      var row2 = el('div', 'crow'), lab2 = el('label'), cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = d.replies;
      cb.onchange = function () { save({replies: cb.checked}); };
      lab2.appendChild(cb); lab2.appendChild(document.createTextNode(' Also say a short sentence out loud when a job is finished')); row2.appendChild(lab2); body.appendChild(row2);
    }
    body.appendChild(msg); placeLenses();
    function choose(b) {
      // Windows reads the key, so keys this page never sees work too; the page only keeps the key from doing its usual job here
      var hold = function (e) { e.preventDefault(); e.stopPropagation(); };
      var kinds = ['keydown', 'keyup', 'mousedown', 'mouseup', 'auxclick'];
      kinds.forEach(function (k) { window.addEventListener(k, hold, true); });
      b.disabled = true; b.textContent = 'Listening for your key...';
      msg.textContent = 'Now hold the key or button you want for a second, then let go. Up to three keys together also work. Esc cancels.';
      var done = function () {
        setTimeout(function () { kinds.forEach(function (k) { window.removeEventListener(k, hold, true); }); }, 200);
        b.disabled = false; b.textContent = 'Change';
      };
      sendJSON('POST', '/api/voice/key', {}).then(function (x) {
        done();
        if (x.httpOk) draw(x); else msg.textContent = x.message || x.detail || 'Not changed.';
      }).catch(function (e) { done(); msg.textContent = 'Not changed: ' + e.message; });
    }
    function save(change) {
      sendJSON('POST', '/api/voice', change).then(function (x) {
        if (x.httpOk) draw(x); else msg.textContent = x.message || x.detail || 'Not changed.';
      }).catch(function (e) { msg.textContent = 'Not changed: ' + e.message; });
    }
  }
}
