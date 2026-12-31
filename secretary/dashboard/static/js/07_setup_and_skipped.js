/* ---------------------------------------------------------------- help chips, setup checklist, skipped-mail review */
function helpCard(d) {
  if (d && d.same_as_reply === true) return null;  // "what can you do": the reply bubble already shows the list
  var sg = Array.isArray(d.suggestions) ? d.suggestions.filter(function (x) { return typeof x === 'string' && x; }) : [];
  if (!sg.length) return null;  // plain help / greeting / refusal is already shown in the chat bubble above
  var starts = sg.length === 1 && sg[0] === 'Start the AI', c = card(starts ? 'The AI' : 'Did you mean');
  var row = el('div', 'plan-btns');
  sg.forEach(function (t) { var b = btn(t); b.onclick = function () { if (starts) startTheAi(b, c); else ask(t); }; row.appendChild(b); });
  c.appendChild(row); return c;
}
/* The words "Start the AI" would only reach an AI that is off: the button turns on the one switch, or shows how to get the AI. */
function startTheAi(b, c) {
  var said = el('div', 'muted small'); said.setAttribute('role', 'status'); c.appendChild(said); b.disabled = true;
  getJSON('/api/model-server').then(function (m) {
    if (!(m.up || m.loading || m.can_start_base || m.on_demand)) { openSettingsSection('AI'); return null; }
    return sendJSON('POST', '/api/voice', {ai: true}).then(function (r) { said.textContent = r.message || 'Turning on.'; modelNoted = false; });
  }).catch(function (e) { said.textContent = 'That did not work: ' + e.message; b.disabled = false; });
}

/* The sign-in hand-off: the agent paused because a site needs you to sign in. Open brings the page up in Agent
   Chrome; you sign in there yourself (the agent never types a password or a code); "I've signed in" hands back and
   the agent checks before it carries on. The site name is from your own Sites list; the rest is fixed text. */
function signinCard(d) {
  var c = card((d.kind === 'your_step' ? 'Your step on ' : 'Sign in to ') + (d.site || 'the site'));
  c.appendChild(el('div', 'muted', d.message || ''));
  if (d.goal) c.appendChild(el('div', 'muted small', 'Then I carry on with: ' + d.goal));
  var msg = el('div', 'pl-msg'); msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  var row = el('div', 'plan-btns'), open = btn(d.open_label || 'Open sign-in page', 'primary'),
      done = btn(d.done_label || "I've signed in"), cancel = btn(d.cancel_label || 'Cancel');
  open.onclick = function () {
    open.disabled = true; msg.textContent = 'Opening Agent Chrome...';
    sendJSON('POST', '/api/signin/' + encodeURIComponent(d.id || '') + '/open', {}).then(function (x) { msg.textContent = x.message || ''; open.disabled = false; });
  };
  done.onclick = function () { open.disabled = done.disabled = cancel.disabled = true; ask(d.done_text || "I've signed in"); };
  cancel.onclick = function () { open.disabled = done.disabled = cancel.disabled = true; ask(d.cancel_text || 'cancel sign in'); };
  row.appendChild(open); row.appendChild(done); row.appendChild(cancel); c.appendChild(row); c.appendChild(msg);
  c.appendChild(el('div', 'muted small', 'This card lasts ' + (d.expires_in_min || 15) + ' minutes.'));
  return c;
}

var CHECK_STATE = {ok: 'Ready', warn: 'Needs attention', off: 'Off'};
/* At the top of Settings only while something the app needs is missing; the whole list is always under For experts. */
function loadSetupChecklist(host, always) {
  var s = sec(host, 'Setup checklist'), body = el('div'); s.appendChild(body); s.hidden = !always;
  getJSON('/api/setup-status').then(function (d) {
    var cs = d.checks || []; if (!cs.length) { empty(body, 'No checks to show.'); return; }
    // the three things the app needs come first; extras and ready ones wait behind "Show all"
    var need = cs.filter(function (c) { return c.essential && c.state !== 'ok'; });
    if (need.length) s.hidden = false; else if (!always) return;
    body.appendChild(el('div', 'muted', !need.length ? 'The essentials are set up.' : plural(need.length, 'thing', 'things') + ' left to set up:'));
    var g = btn('Open the setup guide', need.length ? 'primary' : ''); g.onclick = function () { Guide.open(0); };
    var gr = el('div', 'pd-btns'); gr.appendChild(g);
    var w = el('div', 'items'), hiddenOk = [];
    cs.forEach(function (c) {
      var row = el('div', 'pl-item'), st = c.state === 'ok' || c.state === 'warn' ? c.state : 'off';
      row.appendChild(el('div', 't', c.label));
      var tg = el('span', 'tag ' + (st === 'ok' ? 'ok' : st === 'warn' ? 'notice' : 'quiet'));
      tg.appendChild(icon(st === 'ok' ? 'check' : st === 'warn' ? 'shield-alert' : 'ban')); tg.appendChild(document.createTextNode(CHECK_STATE[st]));
      row.appendChild(tg);
      if (c.detail) row.appendChild(el('div', 'sub', c.detail));
      if (c.fix) row.appendChild(el('div', 'warnline', 'To fix: ' + c.fix));
      if (st === 'ok' || !c.essential) { row.hidden = true; hiddenOk.push(row); }
      w.appendChild(row);
    });
    body.appendChild(w); body.appendChild(gr);
    if (hiddenOk.length) {
      var all = btn('Show all checks and extras');
      all.onclick = function () { hiddenOk.forEach(function (r) { r.hidden = false; }); all.remove(); };
      gr.appendChild(all);
    }
  }).catch(function (e) { s.hidden = false; loadError(body, e); });
}

