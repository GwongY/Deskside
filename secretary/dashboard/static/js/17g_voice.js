/* ---------------------------------------------------------------- talk to the AI: hold a key anywhere and speak
   A quiet mode of its own: what was heard runs with the same rules as the chat, but nothing is written into the chat and
   nothing pops up while it works. Only a question, a step that needs a yes, a failure or an answer the owner asked for goes
   back to the bubble on the screen (secretary/voice/). A yes counts only for the one step that was shown there. */
var voiceThread = 'voice_' + Math.random().toString(36).slice(2, 10), voiceHistory = [], voiceNext = [], voiceJob = null;
var voiceStep = null, voiceSocket = null;  // the step on the screen that waits for a yes
var VOICE_DID = ['done', 'snooze', 'set_effort', 'update_study_prefs', 'study_block', 'save_contact', 'correction'];
function voiceSay(d) {
  if (voiceSocket && voiceSocket.readyState === 1) voiceSocket.send(JSON.stringify(d));
}
function voiceRun() {
  if (voiceJob || !voiceNext.length) return;
  if (S.chatBusy) { setTimeout(voiceRun, 500); return; }
  var next = voiceNext.shift(), job = voiceJob = {id: 'run_' + Math.random().toString(36).slice(2, 10), stopped: false};
  Promise.resolve(next(job)).catch(function () { return {outcome: 'failed', reply: ''}; }).then(function (r) {
    voiceJob = null;
    if (r && !job.stopped) voiceSay(r);
    voiceRun();
  });
}
function voiceAsk(text) {
  return function (job) {
    var out = {outcome: 'finished', reply: '', heard: text, did: false, private: false}, cards = {}, inApp = [];
    voiceHistory.push({id: 'u_' + job.id, role: 'user', content: text.slice(0, 500)});
    voiceHistory = voiceHistory.slice(-6);
    return streamChat(voiceThread, job.id, voiceHistory, function (ev) {
      if (ev.type === 'TEXT_MESSAGE_START') out.reply = '';
      else if (ev.type === 'TEXT_MESSAGE_CONTENT') out.reply += ev.delta;
      else if (ev.type === 'RUN_ERROR') out.outcome = 'failed';
      else if (ev.type === 'TOOL_CALL_START') cards[ev.toolCallId] = {name: ev.toolCallName, args: ''};
      else if (ev.type === 'TOOL_CALL_ARGS' && cards[ev.toolCallId]) cards[ev.toolCallId].args += ev.delta;
      else if (ev.type === 'TOOL_CALL_END' && cards[ev.toolCallId]) {
        var c = cards[ev.toolCallId], d = {};
        try { d = JSON.parse(c.args || '{}'); } catch (e) { return; }
        voiceCard(c.name, d, out, inApp);
      }
    }).catch(function () { out.outcome = 'failed'; out.reply = ''; }).then(function () {
      loadUserKind();
      if (out.reply) { voiceHistory.push({id: 'a_' + job.id, role: 'assistant', content: out.reply.slice(0, 500)}); voiceHistory = voiceHistory.slice(-6); }
      if (job.stopped) return null;
      // a long answer, a list or a card stands in the app as well, with the question above it
      if (out.outcome !== 'approval' && (inApp.length || (out.reply.length > 600 && !out.did))) {
        add(el('div', 'msg-user seq', text));
        if (out.reply) rich(add(el('div', 'msg-bot seq', '')), out.reply);
        inApp.forEach(function (n) { add(n); }); updateWarm();
      }
      return out;
    });
  };
}
function voiceCard(name, d, out, inApp) {
  if (d.token_id && d.signature) { voiceShow(d, out, inApp); return; }
  if (name === 'render_finance_card' || d.action === 'health' || d.private) out.private = true;
  if (name === 'render_status_pill' || name === 'render_preferences_diff') {  // the words are in the reply; a plain change needs none
    if (d.action === 'question') out.outcome = 'question';
    out.did = name === 'render_preferences_diff' || VOICE_DID.indexOf(d.action) >= 0;
    return;
  }
  if (name === 'render_done_card') {
    out.did = true; if (d.ok === false) out.outcome = 'failed';
    var kept = RENDER.render_done_card(d); if (kept) inApp.push(kept);
    return;
  }
  if (name === 'render_plan_progress') {
    var st = String(d.status || '');
    out.did = (d.steps || []).some(function (s) { 
      return s.status === 'ok' && ((s.tier && s.tier !== 'T0') || (s.args && s.args.target === 'desktop' && s.tool !== 'look' && s.tool !== 'scroll'));
    });
    if (st === 'waiting_user' || st === 'paused_user_input') out.outcome = 'question';
    else if (st === 'blocked') out.outcome = 'yours';
    else if (st.indexOf('stopped_') === 0) out.outcome = 'failed';
    if (st === 'not_checked') out.did = false;  // it may not have worked: say so
    return;
  }
  var node = (RENDER[name] || function (x) { return genericCard(name, x); })(d);
  if (name === 'render_t3_blocked_card' || name === 'render_signin_card') { out.outcome = 'yours'; if (!out.reply) out.reply = String(d.message || ''); }
  if (name === 'render_help_card' && !d.suggestions) return;
  if (node) inApp.push(node);
}
/* One press in an app, said shortly: the button, the app, and the whole text that goes out with it (gate._app_card writes the long form). */
function voiceStepInApp(summary) {
  var m = /^(?:Click|Press) '([^'\n]{1,60})' in ([^.\n]{1,60})\.(?: Chosen before: ([\s\S]*?)\.(?: Text typed there \(\d+ characters\): ([\s\S]+))?)?$/.exec(summary);
  if (!m) return '';
  return m[1] + ' in ' + m[2] + '?' + (m[3] && m[3] !== 'nothing' ? '\nPressed before: ' + m[3] : '') + (m[4] ? '\n\n' + m[4] : '');
}
/* Everything one step covers, for the bubble; '' when it cannot be shown whole there. */
function voiceText(d) {
  var text = '', pv = d.preview && typeof d.preview === 'object' ? d.preview : {}, m = d.email && typeof d.email === 'object' ? d.email : null;
  function list(v) { return Array.isArray(v) ? v.join(', ') : String(v || ''); }
  if (m) {
    text = 'To: ' + list(m.to) + (list(m.cc) ? '\nCc: ' + list(m.cc) : '') + '\nFrom: ' + list(m.from) + '\nSubject: ' + (m.subject || '') + '\n\n' + (m.body || '');
    text = (d.arguments && d.arguments.mode === 'send' ? 'Send this email?\n' : 'Save this email as a draft?\n') + text;
  } else text = String(d.diff_summary || d.title || '');
  var app = voiceStepInApp(text), room = 0;
  (d.warnings || []).concat(pv.warnings || []).forEach(function (w) { text += '\n\u26a0 ' + w; });
  if (pv.leaves_device && pv.destination && !app) text += '\nGoes to: ' + pv.destination;
  if (d.arguments && d.arguments.bound_url) text += '\nLink: ' + d.arguments.bound_url;
  for (var i = 0; i < text.length; i++) room += text.charCodeAt(i) > 0x2e7f ? 2 : text[i] === '\n' ? 40 : 1;
  if (!text || room > 1300 || /\.\.\.$/.test(text) || d.action_type === 'fill_form' || d.action_type === 'save_skill') return '';
  return app ? text.replace(d.diff_summary, function () { return app; }) : text;
}
/* A step that needs a yes: everything it covers is written in the bubble. What cannot be shown whole there gets its card in the app. */
function voiceShow(d, out, inApp) {
  var text = voiceText(d);
  if (!text) { out.outcome = 'look'; out.reply = ''; inApp.push(approvalCard(d)); return; }
  d.heard = out.heard;
  voiceStep = d; out.outcome = 'approval'; out.reply = text; out.step = String(d.token_id);
}
/* The owner said or typed yes to the step on the screen. The server checks the signature of that exact step once more. */
function voiceYes(d) {
  function send(again) {
    return fetch('/api/approvals/confirm', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({token_id: d.token_id, signature: d.signature, action_type: d.action_type, target: d.target,
                            arguments: d.arguments, diff_acknowledged: again})
    }).then(function (r) { return r.json().catch(function () { return {}; }).then(function (b) { return {status: r.status, body: b}; }); });
  }
  return function (job) {
    return send(!!d.shown_again).then(function (r) {
      var out = {outcome: 'finished', reply: '', heard: d.heard, did: true, private: false}, inApp = [], res = r.body.result || {};
      if (r.status === 428 && !d.shown_again) {  // approved too soon after another one: the same step is asked once more
        d.shown_again = true; voiceShow(d, out, inApp); return out;
      }
      refreshHomeSoon();
      if (r.status !== 200 || res.ok === false) return {outcome: 'failed', reply: String(res.message || r.body.detail || '')};
      if (job.stopped) return null;
      if (res.next_card) voiceShow(res.next_card, out, inApp);
      else if (res.ics_base64 || res.pdf_base64 || res.draft) { var w = el('div', 'resolved seq'); showResult(w, res, false); inApp.push(w); }
      if (res.status === 'waiting_user' || res.status === 'paused_user_input') out.outcome = 'question';
      out.reply = out.reply || String(res.message || '');  // shown only when the owner had asked to be told something
      inApp.forEach(function (n) { add(n); });
      return out;
    });
  };
}
function voiceGot(d) {
  if (String(d.type).indexOf('talk_') === 0) { talkGot(d); return; }
  var step = voiceStep;
  if (d.type === 'yes' || d.type === 'no') {
    if (!step || String(step.token_id) !== d.text) return;  // not the step that was on the screen
    voiceStep = null;
    if (d.type === 'yes') { voiceNext.unshift(voiceYes(step)); voiceRun(); } else sayNo(step);
  } else if (d.type === 'stop') {
    var typed = activeRunId, job = voiceJob; voiceNext = []; voiceStep = null;
    if (typed) stopActiveRun(typed, 'Stopped.');
    if (job) { job.stopped = true; stopActiveRun(job.id, ''); }
    voiceSay({outcome: 'stopped', reply: typed || job || step ? '' : 'Nothing was running.', heard: d.text});
  } else if (d.type === 'ask') {
    voiceStep = null;
    if (voiceJob || S.chatBusy) voiceSay({outcome: 'queued', reply: '', heard: d.text});
    voiceNext.push(voiceAsk(String(d.text || ''))); voiceRun();
  }
}
function startVoiceLine() {
  var ws; loadTalkButtons();
  try { ws = new WebSocket(wsUrl('/ws/voice')); } catch (e) { return; }
  var opened = false;
  ws.onopen = function () { opened = true; voiceSocket = ws; };
  ws.onmessage = function (m) { try { voiceGot(JSON.parse(m.data)); } catch (e) { /* skip */ } };
  ws.onclose = function (e) { if (voiceSocket === ws) { voiceSocket = null; talkGone(); } if (opened || e.code !== 1008) setTimeout(startVoiceLine, 3000); };
}

