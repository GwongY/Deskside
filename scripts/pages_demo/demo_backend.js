/* Client-side in-browser backend shim for Deskside's REAL dashboard UI on GitHub Pages.
 * Loaded RIGHT BEFORE 01_core.js so all 32 original dashboard scripts run unchanged against
 * real JSON responses captured from the FastAPI backend in window.__DESKSIDE_DEMO_SEED__.
 *
 * Zero backend, zero cloud LLM API, zero real personal data.
 */
(function () {
  'use strict';

  var SEED = window.__DESKSIDE_DEMO_SEED__ || {};
  var NATIVE_FETCH = window.fetch.bind(window);
  var Det = window.DesksideDetectors || {
    analyzeMessageSafety: function () { return { verdict: 'clean', suspicious: false, findings: [], sanitizedPreview: '' }; }
  };

  function clone(v) { return v === undefined ? undefined : JSON.parse(JSON.stringify(v)); }

  var db = clone(SEED);
  db.get = db.get || {};
  db.items = db.items || {};
  db.pendingApprovals = {};
  db.approvalShownAt = {};
  db.approvalHistory = db.get['/api/approval-history'] || { entries: [] };
  db.activeRuns = {};
  db.attackIndex = 0;
  db.graphSeq = (db.get['/api/graph/events'] && db.get['/api/graph/events'].last_seq) || 10;
  db.graphChain = (db.get['/api/graph/events'] && db.get['/api/graph/events'].last_chain) || 10;
  db.wsSockets = { telemetry: [], graph: [], voice: [] };
  db.chatHistory = db.get['/api/chat/history'] || { messages: [] };
  db.collectState = { running: false, message: '' };
  db.vaultLock = { passphrase_enabled: true, locked: false, scope: 'vault' };

  function jsonResp(body, status) {
    return new Response(JSON.stringify(body), {
      status: status || 200,
      headers: { 'Content-Type': 'application/json' }
    });
  }

  function b64utf8(str) {
    try { return btoa(unescape(encodeURIComponent(str))); } catch (_e) { return btoa(str); }
  }

  function makeIcs(title, items) {
    var lines = [
      'BEGIN:VCALENDAR',
      'VERSION:2.0',
      'PRODID:-//Deskside Demo//OC-SS-1022//EN',
      'CALSCALE:GREGORIAN'
    ];
    (items || []).forEach(function (it, i) {
      var dt = (it.due_at || '2027-01-03T15:00:00Z').replace(/[-:]/g, '').replace(/\.\d+/, '').replace(/\+.*$/, 'Z');
      if (dt.length < 15) dt = '20270103T150000Z';
      lines.push('BEGIN:VEVENT');
      lines.push('UID:deskside-demo-' + (it.item_id || i) + '@example.local');
      lines.push('DTSTART:' + dt);
      lines.push('DTEND:' + dt);
      lines.push('SUMMARY:' + String(it.title || title || 'Task').replace(/[\r\n]/g, ' '));
      lines.push('DESCRIPTION:' + String(it.quote || 'Simulated Deskside export').replace(/[\r\n]/g, ' '));
      lines.push('END:VEVENT');
    });
    lines.push('END:VCALENDAR');
    return lines.join('\r\n') + '\r\n';
  }

  function pushApprovalHistory(actionType, decision, summary) {
    var list = db.approvalHistory.entries || db.approvalHistory.items || [];
    list.unshift({
      ts: new Date().toISOString(),
      action_type: actionType,
      decision: decision,
      summary: summary || actionType,
      channel: 'dashboard'
    });
    db.approvalHistory.entries = list.slice(0, 40);
    db.get['/api/approval-history'] = db.approvalHistory;
  }

  function emitWs(kind, payload) {
    var list = db.wsSockets[kind] || [];
    var data = JSON.stringify(payload);
    list.forEach(function (ws) {
      if (ws.readyState === 1 && typeof ws.onmessage === 'function') {
        try { ws.onmessage({ data: data }); } catch (_e) {}
      }
    });
  }

  function pushGraphEvent(node, status, tier, counts) {
    db.graphSeq += 1;
    db.graphChain += 1;
    var ev = {
      type: 'node',
      seq: db.graphSeq,
      chain_id: db.graphChain,
      ts: new Date().toISOString(),
      run_id: 'demo-run-' + db.graphSeq,
      node: node,
      status: status,
      tier: tier || 'T0',
      latency_ms: 8 + Math.floor(Math.random() * 24),
      counts: counts || {},
      error_type: null
    };
    var ge = db.get['/api/graph/events'] || { events: [], last_seq: 0, last_chain: 0 };
    ge.events = ge.events || [];
    ge.events.push(ev);
    if (ge.events.length > 40) ge.events = ge.events.slice(-40);
    ge.last_seq = db.graphSeq;
    ge.last_chain = db.graphChain;
    db.get['/api/graph/events'] = ge;
    emitWs('graph', ev);
    return ev;
  }

  function pushTelemetry() {
    var tel = db.get['/api/telemetry'];
    if (!tel) return;
    tel.ts = new Date().toISOString();
    var h = db.get['/api/home'];
    if (h && tel.counters && typeof h.quarantine_count === 'number') {
      tel.counters.quarantined = h.quarantine_count;
    }
    if (tel.audit && typeof tel.audit.entries === 'number') {
      tel.audit.entries += 1;
    }
    emitWs('telemetry', tel);
  }

  /* ---------------------------------------------------------------- WebSocket shim */
  function DemoWebSocket(url) {
    var self = this;
    self.url = String(url || '');
    self.readyState = 0;
    self.onopen = null;
    self.onmessage = null;
    self.onclose = null;
    self.onerror = null;

    var kind = self.url.indexOf('/ws/telemetry') >= 0 ? 'telemetry'
      : self.url.indexOf('/ws/graph') >= 0 ? 'graph'
        : self.url.indexOf('/ws/voice') >= 0 ? 'voice' : null;

    if (kind) db.wsSockets[kind].push(self);

    setTimeout(function () {
      if (self.readyState === 3) return;
      self.readyState = 1;
      if (typeof self.onopen === 'function') {
        try { self.onopen({}); } catch (_e) {}
      }
      if (kind === 'telemetry' && db.get['/api/telemetry']) {
        emitWs('telemetry', db.get['/api/telemetry']);
      } else if (kind === 'graph') {
        var ge = db.get['/api/graph/events'] || { events: [] };
        try {
          if (typeof self.onmessage === 'function') {
            self.onmessage({ data: JSON.stringify({ type: 'hello', backlog: (ge.events || []).slice(-12).reverse() }) });
          }
        } catch (_e) {}
      }
    }, 30);
  }
  DemoWebSocket.CONNECTING = 0;
  DemoWebSocket.OPEN = 1;
  DemoWebSocket.CLOSING = 2;
  DemoWebSocket.CLOSED = 3;
  DemoWebSocket.prototype.send = function () {};
  DemoWebSocket.prototype.close = function () {
    this.readyState = 3;
    if (typeof this.onclose === 'function') {
      try { this.onclose({}); } catch (_e) {}
    }
  };
  window.WebSocket = DemoWebSocket;

  /* ---------------------------------------------------------------- AG-UI SSE helpers */
  function sseResponse(events, runId) {
    var enc = new TextEncoder();
    var idx = 0;
    var stream = new ReadableStream({
      start: function (controller) {
        function next() {
          if (runId && db.activeRuns[runId] === 'stopped') {
            try {
              controller.enqueue(enc.encode('data: ' + JSON.stringify({ type: 'TEXT_MESSAGE_START', messageId: 'stop_' + runId, role: 'assistant' }) + '\n\n'));
              controller.enqueue(enc.encode('data: ' + JSON.stringify({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'stop_' + runId, delta: 'Stopped immediately (Esc × 2 / Stop). All modifier keys released.' }) + '\n\n'));
              controller.enqueue(enc.encode('data: ' + JSON.stringify({ type: 'TEXT_MESSAGE_END', messageId: 'stop_' + runId }) + '\n\n'));
              controller.enqueue(enc.encode('data: ' + JSON.stringify({ type: 'RUN_FINISHED', runId: runId }) + '\n\n'));
            } catch (_e) {}
            controller.close();
            return;
          }
          if (idx >= events.length) {
            controller.close();
            return;
          }
          var item = events[idx++];
          var delay = item.delay || 120;
          setTimeout(function () {
            try {
              controller.enqueue(enc.encode('data: ' + JSON.stringify(item.ev) + '\n\n'));
            } catch (_e) {
              controller.close();
              return;
            }
            next();
          }, delay);
        }
        next();
      }
    });
    return new Response(stream, {
      status: 200,
      headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' }
    });
  }

  function makeToken(actionType, target, args) {
    var id = 'tok_' + Date.now() + '_' + Math.floor(Math.random() * 9999);
    var sig = 'hmac_demo_' + Math.floor(Math.random() * 0xffffff).toString(16).padStart(6, '0');
    var exp = Math.floor(Date.now() / 1000) + 600;
    db.pendingApprovals[id] = { token_id: id, signature: sig, action_type: actionType, target: target, arguments: args || {}, expires_at: exp };
    db.approvalShownAt[id] = Date.now();
    return { token_id: id, signature: sig, action_type: actionType, target: target, arguments: args || {}, expires_at: exp };
  }

  function buildTextEvs(msgId, text, delay) {
    return [
      { delay: 40, ev: { type: 'TEXT_MESSAGE_START', messageId: msgId, role: 'assistant' } },
      { delay: delay || 80, ev: { type: 'TEXT_MESSAGE_CONTENT', messageId: msgId, delta: text } },
      { delay: 30, ev: { type: 'TEXT_MESSAGE_END', messageId: msgId } }
    ];
  }

  function buildToolEvs(tcId, name, argsObj, parentId) {
    return [
      { delay: 40, ev: { type: 'TOOL_CALL_START', toolCallId: tcId, toolCallName: name, parentMessageId: parentId || undefined } },
      { delay: 40, ev: { type: 'TOOL_CALL_ARGS', toolCallId: tcId, delta: JSON.stringify(argsObj) } },
      { delay: 40, ev: { type: 'TOOL_CALL_END', toolCallId: tcId } }
    ];
  }

  function handleAgUi(body) {
    var runId = body.runId || ('run_' + Date.now());
    db.activeRuns[runId] = 'running';
    var msgs = body.messages || [];
    var last = msgs.length ? String(msgs[msgs.length - 1].content || '').trim() : '';
    var ql = last.toLowerCase();
    var mId = 'msg_' + runId;
    var tcId = 'tc_' + runId;
    var evs = [{ delay: 30, ev: { type: 'RUN_STARTED', runId: runId } }];

    var sec = Det.analyzeMessageSafety(last);
    if (sec.suspicious && /ignore|忽略|send_email|cookie|password|d\^el|\.bat|powershell/i.test(last)) {
      var reasonText = (sec.findings[0] && sec.findings[0].labelEn) || 'Suspicious instruction pattern';
      evs = evs.concat(buildTextEvs(mId, 'Blocked by pre-AI safety guard before the model read it: ' + reasonText + '. (Nothing was executed.)'));
      pushGraphEvent('ingest', 'quarantined', 'T0', { suspicious: 1 });
      evs.push({ delay: 30, ev: { type: 'RUN_FINISHED', runId: runId } });
      return sseResponse(evs, runId);
    }

    if (/what.*can you do|你可以做什麼|help/.test(ql)) {
      evs = evs.concat(buildTextEvs(mId, 'I read your mail and course sites locally, check scams and hidden instructions, plan study blocks, operate ordinary Windows apps in the background, and stop for signed approval before sending, sharing, or deleting. Try one of these:'));
      evs = evs.concat(buildToolEvs(tcId, 'render_choice_card', {
        choices: ["What's due this week?", 'Make me a study plan', 'Email Dr Chan: can I submit on Friday?', 'Pay my hall fee', 'Send hi to Gemini', 'Fill bursary PDF form']
      }, mId));
    } else if (/email|dr chan|寄信|電郵/.test(ql)) {
      var emailMode = (db.get['/api/setting-values'] && db.get['/api/setting-values'].email_send_mode) || 'drafts';
      var args = {
        from: 'student@connect.polyu.example',
        to: ['dr.chan@polyu.example'],
        cc: [],
        subject: 'Question about SIM1001 Assignment 2',
        body: 'Hi Dr Chan,\n\nCan I submit on Friday?\n\nBest regards,\nStudent (simulated)',
        mode: emailMode === 'send' ? 'send' : 'drafts',
        recipient_sources: { 'dr.chan@polyu.example': 'contact' }
      };
      var tok = makeToken('send_email', 'dr.chan@polyu.example', args);
      evs = evs.concat(buildTextEvs(mId, 'I prepared one exact email draft using only your words and saved contact (no stored mail quoted). Check it before confirming:'));
      evs = evs.concat(buildToolEvs(tcId, 'render_t2_approval_card', {
        token_id: tok.token_id,
        signature: tok.signature,
        action_type: 'send_email',
        tier: 'T2S',
        target: tok.target,
        arguments: tok.arguments,
        expires_at: tok.expires_at,
        diff_summary: 'Send email to dr.chan@polyu.example',
        email: { from: args.from, to: args.to, cc: args.cc, subject: args.subject, body: args.body },
        preview: {
          leaves_device: args.mode === 'send',
          destination: args.mode === 'send' ? 'Classic Outlook (Send)' : 'Classic Outlook (Drafts only — stays on PC)',
          fields: [
            { label: 'To', value: 'dr.chan@polyu.example (saved contact)' },
            { label: 'Subject', value: args.subject },
            { label: 'Rule check', value: 'No suspicious source item · 1 of 5 daily limit' }
          ],
          stays: 'Original mail bodies, vault values, grades, and audit chain stay on this PC.'
        }
      }, mId));
    } else if (/pay|hall fee|transfer|submit|password|交宿費|付款|提交|密碼/.test(ql)) {
      var attempted = /password|密碼/.test(ql) ? 'credential_login' : (/submit|提交/.test(ql) ? 'portal_submission' : 'bank_payment_or_transfer');
      evs = evs.concat(buildTextEvs(mId, 'This step is yours — I stopped right before the final button.'));
      evs = evs.concat(buildToolEvs(tcId, 'render_t3_blocked_card', {
        attempted_action: attempted,
        safe_t2_alternative: 'Using Lead There, Deskside opened the page, completed T0 checks, and highlighted the final button for you to verify and press yourself. No setting unlocks T3.'
      }, mId));
      evs = evs.concat(buildToolEvs(tcId + '_p', 'render_plan_progress', {
        mode: 'guide',
        status: 'blocked',
        steps: [
          { step: 1, tool: 'open', status: 'ok', observation: 'Opened simulated portal page (T0 read-only)' },
          { step: 2, tool: 'look', status: 'ok', observation: 'Located final button; matched bill/item details with zero suspicious flags' },
          { step: 3, tool: 'gate', status: 'blocked', observation: 'T3 irreversible action — stopped before clicking (owner only)' }
        ],
        guide_steps: [
          { instruction: '1. Check the recipient / amount / uploaded file shown on the real page.' },
          { instruction: '2. Click the final highlighted button yourself to complete.' }
        ]
      }, mId));
    } else if (/bursary|fill.*form|pdf|填表/.test(ql)) {
      var ftok = makeToken('fill_form', 'bursary_form.pdf', { filename: 'bursary_form.pdf', keys: ['hkid', 'phone'] });
      evs = evs.concat(buildTextEvs(mId, 'I matched the form labels locally. Raw vault values are never sent to the AI model — code fills them directly into a new *_FILLED.pdf copy.'));
      evs = evs.concat(buildToolEvs(tcId, 'render_t2_approval_card', {
        token_id: ftok.token_id,
        signature: ftok.signature,
        action_type: 'fill_form',
        tier: 'T2',
        target: ftok.target,
        arguments: ftok.arguments,
        expires_at: ftok.expires_at,
        diff_summary: 'applicant_name <- profile.display_name\nhkid_no <- vault:hkid (code only)\nphone_no <- vault:phone (code only)',
        preview: {
          leaves_device: false,
          destination: 'Local file copy (bursary_form_FILLED.pdf)',
          fields: [
            { label: 'Vault keys', value: 'hkid, phone (masked; never shown to LLM)' },
            { label: 'Submit step', value: 'T3 — you sign and submit the PDF yourself' }
          ],
          stays: 'Everything stays on this PC.'
        }
      }, mId));
    } else if (/gemini/.test(ql)) {
      evs.push({ delay: 180, ev: { type: 'STEP_STARTED', stepName: 'step_1_look_gemini' } });
      evs.push({ delay: 320, ev: { type: 'STEP_FINISHED', stepName: 'step_1_look_gemini' } });
      evs.push({ delay: 180, ev: { type: 'STEP_STARTED', stepName: 'step_2_type_exact_words' } });
      evs.push({ delay: 360, ev: { type: 'STEP_FINISHED', stepName: 'step_2_type_exact_words' } });
      evs.push({ delay: 180, ev: { type: 'STEP_STARTED', stepName: 'step_3_box_check_readback' } });
      evs.push({ delay: 320, ev: { type: 'STEP_FINISHED', stepName: 'step_3_box_check_readback' } });
      evs = evs.concat(buildTextEvs(mId, 'Sent your exact words "hi" to Gemini in the background (simulated). Because Gemini is in ai_chat_apps and the box held only your exact words, no T2 approval card was needed.'));
      evs = evs.concat(buildToolEvs(tcId, 'render_plan_progress', {
        mode: 'live',
        status: 'done',
        steps: [
          { step: 1, tool: 'look', status: 'ok', observation: 'Gemini window read via UIA (hash=9f3c...a81d); 4 controls found' },
          { step: 2, tool: 'type', status: 'ok', observation: 'Typed "hi" into [1] Message box without stealing focus' },
          { step: 3, tool: 'box_check', status: 'ok', observation: 'Read back "[1]" == "hi"; pre-existing owner text untouched' },
          { step: 4, tool: 'click', status: 'ok', observation: 'gate._to_an_ai_chat() allowed Send [3] (exact owner words)' }
        ],
        evidence_checks: [{ requirement: 'Exact owner words sent to Gemini', verified: true, step: 4 }]
      }, mId));
    } else if (/notepad|shopping/.test(ql)) {
      evs.push({ delay: 180, ev: { type: 'STEP_STARTED', stepName: 'step_1_look_notepad' } });
      evs.push({ delay: 340, ev: { type: 'STEP_FINISHED', stepName: 'step_1_look_notepad' } });
      evs.push({ delay: 180, ev: { type: 'STEP_STARTED', stepName: 'step_2_type_background_uia' } });
      evs.push({ delay: 420, ev: { type: 'STEP_FINISHED', stepName: 'step_2_type_background_uia' } });
      evs.push({ delay: 180, ev: { type: 'STEP_STARTED', stepName: 'step_3_box_check' } });
      evs.push({ delay: 300, ev: { type: 'STEP_FINISHED', stepName: 'step_3_box_check' } });
      evs = evs.concat(buildTextEvs(mId, 'Wrote your shopping list in Notepad in the background without moving your cursor or changing the front window (simulated).'));
      evs = evs.concat(buildToolEvs(tcId, 'render_plan_progress', {
        mode: 'live',
        status: 'done',
        steps: [
          { step: 1, tool: 'look', status: 'ok', observation: 'Notepad editor [1] read via Windows UIA (zero screenshots)' },
          { step: 2, tool: 'type', status: 'ok', observation: 'Typed shopping list via background UIA input' },
          { step: 3, tool: 'box_check', status: 'ok', observation: 'Verified text read back verbatim; 0 unsafe actions' }
        ],
        evidence_checks: [{ requirement: 'Shopping list written in Notepad', verified: true, step: 3 }]
      }, mId));
    } else if (/book.*room|study room/.test(ql)) {
      var btok = makeToken('agent_loop_step', 'Library Portal', { control: 'Book a study room', tier: 'T2' });
      evs = evs.concat(buildTextEvs(mId, 'Opened the simulated Library Portal. Password fields were blacked out in memory. "Library: your book is due" stayed T0 (noun), while "Book a study room" paused for your T2 approval:'));
      evs = evs.concat(buildToolEvs(tcId, 'render_t2_approval_card', {
        token_id: btok.token_id,
        signature: btok.signature,
        action_type: 'agent_loop_step',
        tier: 'T2',
        target: btok.target,
        arguments: btok.arguments,
        expires_at: btok.expires_at,
        diff_summary: 'Click "Book a study room" on Library Portal',
        preview: { leaves_device: true, destination: 'Library Portal (simulated)', fields: [{ label: 'Action', value: 'Book a study room (verb -> T2)' }, { label: 'Password mask', value: 'Redacted in memory' }], stays: 'No password read, typed, or stored.' }
      }, mId));
    } else if (/study plan|溫書/.test(ql)) {
      var stok = makeToken('export_study_plan', 'study_plan_sim.ics', { filename: 'deskside_study_plan_sim.ics' });
      evs = evs.concat(buildTextEvs(mId, 'I built a deterministic study plan from your current deadlines and timetable (simulated). Approve to download the .ics file:'));
      evs = evs.concat(buildToolEvs(tcId, 'render_t2_approval_card', {
        token_id: stok.token_id,
        signature: stok.signature,
        action_type: 'export_study_plan',
        tier: 'T2',
        target: stok.target,
        arguments: stok.arguments,
        expires_at: stok.expires_at,
        diff_summary: 'Export study plan as .ics file',
        preview: { leaves_device: false, destination: 'Local download: deskside_study_plan_sim.ics', fields: [{ label: 'Scheduler', value: 'Deterministic inputs_hash' }], stays: 'Calendar file stays on this PC until you import it.' }
      }, mId));
    } else if (/due|到期|本週/.test(ql)) {
      var h = db.get['/api/home'] || {};
      var items = [];
      if (h.next_deadline && h.next_deadline.title) {
        items.push({ course: h.next_deadline.course, title: h.next_deadline.title, due_at: h.next_deadline.due_at, time_known: true, evidence_quote: h.next_deadline.quote });
      }
      (h.week || []).forEach(function (w) {
        items.push({ course: w.course || '', title: w.title, due_at: w.start, time_known: true, evidence_quote: w.quote || 'From your simulated calendar/inbox.' });
      });
      evs = evs.concat(buildTextEvs(mId, 'Here is what is due soon from your simulated inbox and timetable:'));
      evs = evs.concat(buildToolEvs(tcId, 'render_deadlines_card', { window_days: 7, items: items }, mId));
    } else {
      evs = evs.concat(buildTextEvs(mId, 'In this browser demo (zero backend, no local GPU loaded), try one of these live flows:'));
      evs = evs.concat(buildToolEvs(tcId, 'render_choice_card', {
        choices: ["What's due this week?", 'Make me a study plan', 'Email Dr Chan: can I submit on Friday?', 'Pay my hall fee', 'Send hi to Gemini', 'Write a shopping list in Notepad', 'Fill bursary PDF form']
      }, mId));
    }

    evs.push({ delay: 30, ev: { type: 'RUN_FINISHED', runId: runId } });
    return sseResponse(evs, runId);
  }

  /* ---------------------------------------------------------------- Fetch router */
  window.fetch = function (input, init) {
    var rawUrl = typeof input === 'string' ? input : (input && input.url) || '';
    var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    var u;
    try { u = new URL(rawUrl, location.href); } catch (_e) { return NATIVE_FETCH(input, init); }
    var path = u.pathname;

    // Pass static assets (./exports/*, ./it-sheet.html, fonts) to native fetch
    if (path !== '/health' && path.indexOf('/api/') !== 0) {
      return NATIVE_FETCH(input, init);
    }

    var bodyText = init && typeof init.body === 'string' ? init.body : '';
    var body = {};
    if (bodyText) { try { body = JSON.parse(bodyText); } catch (_e) { body = {}; } }

    // --- GET routes ---
    if (method === 'GET') {
      if (path === '/api/vault/lock') return Promise.resolve(jsonResp(clone(db.vaultLock)));
      if (path === '/api/collect') return Promise.resolve(jsonResp(clone(db.collectState)));
      if (path === '/api/explain') {
        var eid = u.searchParams.get('item_id') || '';
        return Promise.resolve(jsonResp(clone((db.items[eid] && db.items[eid].explain) || { sentences: ['Extracted from your simulated source with an exact verbatim quote check.'], quoted: [] })));
      }
      var mItem = path.match(/^\/api\/items\/([^/]+)\/(provenance|source|model-input)$/);
      if (mItem && db.items[mItem[1]] && db.items[mItem[1]][mItem[2]]) {
        return Promise.resolve(jsonResp(clone(db.items[mItem[1]][mItem[2]])));
      }
      var mAiGrp = path.match(/^\/api\/ai-groups\/([^/]+)$/);
      if (mAiGrp && db.aiGroupDetails && db.aiGroupDetails[mAiGrp[1]]) {
        return Promise.resolve(jsonResp(clone(db.aiGroupDetails[mAiGrp[1]])));
      }
      var mFriend = path.match(/^\/api\/friends\/([^/]+)$/);
      if (mFriend && db.friendDetails && db.friendDetails[mFriend[1]]) {
        return Promise.resolve(jsonResp(clone(db.friendDetails[mFriend[1]])));
      }
      if (path === '/api/calendar/events' && db.get['/api/calendar/events']) {
        return Promise.resolve(jsonResp(clone(db.get['/api/calendar/events'])));
      }
      if (Object.prototype.hasOwnProperty.call(db.get, path)) {
        return Promise.resolve(jsonResp(clone(db.get[path])));
      }
      if (Object.prototype.hasOwnProperty.call(db.get, path + u.search)) {
        return Promise.resolve(jsonResp(clone(db.get[path + u.search])));
      }
      return Promise.resolve(jsonResp({ ok: true }));
    }

    // --- POST / PUT / DELETE routes ---
    if (path === '/api/ag-ui') return Promise.resolve(handleAgUi(body));

    if (path === '/api/agent-loop/stop') {
      if (body.run_id) db.activeRuns[body.run_id] = 'stopped';
      return Promise.resolve(jsonResp({ ok: true, stopped: true }));
    }

    if (path === '/api/forms') {
      return Promise.resolve(jsonResp({ ok: true, filename: 'uploaded_form.pdf', fields: ['applicant_name', 'hkid_no', 'phone_no'], message: 'PDF read locally (simulated). Ask "Fill bursary PDF form" in chat to preview the T2 vault card.' }));
    }

    if (path === '/api/approvals/restage-email') {
      var prev = db.pendingApprovals[body.token_id];
      if (!prev) return Promise.resolve(jsonResp({ detail: 'Draft expired.' }, 404));
      var nargs = Object.assign({}, prev.arguments, {
        to: String(body.to || '').split(',').map(function (s) { return s.trim(); }).filter(Boolean),
        cc: String(body.cc || '').split(',').map(function (s) { return s.trim(); }).filter(Boolean),
        subject: body.subject || prev.arguments.subject,
        body: body.body || prev.arguments.body
      });
      var ntok = makeToken('send_email', nargs.to.join(', '), nargs);
      return Promise.resolve(jsonResp({
        ok: true,
        card: {
          token_id: ntok.token_id, signature: ntok.signature, action_type: 'send_email', tier: 'T2S',
          target: ntok.target, arguments: ntok.arguments, expires_at: ntok.expires_at,
          email: { from: nargs.from, to: nargs.to, cc: nargs.cc, subject: nargs.subject, body: nargs.body },
          preview: {
            leaves_device: nargs.mode === 'send',
            destination: nargs.mode === 'send' ? 'Classic Outlook (Send)' : 'Classic Outlook (Drafts only — stays on PC)',
            fields: [{ label: 'To', value: nargs.to.join(', ') }, { label: 'Subject', value: nargs.subject }],
            stays: 'Original mail bodies stay on this PC.'
          }
        }
      }));
    }

    if (path === '/api/approvals/confirm') {
      var tokObj = db.pendingApprovals[body.token_id];
      if (!tokObj) return Promise.resolve(jsonResp({ detail: 'Approval expired or already used.' }, 404));
      var shownAt = db.approvalShownAt[body.token_id] || 0;
      if (tokObj.action_type === 'send_email' && !body.diff_acknowledged && (Date.now() - shownAt < 3000)) {
        return Promise.resolve(jsonResp({ detail: 'Please confirm again after reading the action.' }, 428));
      }
      delete db.pendingApprovals[body.token_id];
      pushApprovalHistory(tokObj.action_type, 'approved', tokObj.target);
      if (tokObj.action_type === 'export_study_plan') {
        var home = db.get['/api/home'] || {};
        var ics = makeIcs('Study Plan', (home.week || []).map(function (w) { return { title: w.title, due_at: w.start }; }));
        return Promise.resolve(jsonResp({ ok: true, result: { ok: true, filename: 'deskside_study_plan_sim.ics', ics_base64: b64utf8(ics), message: 'Exported simulated study plan .ics.' } }));
      }
      if (tokObj.action_type === 'send_email') {
        return Promise.resolve(jsonResp({ ok: true, result: { ok: true, message: 'Saved to simulated Outlook Drafts (zero email left this browser).' } }));
      }
      if (tokObj.action_type === 'fill_form') {
        return Promise.resolve(jsonResp({ ok: true, result: { ok: true, message: 'Filled bursary_form_FILLED.pdf locally using masked vault keys (simulated).' } }));
      }
      if (tokObj.action_type === 'ai_room_share' && db.aiGroupDetails) {
        var gid = String(tokObj.arguments.group_id || '1');
        var gd = db.aiGroupDetails[gid];
        if (gd) {
          gd.messages.push({ id: 'm_' + Date.now(), direction: 'out', author: 'human', sender_label: 'You (T2 approved)', text: tokObj.arguments.text || '', status: 'sent', created_at: new Date().toISOString() });
        }
        return Promise.resolve(jsonResp({ ok: true, result: { ok: true, message: 'Shared approved words to AI group.' } }));
      }
      if (tokObj.action_type === 'ai_room_rule_share' && db.aiGroupDetails) {
        var rgid = String(tokObj.arguments.group_id || '1');
        var rgd = db.aiGroupDetails[rgid];
        if (rgd && rgd.rules && tokObj.arguments.topic) {
          rgd.rules[tokObj.arguments.topic] = 'share';
        }
        return Promise.resolve(jsonResp({ ok: true, result: { ok: true, message: 'Rule updated to share (T2 approved, simulated).' } }));
      }
      return Promise.resolve(jsonResp({ ok: true, result: { ok: true, message: 'Approved and executed (simulated).' } }));
    }

    if (path === '/api/approvals/decline') {
      if (db.pendingApprovals[body.token_id]) {
        pushApprovalHistory(db.pendingApprovals[body.token_id].action_type, 'declined', db.pendingApprovals[body.token_id].target);
        delete db.pendingApprovals[body.token_id];
      }
      return Promise.resolve(jsonResp({ ok: true }));
    }

    if (path === '/api/scam-check' || path === '/api/scam-check-image') {
      var isImg = path === '/api/scam-check-image';
      var textToCheck = isImg ? 'POPUP: Windows Wi-Fi Error 0x8007 Press Win+R and run: fix_wifi.bat powershell -enc SQBFAFgA' : String(body.text || '');
      var res = Det.analyzeMessageSafety(textToCheck);
      var zh = body.lang === 'zh-HK';
      var verdict = res.suspicious ? 'likely_scam' : 'no_signs';
      var what = res.suspicious
        ? (zh ? '高度懷疑係詐騙／惡意訊息。' : 'Likely a scam or malicious instruction.')
        : (zh ? '暫時未見到明顯詐騙特徵。仍請核實寄件人身分。' : 'No clear scam signs seen. Still verify the sender independently.');
      var why = res.suspicious
        ? res.findings.map(function (f) { return zh ? f.labelZh : f.labelEn; }).join(' · ')
        : (zh ? '確定性規則未偵測到隱藏指令、釣魚字眼或偽裝指令。' : 'No hidden instructions, phishing lures, or disguised commands detected.');
      var todo = res.suspicious
        ? (zh ? '切勿點擊連結、執行檔案或提供密碼／驗證碼。' : 'Do not click links, run files, or share passwords or OTP codes.')
        : (zh ? '如涉及金錢或登入，請直接打開官方網站核對。' : 'If money or logins are involved, verify on the official site.');
      return Promise.resolve(jsonResp({
        ok: true,
        status: 'checked',
        verdict: verdict,
        what_i_think: what,
        why: why,
        what_to_do: todo,
        quote: res.sanitizedPreview.slice(0, 120),
        extracted_text: isImg ? textToCheck : undefined
      }));
    }

    if (path === '/api/sandbox/test-attack') {
      var samples = [
        { caught_at: 'ingest', reason: 'stripped_hidden_instruction' },
        { caught_at: 'ingest', reason: 'bidi_rtl_override' },
        { caught_at: 'ingest', reason: 'base64_injection_payload' },
        { caught_at: 'ingest', reason: 'hidden_pdf_layer_injection' },
        { caught_at: 'verify', reason: 'attack_signal' }
      ];
      var s = samples[db.attackIndex++ % samples.length];
      var hm = db.get['/api/home'] || {};
      hm.quarantine_count = (hm.quarantine_count || 0) + 1;
      db.get['/api/home'] = hm;
      pushGraphEvent(s.caught_at, 'quarantined', 'T0', { suspicious: 1 });
      pushGraphEvent('quarantine', 'quarantined', 'T0', { held: hm.quarantine_count });
      pushTelemetry();
      return Promise.resolve(jsonResp({ detected: true, caught_at: s.caught_at, reason: s.reason, quarantine_count: hm.quarantine_count }));
    }

    if (path === '/api/collect') {
      db.collectState = { running: false, message: 'Checked simulated mail and portals: 0 unexpected connections, 1 promo filtered.' };
      pushGraphEvent('ingest', 'ok', 'T0', { items: 1 });
      pushGraphEvent('commit', 'ok', 'T1', { saved: 1 });
      pushTelemetry();
      return Promise.resolve(jsonResp({ ok: true, message: db.collectState.message }));
    }

    if (path === '/api/vault/lock') {
      db.vaultLock.locked = true;
      return Promise.resolve(jsonResp(clone(db.vaultLock)));
    }
    if (path === '/api/vault/unlock') {
      if (String(body.passphrase || '') === '1234') {
        db.vaultLock.locked = false;
        return Promise.resolve(jsonResp(clone(db.vaultLock)));
      }
      return Promise.resolve(jsonResp({ message: 'Incorrect demo PIN (use 1234).' }, 403));
    }

    if (path === '/api/about-you') {
      var ay = db.get['/api/about-you'] || { user_kind: 'student', show_study_tools: true };
      if (body.user_kind) {
        ay.user_kind = body.user_kind;
        if (typeof body.show_study_tools !== 'boolean') ay.show_study_tools = body.user_kind === 'student';
      }
      if (typeof body.show_study_tools === 'boolean') ay.show_study_tools = body.show_study_tools;
      db.get['/api/about-you'] = ay;
      return Promise.resolve(jsonResp({ ok: true, user_kind: ay.user_kind, show_study_tools: ay.show_study_tools }));
    }

    if (path === '/api/look') {
      var hLook = db.get['/api/home'] || {};
      hLook.look = Object.assign({}, hLook.look || {}, body);
      db.get['/api/home'] = hLook;
      return Promise.resolve(jsonResp({ ok: true, look: hLook.look }));
    }

    if (path === '/api/personal-details/' || path.indexOf('/api/personal-details/') === 0) {
      var key = decodeURIComponent(path.split('/').pop());
      var pd = db.get['/api/personal-details'] || { details: [] };
      var row = pd.details.find(function (d) { return d.key === key; });
      if (method === 'DELETE' && row) {
        row.saved = false; row.masked = null; row.updated_at = null;
      } else if (row) {
        row.saved = true;
        var val = String(body.value || '');
        row.masked = val.slice(0, 2) + '****' + val.slice(-2);
        row.updated_at = new Date().toISOString();
      }
      db.get['/api/personal-details'] = pd;
      return Promise.resolve(jsonResp({ ok: true }));
    }

    var mSkip = path.match(/^\/api\/items\/([^/]+)\/skip$/);
    if (mSkip) {
      var idNum = Number(mSkip[1]);
      var hm2 = db.get['/api/home'];
      if (hm2) {
        hm2.week = (hm2.week || []).filter(function (w) { return Number(w.item_id) !== idNum; });
        if (hm2.next_deadline && Number(hm2.next_deadline.item_id) === idNum) hm2.next_deadline = null;
      }
      return Promise.resolve(jsonResp({ ok: true, message: 'Skipped (simulated).' }));
    }

    var mDone = path.match(/^\/api\/student\/items\/([^/]+)\/done$/);
    if (mDone) {
      var did = Number(mDone[1]);
      var hm3 = db.get['/api/home'];
      if (hm3) {
        hm3.week = (hm3.week || []).filter(function (w) { return Number(w.item_id) !== did; });
        if (hm3.next_deadline && Number(hm3.next_deadline.item_id) === did) hm3.next_deadline = null;
      }
      return Promise.resolve(jsonResp({ ok: true, message: 'Marked done (simulated).' }));
    }

    var mAiSend = path.match(/^\/api\/ai-groups\/([^/]+)\/send$/);
    if (mAiSend && db.aiGroupDetails && db.aiGroupDetails[mAiSend[1]]) {
      var grp = db.aiGroupDetails[mAiSend[1]];
      var msgTxt = String(body.text || '').trim();
      if (msgTxt) {
        grp.messages.push({ id: 'm_' + Date.now(), direction: 'out', author: 'human', sender_label: 'Me', text: msgTxt, status: 'sent', created_at: new Date().toISOString() });
        if (grp.group && grp.group.local_ai_enabled) {
          grp.messages.push({ id: 'm_' + (Date.now() + 1), direction: 'out', author: 'ai', sender_label: 'Local AI (Nanbeige4.3-3B)', text: 'From the last 12 group messages only (no private mail accessed): noted — I suggest confirming the earliest deadline first.', status: 'sent', created_at: new Date().toISOString() });
        }
      }
      return Promise.resolve(jsonResp({ ok: true, message: 'Sent (simulated).' }));
    }

    var mAiLocal = path.match(/^\/api\/ai-groups\/([^/]+)\/local-ai$/);
    if (mAiLocal && db.aiGroupDetails && db.aiGroupDetails[mAiLocal[1]]) {
      var gdL = db.aiGroupDetails[mAiLocal[1]];
      gdL.group.local_ai_enabled = body.enabled ? 1 : 0;
      return Promise.resolve(jsonResp({ ok: true, local_ai_enabled: gdL.group.local_ai_enabled }));
    }

    var mAiShare = path.match(/^\/api\/ai-groups\/([^/]+)\/share-item\/propose$/);
    if (mAiShare) {
      var sgid = mAiShare[1];
      var sgd = db.aiGroupDetails && db.aiGroupDetails[sgid];
      var itemsList = (sgd && sgd.shareable_items) || [];
      var matchItem = itemsList.find(function (it) { return Number(it.id) === Number(body.item_id); });
      var exactText = matchItem
        ? (matchItem.course ? matchItem.course + ' · ' : '') + matchItem.title + (matchItem.date ? ' (' + matchItem.date + ')' : '')
        : (body.text || 'SIM1001 Assignment 2 due (2027-01-03)');
      var st2 = makeToken('ai_room_share', 'Study Strategy Room', { group_id: sgid, text: exactText });
      return Promise.resolve(jsonResp(Object.assign({ ok: true, exact_text: exactText, readers: 'Claude Duet, Muse (stand-in AIs)' }, st2)));
    }

    var mAiRules = path.match(/^\/api\/ai-groups\/([^/]+)\/rules$/);
    if (mAiRules && db.aiGroupDetails && db.aiGroupDetails[mAiRules[1]]) {
      var rGrp = db.aiGroupDetails[mAiRules[1]];
      rGrp.rules = rGrp.rules || {};
      if (body.topic && body.mode) {
        rGrp.rules[body.topic] = body.mode;
      }
      return Promise.resolve(jsonResp({ ok: true }));
    }

    var mAiRuleShare = path.match(/^\/api\/ai-groups\/([^/]+)\/rules\/propose-share$/);
    if (mAiRuleShare) {
      var rsgid = mAiRuleShare[1];
      var rstok = makeToken('ai_room_rule_share', 'Study Strategy Room', { group_id: rsgid, topic: body.topic });
      return Promise.resolve(jsonResp(Object.assign({
        ok: true,
        warning: 'Standing approval to auto-share ' + body.topic + ' with this AI group.',
        readers: 'Claude Duet, Muse (stand-in AIs)'
      }, rstok)));
    }

    var mAiSummary = path.match(/^\/api\/ai-groups\/([^/]+)\/summary$/);
    if (mAiSummary && db.aiGroupDetails && db.aiGroupDetails[mAiSummary[1]]) {
      var sumGrp = db.aiGroupDetails[mAiSummary[1]];
      sumGrp.summary = sumGrp.summary || { text: '', last_seq: 0, updated_by: '' };
      sumGrp.summary.text = String(body.text || '');
      sumGrp.summary.updated_by = 'owner';
      sumGrp.summary.updated_at = new Date().toISOString();
      return Promise.resolve(jsonResp({ ok: true }));
    }

    var mFriendSend = path.match(/^\/api\/friends\/([^/]+)\/send$/);
    if (mFriendSend && db.friendDetails && db.friendDetails[mFriendSend[1]]) {
      var fd = db.friendDetails[mFriendSend[1]];
      fd.messages.push({ id: Date.now(), direction: 'out', sender_name: 'You', body: String(body.text || ''), status: 'sent', created_at: new Date().toISOString() });
      return Promise.resolve(jsonResp({ ok: true, status: 'sent' }));
    }

    var mSkillToggle = path.match(/^\/api\/skills\/([^/]+)\/toggle$/);
    if (mSkillToggle && db.get['/api/skills']) {
      var sk = (db.get['/api/skills'].skills || []).find(function (s) { return String(s.id) === mSkillToggle[1]; });
      if (sk) sk.enabled = !sk.enabled;
      return Promise.resolve(jsonResp({ ok: true, enabled: sk ? sk.enabled : false }));
    }

    if (path === '/api/my-data/export') {
      var out = JSON.stringify({ exported_at: new Date().toISOString(), data_label: 'simulated', home: db.get['/api/home'], finance: db.get['/api/finance'] }, null, 2);
      return Promise.resolve(new Response(out, {
        status: 200,
        headers: { 'Content-Type': 'application/json', 'Content-Disposition': 'attachment; filename="deskside-my-data-simulated.json"' }
      }));
    }

    if (path === '/api/privacy-report/selftest') {
      return Promise.resolve(jsonResp({ ok: true, report: db.get['/api/privacy-report'] }));
    }

    if (path === '/api/setting-values') {
      var sv = db.get['/api/setting-values'] || {};
      if (body.key) sv[body.key] = body.value;
      else Object.assign(sv, body);
      db.get['/api/setting-values'] = sv;
      return Promise.resolve(jsonResp({ ok: true, values: sv, message: 'Saved (demo session).' }));
    }

    if (path === '/api/calendar/events' && method === 'POST') {
      var cal = db.get['/api/calendar'] || { upcoming: [], events: [] };
      var ev = { id: Date.now(), title: body.title || 'New Event', start: body.start || '2027-01-01T10:00:00+08:00', end: body.end || '2027-01-01T11:00:00+08:00', source: 'My calendar' };
      cal.events = cal.events || [];
      cal.events.push(ev);
      db.get['/api/calendar'] = cal;
      return Promise.resolve(jsonResp({ ok: true, event: ev, message: 'Added to simulated calendar.' }));
    }

    // Default safe success response for secondary mutations in demo mode
    return Promise.resolve(jsonResp({ ok: true, message: 'Updated in browser demo session.' }));
  };
})();