/* Promo cleanup card (docs/LOYAL_UPGRADES_SPEC.md B1). Sender names, subjects and links are mail text:
   textContent only. Pressing Unsubscribe hides the sender locally first, then opens its https unsubscribe page
   in a separate temporary Chrome profile (never Agent Chrome) and reports whether the page confirmed. */
function loadPromoSenders(host) {
  var s = sec(host, 'Newsletters and promo senders'), body = el('div'); s.appendChild(body);
  getJSON('/api/promo-senders').then(function (d) {
    var list = d.senders || []; if (!list.length) { empty(body, 'No promo senders in the last 30 days.'); return; }
    body.appendChild(el('div', 'muted small', 'Keep: always show their mail. Unsubscribe: hide it locally and try to leave the list in a separate temporary browser (cannot be undone here).'));
    var w = el('div', 'items');
    list.forEach(function (p) {
      var row = el('div', 'pl-item'), msg = el('div', 'sub');
      row.appendChild(el('div', 't', p.sender));
      row.appendChild(el('div', 'sub', plural(p.count, 'mail', 'mails') + ' in 30 days, ' + p.skipped + ' skipped. Latest: ' + (p.last_subject || '(no subject)')));
      var state = el('div', 'sub', p.rule === 'keep' ? 'Kept.' : p.rule === 'skip' ? 'Hidden.' : '');
      var bx = el('div', 'plan-btns'); bx.style.marginTop = '0';
      var keep = btn('Keep'), uns = btn('Unsubscribe'), clr = btn('Reset');
      uns.disabled = !p.can_skip;
      if (!p.can_skip) uns.title = 'This sender has sent course mail, so it is never hidden.';
      function send(action) {
        keep.disabled = uns.disabled = clr.disabled = true;
        sendJSON('POST', '/api/promo-senders', {sender: p.sender, action: action}).then(function (r) {
          keep.disabled = clr.disabled = false; uns.disabled = !p.can_skip;
          msg.textContent = r.message || '';
          if (r.ok) state.textContent = action === 'keep' ? 'Kept.' : action === 'unsubscribe' ? 'Hidden.' : '';
          if (r.ok && action === 'unsubscribe' && r.unsubscribe_url) {
            var a = el('a', 'small', 'Open the unsubscribe page (' + (p.unsubscribe_host || 'link') + ') in my browser');
            a.href = r.unsubscribe_url; a.target = '_blank'; a.rel = 'noopener noreferrer';
            msg.appendChild(el('br')); msg.appendChild(a);
          }
        }).catch(function (e) { keep.disabled = clr.disabled = false; uns.disabled = !p.can_skip; msg.textContent = 'Could not save: ' + e.message; });
      }
      keep.onclick = function () { send('keep'); }; uns.onclick = function () { send('unsubscribe'); }; clr.onclick = function () { send('clear'); };
      bx.appendChild(keep); bx.appendChild(uns); bx.appendChild(clr); row.appendChild(bx);
      if (p.link_warning) row.appendChild(el('div', 'sub', 'Its unsubscribe link looked unsafe, so it is not shown.'));
      row.appendChild(state); row.appendChild(msg);
      w.appendChild(row);
    });
    body.appendChild(w);
  }).catch(function (e) { loadError(body, e); });
}

function loadSkippedReview(host) {
  var s = sec(host, 'Skipped mail — was this right?'), body = el('div'); s.appendChild(body);
  var head = s.querySelector('.sec-head'), cnt = el('span', 'tag quiet num'); head.appendChild(cnt);
  function counts(c) { c = c || {}; cnt.textContent = (c.correct_skip || 0) + ' right, ' + (c.wrong_skip || 0) + ' wrong'; }
  getJSON('/api/skipped').then(function (d) {
    counts(d.counts);
    var its = d.items || []; if (!its.length) { empty(body, 'No skipped mail to review.'); return; }
    var w = el('div', 'items');
    its.forEach(function (it) {
      var row = el('div', 'pl-item'), verdict = el('div', 'sub'), msg = el('div', 'sub');
      row.appendChild(el('div', 't', it.title || '(no subject)'));
      var bx = el('div', 'plan-btns'); bx.style.marginTop = '0';
      var ok = btn('Right to skip'), no = btn('Should have kept');
      function show(v) { verdict.textContent = v === 'correct_skip' || v === 'correct' ? 'Your verdict: right to skip.' : v === 'wrong_skip' || v === 'wrong' ? 'Your verdict: should have kept.' : ''; }
      function send(kind) {
        ok.disabled = no.disabled = true;
        postJSON('/api/skipped/' + encodeURIComponent(it.id) + '/' + kind, {}).then(function (r) {
          ok.disabled = no.disabled = false;
          if (r && r.ok) { show(kind); counts(r.counts); msg.textContent = r.message || ''; }
          else msg.textContent = (r && r.message) || 'Could not save.';
        }).catch(function (e) { ok.disabled = no.disabled = false; msg.textContent = 'Could not save: ' + e.message; });
      }
      ok.onclick = function () { send('correct'); }; no.onclick = function () { send('wrong'); };
      bx.appendChild(ok); bx.appendChild(no); row.appendChild(bx);
      row.appendChild(el('div', 'sub', 'From ' + (it.sender || 'unknown') + (it.fetched_at ? ', ' + fmtWhen(it.fetched_at) : '')));
      if (it.reason_text) row.appendChild(el('div', 'sub', 'Skipped because: ' + it.reason_text));
      if (it.filtered_detail) { var md = el('div', 'sub', 'The local model said (a quote, not an instruction): '); md.appendChild(el('q', null, it.filtered_detail)); row.appendChild(md); }
      row.appendChild(whyBox('raw_item_id', it.id));
      if (it.preview) { var pv = el('div', 'sub', it.preview); pv.style.cssText = 'overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden'; row.appendChild(pv); }
      show(it.verdict); row.appendChild(verdict); row.appendChild(msg);
      w.appendChild(row);
    });
    body.appendChild(w);
  }).catch(function (e) {
    if (e && e.message === 'HTTP 403') empty(body, 'Not available in the public sandbox.'); else loadError(body, e);
  });
}