/* Settings, "AI": one switch for the AI and everything that uses it. Talking to it and letting it use apps is one button the
   first time; after that it goes off and on with the same switch. */
var talkFoldOpen = false;
function loadTalk(host) {
  var s = sec(host, 'AI'), body = el('div'); s.appendChild(body);
  var note = el('div', 'pl-msg'), extra = el('div'), speed = el('div'), ears = el('div'), timer = null, setupShown = false, earsShown = false;
  note.setAttribute('role', 'status'); note.setAttribute('aria-live', 'polite');
  s.appendChild(extra); speed.hidden = true; s.appendChild(speed); s.appendChild(note);
  aiSetupBox(speed, {what: 'speed', label: 'Make the AI faster', intro: 'Optional. A small extra file that lets the AI write faster. The answers stay the same.',
    doneText: 'The speed-up file is on this PC. It is used the next time the AI starts.',
    onChange: function (x) { if (!x.installed) getJSON('/api/ai-setup').then(function (m) { speed.hidden = !m.installed || !x.supported; }).catch(function () {}); }});
  function render() {  // nothing is drawn before both answers are here, so it never shows "off" for a moment
    Promise.all([getJSON('/api/voice'), getJSON('/api/model-server')]).then(function (r) { draw(r[0], r[1]); }).catch(function (e) { loadError(body, e); });
  }
  function tick(text, id, on, send) {
    var row = el('div', 'crow'), lab = el('label'), cb = document.createElement('input'); cb.type = 'checkbox'; cb.id = id; cb.checked = on;
    cb.onchange = function () { send(cb.checked); }; lab.appendChild(cb); lab.appendChild(document.createTextNode(' ' + (typeof tr === 'function' ? tr(text) : text))); row.appendChild(lab); return row;
  }
  function draw(v, m) {
    clearTimeout(timer); clear(body);
    var aiSet = m.up || m.loading || m.can_start_base || m.crashed || m.on_demand, on = aiSet && !m.turned_off, name = v.button_name || '';
    var line = el('div', 'crow'), text = el('span'), seg = el('div', 'seg');
    text.textContent = !aiSet ? 'The AI is not on this PC yet. The app works without it, but answers are simpler.'
      : !on ? 'Off. The app still works, but answers are simpler and new mail waits to be read.'
      : m.crashed ? 'The AI stopped unexpectedly.' + (m.crash_reason ? ' (' + m.crash_reason + ')' : '')
      : m.loading ? 'On. The AI is starting, this can take a minute.' : 'On.';
    if (typeof tr === 'function') text.textContent = tr(text.textContent);
    line.appendChild(text); body.appendChild(line);
    if (aiSet) {
      seg.id = 'voice-seg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'AI');
      seg.appendChild(el('span', 'lens')).setAttribute('aria-hidden', 'true');
      ['On', 'Off'].forEach(function (lab) {
        var b = el('button', null, lab); b.type = 'button'; b.setAttribute('aria-pressed', String((lab === 'On') === on));
        b.onclick = function () { save({ai: lab === 'On'}); }; seg.appendChild(b);
      });
      line.appendChild(seg);
    }
    if (on && m.crashed && m.can_restart) {
      var again = btn('Restart the AI', 'primary');
      again.onclick = function () { again.disabled = true; sendJSON('POST', '/api/model-server/restart', {}).then(function (x) { note.textContent = x.message || x.detail || ''; render(); }); };
      body.appendChild(again);
    }
    if (on && v.supported) body.appendChild(talking(v, name));
    if (!setupShown && !aiSet) {
      setupShown = true; aiSetupBox(extra, {onChange: function (x) { if (x.installed && !x.running) { clear(extra); render(); } }});
    }
    placeLenses();
    if (m.loading || (m.started_here && !m.up && !m.crashed)) timer = setTimeout(render, 3000);
  }
  function talking(v, name) {
    var box = el('div');
    var rules = 'The AI works on this PC, in the background, also in your apps when you name them. Small steps just happen. '
      + 'It asks you first before it sends something to people, deletes, shares or uploads files, books or signs up. Paying and signing in stay with you.';
    if (!v.enabled) {
      var turn = btn('Turn on talking'); turn.id = 'talk-on'; turn.onclick = function () { talkFoldOpen = true; save({enabled: true}); };
      box.appendChild(el('div', 'muted small', 'You can also hold a key anywhere in Windows and tell the AI what to do. ' + rules)); box.appendChild(turn);
      return box;
    }
    if (v.installed) box.appendChild(el('div', 'muted small', 'Hold ' + name + ' anywhere, speak, then let go.' + (v.tap ? ' Or press it once, speak, and press it again.' : '')));
    var d = document.createElement('details'), more = el('div', 'fold-body'); d.className = 'fold'; d.id = 'talk-fold'; d.open = talkFoldOpen;
    d.appendChild(el('summary', null, 'Talking and using apps')); d.appendChild(more); box.appendChild(d);
    d.addEventListener('toggle', function () { talkFoldOpen = d.open; Water.redraw(); });
    more.appendChild(el('div', 'muted small', rules));
    if (v.installed) {
      more.appendChild(el('div', 'muted small', 'When it asks, say yes or no, or type it in the bubble. Say \u201cstop\u201d to stop a job. The microphone is on only while you hold the key or use the microphone or call button in Ask, and your voice is not saved.'));
      var row = el('div', 'crow'), pick = btn('Change'); pick.id = 'voice-key';
      row.appendChild(el('span', null, 'Key or button to hold: ' + name)); row.appendChild(pick); more.appendChild(row);
      if (v.caution) more.appendChild(el('div', 'muted small', v.caution));
      pick.onclick = function () { choose(pick); };
      more.appendChild(tick('Speak out loud when it asks something, answers me or something went wrong', 'voice-replies', v.replies, function (x) { save({replies: x}); }));
    } else {
      more.appendChild(ears); d.open = true;
      if (!earsShown) {
        earsShown = true;
        aiSetupBox(ears, {what: 'voice', label: 'Get the listening part', intro: 'Hold a key anywhere in Windows and tell the AI what to do, in Cantonese or English, while you go on with your own work.',
          doneText: '', onChange: function (x) { if (x.installed && !x.running) { clear(ears); render(); } }});
      }
    }
    more.appendChild(tick('Use my cursor without asking when an app ignores its own clicks (touch the mouse to stop it)', 'voice-cursor', v.cursor, function (x) { save({cursor: x}); }));
    return box;
  }
  function choose(b) {
    // Windows reads the key, so keys this page never sees work too; the page only keeps the key from doing its usual job here
    var hold = function (e) { e.preventDefault(); e.stopPropagation(); };
    var kinds = ['keydown', 'keyup', 'mousedown', 'mouseup', 'auxclick'];
    kinds.forEach(function (k) { window.addEventListener(k, hold, true); });
    b.disabled = true; b.textContent = 'Listening for your key...';
    note.textContent = 'Now hold the key or button you want for a second, then let go. Up to three keys together also work. Esc cancels.';
    var done = function () {
      setTimeout(function () { kinds.forEach(function (k) { window.removeEventListener(k, hold, true); }); }, 200);
      b.disabled = false; b.textContent = 'Change';
    };
    sendJSON('POST', '/api/voice/key', {}).then(function (x) {
      done();
      if (x.httpOk) render(); else note.textContent = x.message || x.detail || 'Not changed.';
    }).catch(function (e) { done(); note.textContent = 'Not changed: ' + e.message; });
  }
  function save(change) {
    note.textContent = '';
    sendJSON('POST', '/api/voice', change).then(function (x) {
      note.textContent = x.httpOk ? (change.ai == null ? '' : x.message || '') : x.message || x.detail || 'Not changed.'; render();
    }).catch(function (e) { note.textContent = 'Not changed: ' + e.message; });
  }
  render();
}