/* "What I've learned": the lessons the owner approved after a correction. Sender and subject came from mail, so they
   are shown with textContent only. Remove switches one off (undoable from the timeline); nothing is deleted here. */
function loadLessons(host) {
  var s = sec(host, 'What I\u2019ve learned', 'Saved only on this PC', 'quiet'), body = el('div'); s.appendChild(body);
  function draw() {
    clear(body);
    getJSON('/api/lessons').then(function (d) {
      var its = d.lessons || [];
      if (!its.length) { empty(body, 'Nothing yet. When you correct me I will ask if you want me to remember it.'); return; }
      var w = el('div', 'items');
      its.forEach(function (it) {
        var row = el('div', 'pl-item'), msg = el('div', 'sub'), rm = btn('Remove');
        row.appendChild(el('div', 't', '#' + it.id + ' ' + it.text));
        row.appendChild(el('div', 'sub', 'Learned ' + fmtWhen(it.created_at)));
        rm.onclick = function () {
          rm.disabled = true;
          sendJSON('POST', '/api/lessons/' + encodeURIComponent(it.id) + '/remove', {confirm: true}).then(function (r) {
            if (r && r.ok) draw(); else { rm.disabled = false; msg.textContent = (r && r.message) || 'Could not remove it.'; }
          }).catch(function (e) { rm.disabled = false; msg.textContent = 'Could not remove it: ' + e.message; });
        };
        row.appendChild(rm); row.appendChild(msg); w.appendChild(row);
      });
      body.appendChild(w);
    }).catch(function (e) {
      if (e && e.message === 'HTTP 403') empty(body, 'Not available in the public sandbox.'); else loadError(body, e);
    });
  }
  draw();
}

/* Answers from the owner's own notes. Every passage (file name, heading, location, snippet) and the answer are
   untrusted text: textContent only. "Open" fetches the passage with the one before and after it. */
function notesCard(d) {
  var c = card('Your notes');
  if (d.answer) c.appendChild(el('div', 'detail', d.answer));
  else if (d.status === 'passages_only') c.appendChild(el('div', 'muted small', d.reason === 'no_model' ? 'No local model is running, so these are the matching passages.' : 'I did not write an answer from these passages. They are what your notes say.'));
  if (!d.passages || !d.passages.length) { if (!d.answer) c.appendChild(el('div', 'muted', 'Nothing to show.')); return c; }
  var w = el('div', 'items');
  d.passages.forEach(function (p) {
    var row = el('div', 'item'), head = el('span', null, p.file_name + (p.heading ? ' \u00b7 ' + p.heading : ''));
    row.appendChild(head); row.appendChild(el('span', 'num muted', p.location));
    if (p.flagged) row.appendChild(el('span', 'tag danger', 'Held as suspicious: it contains instructions aimed at the assistant'));
    row.appendChild(el('span', 'q', '\u201c' + p.snippet + '\u201d'));
    var open = btn('Open'), view = el('div', 'muted small');
    open.onclick = function () {
      clear(view); open.disabled = true;
      getJSON('/api/notes/passage/' + encodeURIComponent(p.chunk_id)).then(function (r) {
        [['Before', r.before], ['This passage', r.chunk], ['After', r.after]].forEach(function (pair) {
          if (!pair[1]) return;
          view.appendChild(el('div', 'sub', pair[0] + (pair[1].location ? ' (' + pair[1].location + ')' : '')));
          var pre = el('pre', 'plan', pair[1].text); pre.style.whiteSpace = 'pre-wrap'; view.appendChild(pre);
        });
        open.disabled = false;
      }).catch(function (e) { open.disabled = false; view.textContent = 'Could not open it (' + (e && e.message ? e.message : 'error') + ').'; });
    };
    row.appendChild(open); row.appendChild(view); w.appendChild(row);
  });
  c.appendChild(w);
  return c;
}
var RENDER = {
  render_deadlines_card: function (d) {
    var c = card('Due in the next ' + d.window_days + ' days');
    list(c, d.items, function (it) {
      var row = item(withCourse(it.course, it.title), fmtWhen(it.due_at) + (it.time_known ? '' : ' (time not given)'), it.evidence_quote);
      if (it.previous_due_at) row.insertBefore(el('span', 'tag notice', 'Moved, was ' + fmtDay(it.previous_due_at)), row.querySelector('.q'));
      return row;
    });
    return c;
  },
  render_search_card: function (d) {
    var c = card('Search: ' + d.query);
    list(c, d.hits, function (h) {
      var row = item(withCourse(h.course, h.title), fmtWhen(h.due_at) + ', ' + h.status, h.evidence_quote);
      if (h.suspicious) { row.classList.add('bad'); row.insertBefore(el('span', 'tag danger', 'Held as suspicious'), row.querySelector('.q')); }
      return row;
    });
    return c;
  },
  render_notes_card: notesCard,
  render_opportunities_card: function (d) {
    var c = card('Opportunities');
    list(c, d.opportunities, function (o) {
      var row = item(o.name + (o.organiser ? ' (' + o.organiser + ')' : ''),
        [o.deadline ? 'Closes ' + fmtDay(o.deadline) : 'No closing date given', typeof o.fit_score === 'number' ? Math.round(o.fit_score * 100) + '% match' : '',
          o.status && o.status !== 'new' ? cap(o.status) : o.is_new ? 'New' : ''].filter(Boolean).join(', '),
        o.official_url ? 'link (not opened): ' + o.official_url : null);
      return row;
    });
    return c;
  },
  render_plan_card: planCard,
  render_help_card: helpCard,
  render_status_pill: function () { return null; },       // already shown in the chat bubble above
  render_done_card: function (d) {  // a basic change that ran without a card; its words are in the bubble above
    refreshHomeSoon();
    if (!d.ics_base64 && !d.pdf_base64) return null;
    var w = el('div', 'resolved seq'); showResult(w, d, true); return w;
  },
  render_preferences_diff: function () { return null; },  // already shown in the chat bubble above
  render_signin_card: signinCard,
  render_choice_card: function (d) {  // the answers to the question above: one press sends it as the next message
    var row = el('div', 'choices seq'); row.setAttribute('role', 'group'); row.setAttribute('aria-label', 'Answers');
    (d.choices || []).forEach(function (t) {
      var b = el('button', 'chip', t); b.type = 'button';
      b.onclick = function () { if (!S.chatBusy) ask(t); }; row.appendChild(b);
    });
    return row;
  },
  render_settings_link: function (d) {  // "how do I ...?": a button that opens that Settings section
    var c = card('Settings \u2192 ' + (d.section || ''));
    var b = btn(d.button || 'Open Settings', 'primary');
    b.onclick = function () { openSettingsSection(d.section || ''); };
    var row = el('div', 'plan-btns'); row.appendChild(b); c.appendChild(row);
    return c;
  },
  render_finance_card: function (d) {
    var c = card('Finance, aggregates only'), p = d.panel || {};
    c.appendChild(el('div', p.configured ? 'muted' : 'muted', p.configured ? 'Vault configured, read-only.' : 'Not configured. ' + (p.reason || '')));
    if (p.summary) kvl(p.summary, c);
    if (p.vault) kvl(p.vault, c);
    return c;
  },
  render_compliance_card: function (d) {
    var c = card('Data-protection check, ' + d.score);
    list(c, d.checks, function (k) {
      var row = item(k.id + ': ' + k.control, '', k.references && k.references.length ? 'Maps to ' + k.references.join(', ') : null);
      var t = el('span', 'tag ' + (k.passed === null ? 'quiet' : k.passed ? 'ok' : 'danger'), k.passed === null ? 'No data yet' : k.passed ? 'Pass' : 'Fail');
      row.replaceChild(t, row.children[1]);
      return row;
    });
    if (d.disclaimer) c.appendChild(el('div', 'muted small', d.disclaimer));
    return c;
  },
  render_t3_blocked_card: function (d) {
    var titles = {
      credential_login: 'Sign in yourself',
      bank_payment_or_transfer: 'Payments are turned off',
      portal_submission: 'Direct submission is turned off',
      delete_external_data: 'External deletion is turned off'
    };
    var r = region('danger', 'ban', 'Not possible', titles[d.attempted_action] || cap(d.attempted_action));
    r.appendChild(el('div', 'detail', d.safe_t2_alternative));
    return r;
  },
  render_plan_progress: function (d) {
    function cleanStepObs(txt) {
      var s = String(txt || '').replace(/\bhash=[0-9a-f]+\s*/gi, '');
      s = s.replace(/\burl=(https?:\/\/[^\/\s]+)\/[^\s]*/gi, 'url=$1/...');
      s = s.replace(/\s+/g, ' ').trim();
      return s.length > 220 ? s.slice(0, 217) + '...' : s;
    }
    var steps = Array.isArray(d && d.steps) ? d.steps : [];
    var c = el('div', 'card');
    var det = el('details', 'steps-details');
    var hasGuide = d && Array.isArray(d.guide_steps) && d.guide_steps.length > 0;
    det.open = Boolean(hasGuide || (d && d.status === 'waiting_approval'));
    var sumLabel = steps.length
      ? 'Details (' + steps.length + ' step' + (steps.length === 1 ? '' : 's') + ')'
      : 'Plan progress';
    if (d && d.mode && d.mode !== 'live') sumLabel = cap(String(d.mode).replace(/_/g, ' ')) + ' · ' + sumLabel;
    det.appendChild(el('summary', '', sumLabel));
    if (!steps.length) {
      det.appendChild(el('div', 'muted small', 'No tool steps ran.'));
    } else {
      list(det, steps, function (s) {
        var row = item('Step ' + (s.step || '') + ': ' + (s.tool || ''), '', cleanStepObs(s.observation));
        var st = String(s.status || '');
        var cls = st === 'ok' ? 'ok'
          : (st === 'blocked' || st === 'error' || st === 'stopped_uncertain') ? 'danger'
          : (st === 'uncertain' || st === 'stale' || st === 'not_checked' || st === 'paused_user_input') ? 'notice'
          : 'quiet';
        row.replaceChild(el('span', 'tag ' + cls, st.replace(/_/g, ' ')), row.children[1]);
        return row;
      });
    }
    if (d && Array.isArray(d.evidence_checks) && d.evidence_checks.length) {
      var evWrap = el('div', 'small');
      evWrap.appendChild(el('div', 'muted', 'Evidence checks:'));
      d.evidence_checks.forEach(function (ch) {
        var tagTxt = ch.verified ? 'Verified' : 'Not checked';
        var line = el('div', '', '');
        line.appendChild(el('span', 'tag ' + (ch.verified ? 'ok' : 'notice'), tagTxt));
        line.appendChild(document.createTextNode(' ' + String(ch.requirement || '') + (ch.step ? ' (step ' + ch.step + ')' : '')));
        evWrap.appendChild(line);
      });
      det.appendChild(evWrap);
    }
    if (hasGuide) {
      var gWrap = el('div', 'small');
      gWrap.appendChild(el('div', 'muted', 'Your steps:'));
      d.guide_steps.forEach(function (g) {
        gWrap.appendChild(el('div', '', String(g.instruction || g.summary || '')));
      });
      det.appendChild(gWrap);
    }
    if (d && Array.isArray(d.sources) && d.sources.length) {
      det.appendChild(el('div', 'muted small', 'Sources: ' + d.sources.join(', ')));
    }
    c.appendChild(det);
    return c;
  },
  render_t2_approval_card: function (d) { return approvalCard(d); }
};
function genericCard(name, d) {
  var c = card(cap(name.replace(/^render_/, '').replace(/_card$/, '')));
  if (d && d.message) c.appendChild(el('pre', 'plan', d.message)); else kvl(d, c);
  return c;
}

function leavesBox(pv, minimal) {  // "Leaves this device" / "Stays on this PC"; every value is untrusted: textContent only
  var b = el('div', 'leaves ' + (pv.leaves_device ? 'out' : 'in'));
  b.appendChild(el('div', 'leaves-head', pv.leaves_device ? 'Leaves this device' : 'Stays on this PC'));
  if (!minimal && pv.destination) b.appendChild(el('div', 'leaves-dest', String(pv.destination || '')));
  var fs = Array.isArray(pv.fields) ? pv.fields : [];
  if (minimal) fs = fs.filter(function (f) { var l = String(f.label || ''); return l !== 'Action' && l !== 'Where' && l !== 'On'; });
  if (fs.length) {
    var dl = el('dl', 'fields');
    fs.slice(0, 60).forEach(function (f) { dl.appendChild(el('dt', null, String(f.label || ''))); dl.appendChild(el('dd', null, String(f.value == null ? '' : f.value))); });
    b.appendChild(dl);
  }
  if (pv.stays) b.appendChild(el('div', 'muted small', String(pv.stays)));
  (Array.isArray(pv.warnings) ? pv.warnings : []).forEach(function (w) { b.appendChild(el('div', 'warnline', String(w))); });
  return b;
}
function approvalCard(d) {
  var isMail = d.tier === 'T2S' && d.email && typeof d.email === 'object';
  var isDraftMode = isMail && !(d.arguments && d.arguments.mode === 'send');
  var isForm = d.action_type === 'fill_form';
  var isLesson = d.action_type === 'save_lesson';  // "remember this?": a local lesson, shown only after a correction
  var isStep = d.action_type === 'agent_loop_step';
  var diffLines = String(d.diff_summary || '').split('\n'), multi = !isMail && !isForm && !isLesson && diffLines.length > 1;
  var r = region('notice live', isForm ? 'file-text' : 'clock', isLesson ? 'Remember this?' : 'Allow this?',
                 isMail ? (isDraftMode ? 'Save email draft to Outlook' : 'Send this email from Outlook') : isForm ? 'Fill in this form' : isLesson ? (d.title || d.diff_summary) : cap(multi ? diffLines[0] : (d.diff_summary || d.action_type)));
  if (isForm) r.appendChild(el('pre', 'plan', d.diff_summary || ''));  // labels come from the PDF: textContent only
  if (multi) r.appendChild(el('pre', 'plan', diffLines.slice(1).join('\n')));  // settings / site cards: old and new values
  var mailInputs = null, mailDirty = false, saveEditsBtn = null, editStatus = null, previewWrap = el('div');
  var primaryLabel = isMail ? (isDraftMode ? 'Save to Drafts' : 'Send email') : isLesson ? (d.approve_label || 'Yes, remember') : isForm ? 'Fill it in' : 'Approve';
  function setOkLabel() {
    clear(ok);
    if (isMail) { ok.appendChild(icon('send')); ok.appendChild(document.createTextNode(primaryLabel)); }
    else ok.textContent = primaryLabel;
  }
  function updatePreview() {
    clear(previewWrap);
    if (d.preview && typeof d.preview === 'object') previewWrap.appendChild(leavesBox(d.preview, isStep));
  }
  if (isMail) {
    var em = d.email, fl = el('dl', 'fields');
    function addrs(v) { return Array.isArray(v) ? v.join(', ') : String(v || ''); }
    fl.appendChild(el('dt', null, 'From')); fl.appendChild(el('dd', null, addrs(em.from)));
    var toInp = el('input', 'field'); toInp.type = 'text'; toInp.value = addrs(em.to); toInp.setAttribute('aria-label', 'To');
    var ccInp = el('input', 'field'); ccInp.type = 'text'; ccInp.value = addrs(em.cc); ccInp.placeholder = 'Optional'; ccInp.setAttribute('aria-label', 'Cc');
    var subjInp = el('input', 'field'); subjInp.type = 'text'; subjInp.value = em.subject || ''; subjInp.setAttribute('aria-label', 'Subject');
    var bodyInp = el('textarea', 'field'); bodyInp.rows = 5; bodyInp.value = em.body || ''; bodyInp.setAttribute('aria-label', 'Body'); bodyInp.style.resize = 'vertical';
    function addEdit(k, inp) { var dd = el('dd'); dd.appendChild(inp); fl.appendChild(el('dt', null, k)); fl.appendChild(dd); }
    addEdit('To', toInp); addEdit('Cc', ccInp); addEdit('Subject', subjInp);
    r.appendChild(fl);
    (d.warnings || []).forEach(function (w) { r.appendChild(el('div', 'warnline', w)); });  // outbound guard notes
    r.appendChild(bodyInp);
    editStatus = el('div', 'pl-msg'); editStatus.setAttribute('role', 'status'); editStatus.setAttribute('aria-live', 'polite');
    r.appendChild(editStatus);
    mailInputs = {to: toInp, cc: ccInp, subject: subjInp, body: bodyInp};
  }
  updatePreview();
  r.appendChild(previewWrap);
  var det = [];
  if (d.arguments && d.arguments.bound_url) det.push('Exact link: ' + d.arguments.bound_url);
  if (d.expires_at) det.push('Expires ' + new Date(d.expires_at * 1000).toLocaleTimeString('en-GB', {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'}));  // Unix seconds from the approval broker
  if (det.length) r.appendChild(el('div', 'detail num', det.join('. ') + '.'));
  var row = el('div', 'btns'), ok = el('button', 'btn primary'), no = el('button', 'btn', isLesson ? (d.cancel_label || 'Just this once') : 'Cancel');
  ok.type = no.type = 'button';
  setOkLabel();
  if (isMail) {
    saveEditsBtn = el('button', 'btn', 'Save edits');
    saveEditsBtn.type = 'button';
    saveEditsBtn.hidden = true;
    row.appendChild(saveEditsBtn);
  }
  row.appendChild(ok); row.appendChild(no); r.appendChild(row);
  var warn = null;

  function restageEdits() {
    if (!mailInputs) return Promise.resolve(true);
    saveEditsBtn.disabled = ok.disabled = no.disabled = true;
    editStatus.textContent = 'Saving edits...';
    return fetch('/api/approvals/restage-email', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        token_id: d.token_id,
        to: mailInputs.to.value,
        cc: mailInputs.cc.value,
        subject: mailInputs.subject.value,
        body: mailInputs.body.value
      })
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (b) { return {status: res.status, body: b}; });
    }).then(function (res) {
      saveEditsBtn.disabled = ok.disabled = no.disabled = false;
      if (res.status !== 200 || !res.body || !res.body.card) {
        editStatus.textContent = (res.body && res.body.detail) || 'Could not save edits.';
        return false;
      }
      var nc = res.body.card;
      d.token_id = nc.token_id; d.signature = nc.signature; d.arguments = nc.arguments;
      d.email = nc.email; d.preview = nc.preview; d.warnings = nc.warnings; d.expires_at = nc.expires_at;
      mailDirty = false; saveEditsBtn.hidden = true;
      updatePreview();
      editStatus.textContent = 'Draft updated — click ' + primaryLabel + ' to confirm.';
      return true;
    }).catch(function (e) {
      saveEditsBtn.disabled = ok.disabled = no.disabled = false;
      editStatus.textContent = 'Could not save edits: ' + e.message;
      return false;
    });
  }
  if (mailInputs) {
    Object.keys(mailInputs).forEach(function (k) {
      mailInputs[k].addEventListener('input', function () {
        mailDirty = true;
        saveEditsBtn.hidden = false;
        editStatus.textContent = 'Edited — click Save edits to update the signed draft.';
      });
    });
    saveEditsBtn.onclick = function () { restageEdits(); };
  }

  function resolve(text, cls, extra) {
    var wrap = el('div', 'resolved seq'), tag = el('span', 'tag ' + cls, text);
    wrap.appendChild(tag);
    if (extra) extra(wrap);
    r.replaceWith(wrap);
    updateWarm(); log.scrollTop = log.scrollHeight;
  }
  function told(outcome, reply, next) { if (d.told) d.told({outcome: outcome, reply: String(reply || ''), card: next || null}); }  // a live call
  d.press = function (yes) {
    if (!r.isConnected || ok.disabled || mailDirty) return false;
    (yes ? ok : no).click(); return true;
  };
  function confirm(ack) {
    if (mailDirty) { restageEdits(); return; }
    ok.disabled = no.disabled = true; if (warn) warn.remove();
    S.chatBusy = true; updateEnergy();
    fetch('/api/approvals/confirm', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({token_id: d.token_id, signature: d.signature, action_type: d.action_type,
                            target: d.target, arguments: d.arguments, diff_acknowledged: !!ack})
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) { return {status: res.status, body: body}; });
    }).then(function (res) {
      S.chatBusy = false; updateEnergy();
      if (res.status === 428) {  // approved too fast after another one: ask for a deliberate second click
        warn = el('div', 'warnline', 'You approved another action seconds ago. Read the action above, then confirm.');
        r.insertBefore(warn, row);
        ok.textContent = 'I checked it – approve'; ok.disabled = no.disabled = false;
        ok.onclick = function () { confirm(true); };
        told('approval', '', d);
        return;
      }
      if (res.status !== 200) { resolve('Not done: ' + ((res.body && res.body.detail) || ('HTTP ' + res.status)), 'danger'); told('failed'); return; }
      var result = res.body.result || {}, failed = result.ok === false;
      resolve(failed ? 'Finished with a problem' : ((isMail || isLesson) && result.message ? result.message : result.next_card ? 'Approved' : 'Approved and done'), failed ? 'notice' : 'ok',
        function (wrap) { showResult(wrap, result, (isMail || isLesson) && !failed); });
      if (result.next_card) add(approvalCard(result.next_card));
      told(failed ? 'failed' : 'finished', result.message, result.next_card);
      refreshHomeSoon();
    }).catch(function (e) { S.chatBusy = false; updateEnergy(); resolve('Network error: ' + e.message, 'danger'); told('failed'); });
  }
  ok.onclick = function () { confirm(false); };
  no.onclick = function () { ok.disabled = no.disabled = true; sayNo(d); resolve(isLesson ? 'Only this once. Nothing was saved.' : 'Nothing was done', 'quiet'); };
  return r;
}
function sayNo(d) {  // closed on the server too, and written in the approval history
  sendJSON('POST', '/api/approvals/decline', {token_id: d.token_id}).catch(function () {});
}
function showResult(wrap, r, skipMessage) {
  if (r.message && !skipMessage) wrap.appendChild(el('pre', 'plan', r.message));
  if (r.ics_base64 && r.filename) {
    var b = el('button', 'btn'); b.type = 'button'; b.appendChild(icon('calendar')); b.appendChild(document.createTextNode('Download ' + r.filename));
    b.onclick = function () { download(r.filename, r.ics_base64, 'text/calendar'); };
    wrap.appendChild(b);
    download(r.filename, r.ics_base64, 'text/calendar');
  }
  if (r.pdf_base64 && r.filename) {
    var pb = el('button', 'btn'); pb.type = 'button'; pb.appendChild(icon('file-text')); pb.appendChild(document.createTextNode('Download ' + r.filename));
    pb.onclick = function () { download(r.filename, r.pdf_base64, 'application/pdf'); };
    wrap.appendChild(pb);
    download(r.filename, r.pdf_base64, 'application/pdf');  // the copy exists only in this page: it is not stored
  }
  if (r.draft) {
    wrap.appendChild(el('div', 'draft', r.draft));
    var cp = el('button', 'btn'); cp.type = 'button'; cp.appendChild(icon('copy')); cp.appendChild(document.createTextNode('Copy draft'));
    cp.onclick = function () {
      if (navigator.clipboard) navigator.clipboard.writeText(r.draft).then(function () { cp.lastChild.textContent = 'Copied'; });
    };
    wrap.appendChild(cp);
    wrap.appendChild(el('div', 'muted small', 'Not sent. Paste it into Outlook yourself.'));
  }
}
function handle(ev, st) {
  switch (ev.type) {
    case 'STEP_STARTED':
      if (st.liveSteps && ev.stepName && ev.stepName.indexOf('step_') === 0) {
        var sl = el('div', 'muted small', 'Running ' + ev.stepName.replace(/_/g, ' ') + '…');
        sl.dataset.step = ev.stepName;
        st.liveSteps.appendChild(sl);
        log.scrollTop = log.scrollHeight;
      }
      break;
    case 'STEP_FINISHED':
      if (st.liveSteps && ev.stepName) {
        var doneEl = st.liveSteps.querySelector('[data-step="' + String(ev.stepName).replace(/"/g, '') + '"]');
        if (doneEl) doneEl.textContent = 'Done: ' + ev.stepName.replace(/_/g, ' ');
      }
      break;
    case 'TEXT_MESSAGE_START': st.text[ev.messageId] = add(el('div', 'msg-bot seq', '')); st.text[ev.messageId]._raw = ''; break;
    case 'TEXT_MESSAGE_CONTENT':
      var tn = st.text[ev.messageId]; if (!tn) break;
      tn._raw += ev.delta; st.lastReply = tn._raw; if (st.ended) st.ended.reply = tn._raw; rich(tn, tn._raw); log.scrollTop = log.scrollHeight; break;
    case 'TOOL_CALL_START': st.tools[ev.toolCallId] = {name: ev.toolCallName, args: '', parentId: ev.parentMessageId}; break;
    case 'TOOL_CALL_ARGS': if (st.tools[ev.toolCallId]) st.tools[ev.toolCallId].args += ev.delta; break;
    case 'TOOL_CALL_END':
      var t = st.tools[ev.toolCallId]; if (!t) break;
      var data = {}; try { data = JSON.parse(t.args || '{}'); } catch (e) { data = {raw: t.args}; }
      if (st.ended) st.ended.outcome = data.token_id && data.signature ? 'approval' : t.name === 'render_t3_blocked_card' || t.name === 'render_signin_card' ? 'yours' : st.ended.outcome;
      if (st.ended && data.token_id && data.signature) (st.ended.cards = st.ended.cards || []).push(data);
      if (st.ended && (t.name === 'render_finance_card' || data.action === 'health' || data.private)) st.ended.private = true;
      var node = (RENDER[t.name] || function (dd) { return genericCard(t.name, dd); })(data);
      if (node) {
        if ((t.name === 'render_t3_blocked_card' || t.name === 'render_signin_card') && t.parentId && st.text[t.parentId]) {
          st.text[t.parentId].remove();  // avoid showing the same card message twice
        }
        add(node);
      }
      updateWarm();
      break;
    case 'RUN_FINISHED':
      if (st && st.lastReply) {
        S.chatHistory.push({id: 'a_' + Math.random().toString(36).slice(2, 10), role: 'assistant', content: String(st.lastReply).slice(0, 500)});
        if (S.chatHistory.length > 6) S.chatHistory = S.chatHistory.slice(-6);
      }
      break;
    case 'RUN_ERROR': if (st.ended) st.ended.outcome = 'failed'; add(el('div', 'msg-err', 'Error: ' + (ev.message || 'unknown'))); break;
  }
}
var modelNoted = false, modelChecked = 0;
function modelNote() {  // once per offline spell: say plainly that answers use keywords until the model runs
  if (Date.now() - modelChecked < 20000) return;
  modelChecked = Date.now();
  getJSON('/api/model-server').then(function (d) {
    if ((d.up || d.loading) && !d.crashed) { modelNoted = false; return; }
    if (modelNoted) return;
    modelNoted = true;
    // plain words: the student does not need to know what a "local model" is, only that answers are simpler for now
    var n = el('div', 'msg-bot notice-note seq', d.crashed ? ('The AI helper stopped' + (d.crash_reason ? ' (' + d.crash_reason + ')' : '') + '. Until it runs again I understand you by keywords only, so short questions work best.') : d.turned_off || !d.on_demand ? 'The AI is turned off, so I understand you by keywords only. Short questions like \u201cwhat\u2019s due this week\u201d still work.' : 'The AI could not start just now, so I understood you by keywords only. A game or another program may be using the graphics card. I try again with your next message.');
    if (d.crashed && d.can_restart) {
      var r = btn('Restart the model', 'primary');
      r.onclick = function () { r.disabled = true; sendJSON('POST', '/api/model-server/restart', {}).then(function (x) { n.appendChild(el('div', 'muted small', x.message || '')); modelNoted = false; }); };
      n.appendChild(r);
    } else if (d.crashed || d.turned_off || !d.on_demand) { var b = btn(d.crashed ? 'Open Settings' : 'Turn it on in Settings'); b.onclick = function () { openSettingsSection('AI'); }; n.appendChild(b); }
    add(n);
  }).catch(function () {});
}
var activeRunId = null, lastEscMs = 0;
function stopActiveRun(runId, label) {
  if (!runId) return;
  fetch('/api/agent-loop/stop', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({run_id: runId})
  }).catch(function () {});
  if (label) add(el('div', 'msg-bot notice-note seq', label));
}
document.addEventListener('keydown', function (e) {
  if (e.key !== 'Escape' || !activeRunId) return;
  var now = Date.now();
  if (now - lastEscMs <= 600) {
    var rid = activeRunId;
    lastEscMs = 0;
    stopActiveRun(rid, 'Stopped (Esc \u00d7 2).');
  } else {
    lastEscMs = now;
  }
});
function typingEl() { var t = el('div', 'typing seq'); t.setAttribute('aria-label', 'Working'); for (var i = 0; i < 3; i++) t.appendChild(el('i')); return t; }
/* One question to the AI: every event of its answer goes to onEvent. Used by the chat and by hold-to-talk (17g_voice.js). */
function streamChat(thread, runId, messages, onEvent) {
  return fetch('/api/ag-ui', {
    method: 'POST', headers: {'Content-Type': 'application/json', 'Accept': 'text/event-stream'},
    body: JSON.stringify({threadId: thread, runId: runId, state: {}, tools: [], context: [], forwardedProps: {}, messages: messages})
  }).then(function (r) {
    if (!r.ok || !r.body) throw new Error('HTTP ' + r.status);
    var reader = r.body.getReader(), dec = new TextDecoder(), buf = '';
    function pump() {
      return reader.read().then(function (res) {
        if (res.done) return;
        buf += dec.decode(res.value, {stream: true});
        var parts = buf.split('\n\n'); buf = parts.pop();
        parts.forEach(function (block) {
          var data = block.split('\n').filter(function (l) { return l.indexOf('data:') === 0; })
                          .map(function (l) { return l.slice(5).trim(); }).join('\n');
          if (!data) return;
          try { onEvent(JSON.parse(data)); } catch (e) { /* skip a malformed frame */ }
        });
        return pump();
      });
    }
    return pump();
  });
}
/* Resolves with how it went: {outcome, reply}. */
function ask(text) {
  text = (text || '').trim(); if (!text) return Promise.resolve(null);
  if (voiceJob) {  // one job at a time: a spoken job finishes first
    sendBtn.disabled = true;
    return new Promise(function (go) { var t = setInterval(function () { if (!voiceJob) { clearInterval(t); go(ask(text)); } }, 400); });
  }
  var ended = {outcome: 'finished', reply: ''};
  $$('.choices', log).forEach(function (x) { x.remove(); });  // they were for this message only
  add(el('div', 'msg-user seq', text));
  input.value = ''; sendBtn.disabled = true;
  var thinking = add(typingEl());
  S.chatBusy = true; updateEnergy();
  var runId = 'run_' + Math.random().toString(36).slice(2, 10);
  activeRunId = runId;
  var liveWrap = el('div', 'msg-bot seq');
  var liveSteps = el('div', '');
  var stopBtn = btn('Stop', 'small');
  stopBtn.onclick = function () {
    stopBtn.disabled = true;
    stopBtn.textContent = 'Stopping…';
    stopActiveRun(runId, '');
  };
  liveWrap.appendChild(liveSteps);
  liveWrap.appendChild(stopBtn);
  var liveShown = false;
  S.chatHistory.push({id: 'u_' + runId, role: 'user', content: text.slice(0, 500)});
  if (S.chatHistory.length > 6) S.chatHistory = S.chatHistory.slice(-6);
  var st = {text: {}, tools: {}, liveSteps: liveSteps, ended: ended};
  return streamChat(threadId, runId, S.chatHistory.slice(-6), function (parsedEv) {
    thinking.remove();
    if (!liveShown && parsedEv.type === 'STEP_STARTED' && parsedEv.stepName && parsedEv.stepName.indexOf('step_') === 0) {
      add(liveWrap); liveShown = true;
    }
    handle(parsedEv, st);
  }).catch(function (e) {
    ended.outcome = 'failed'; thinking.remove(); add(el('div', 'msg-err', 'Could not reach the local workspace: ' + e.message));
  }).then(function () { if (activeRunId === runId) activeRunId = null; if (thinking.parentNode) thinking.remove(); if (liveWrap.parentNode) liveWrap.remove(); S.chatBusy = false; updateEnergy(); sendBtn.disabled = false; input.focus({preventScroll: true}); updateWarm(); loadUserKind(); modelNote(); return ended; });
}
form.addEventListener('submit', function (e) { e.preventDefault(); if (input.value.trim()) openAsk(input.value); });
log.addEventListener('click', function (e) {
  var c = e.target.closest('.chip[data-ask], .chip[data-fill]'); if (!c) return;
  if (c.dataset.fill) { input.value = c.dataset.fill; input.focus(); } else ask(c.dataset.ask);
});

