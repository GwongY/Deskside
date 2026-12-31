/* ---------------------------------------------------------------- the setup guide (docs/FIRST_START_SPEC.md)
   Opens by itself once, when nothing is connected; "Open the setup guide" in Settings brings it back. Every step can
   be skipped. Site names and server messages go through textContent only. */
function gb(n) { return (n / 1e9).toFixed(1) + ' GB'; }
/* The one-button AI download, used by the guide and by Settings. */
function aiSetupBox(host, opts) {
  opts = opts || {};
  var what = opts.what || 'main', q = '?what=' + what, timer = null, last = null;
  var text = el('p'), bar = el('div', 'dl-bar'), fill = el('b'), small = el('div', 'muted small'), btns = el('div', 'pd-btns');
  var go = btn('Set up the AI', 'primary'), hold = btn('Pause'), msg = el('div', 'pl-msg');
  bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', 'Download'); bar.setAttribute('aria-valuemin', '0'); bar.setAttribute('aria-valuemax', '100');
  msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  bar.appendChild(fill); btns.appendChild(go); btns.appendChild(hold);
  [text, bar, small, btns, msg].forEach(function (n) { host.appendChild(n); });
  function render() {
    clearTimeout(timer);
    if (!host.isConnected) return;
    getJSON('/api/ai-setup' + q).then(function (d) {
      var pct = d.total_bytes ? Math.floor(100 * d.done_bytes / d.total_bytes) : 0, now = Date.now(), rate = '';
      if (d.running && d.phase === 'downloading' && last && d.done_bytes > last.b) {
        var left = (d.total_bytes - d.done_bytes) / ((d.done_bytes - last.b) / (now - last.t)) / 60000;
        rate = left < 1 ? ', less than a minute left' : ', about ' + plural(Math.ceil(left), 'minute', 'minutes') + ' left';
      }
      if (!last || !d.running || now - last.t > 15000) last = {b: d.done_bytes, t: now};
      bar.hidden = !d.running && !d.can_resume; fill.style.width = pct + '%'; bar.setAttribute('aria-valuenow', String(pct));
      go.hidden = d.running || d.installed || !d.supported || d.busy; go.disabled = false; hold.hidden = !d.running || d.phase === 'starting'; hold.disabled = false;
      var externalUp = !d.installed && !d.running && !d.can_resume && d.server_up && what === 'main';
      go.className = externalUp ? 'btn' : 'btn primary';
      go.textContent = d.can_resume ? 'Continue' : externalUp ? ('Download anyway (' + gb(d.total_bytes) + ')') : (opts.label || 'Set up the AI');
      if (d.installed) { text.textContent = opts.doneText || 'The AI is set up. It loads by itself when you chat or when mail waits.'; small.textContent = ''; }
      else if (externalUp) {
        text.textContent = typeof tr === 'function' ? tr('An AI is already running on this PC, so there is nothing to do here. Press Next.') : 'An AI is already running on this PC, so there is nothing to do here. Press Next.';
        small.textContent = 'Only if you want this app to have its own copy:';
      }
      else if (!d.supported) { text.textContent = typeof tr === 'function' ? tr('The one-button setup works on Windows and on Macs with an Apple chip.') : 'The one-button setup works on Windows and on Macs with an Apple chip.'; small.textContent = ''; }
      else if (d.running) {
        text.textContent = d.phase === 'checking' ? 'Checking ' + d.now + '...' : d.phase === 'unpacking' ? 'Unpacking ' + d.now + '...'
          : d.phase === 'starting' ? 'Starting the AI...' : 'Downloading ' + (d.now || '') + ': ' + pct + '%' + rate + '.';
        small.textContent = gb(d.done_bytes) + ' of ' + gb(d.total_bytes) + '. You can go on with the next step; keep this app open.';
      } else {
        text.textContent = d.can_resume ? 'Paused at ' + pct + '%. What is downloaded is kept.' : (opts.intro || 'One download of ' + gb(d.total_bytes) + ' sets up everything. You only do this once.');
        small.textContent = what === 'main' ? ({cuda: 'For your NVIDIA graphics card. ', metal: 'For your Mac. '}[d.engine] || 'This PC has no up-to-date NVIDIA card I can use, so the AI may answer slowly. ') + 'It comes from Hugging Face and GitHub, and each file is checked before it is used.'
          : gb(d.total_bytes) + ' from Hugging Face, checked before it is used.';
      }
      if (d.busy) small.textContent = 'Another download is running first.';
      if (d.error) msg.textContent = d.error;
      if (d.running || d.busy) timer = setTimeout(render, 1500);
      if (opts.onChange) opts.onChange(d);
    }).catch(function () { text.textContent = 'Could not read the setup state.'; timer = setTimeout(render, 5000); });
  }
  go.onclick = function () {
    go.disabled = true; msg.textContent = ''; last = null;
    sendJSON('POST', '/api/ai-setup/start', {what: what}).then(function (x) { if (!x.httpOk) msg.textContent = x.message || ''; render(); });
  };
  hold.onclick = function () { hold.disabled = true; sendJSON('POST', '/api/ai-setup/pause', {}).then(function (x) { msg.textContent = x.message || ''; setTimeout(render, 600); }); };
  render();
}

/* "Who are you?": asked once in the guide for a new user; after that it is changed by telling the AI ("I'm not a student").
   Someone who is not a student does not see the school parts. Nothing is deleted. */
var KINDS = [['student', 'Student'], ['working', 'Working'], ['family', 'Parent or family'], ['retired', 'Retired'], ['other', 'Something else']];
function applyUserKind(kind, showStudyTools) {
  var nextKind = kind === undefined ? S.userKind : (kind || null);
  var nextStudy = typeof showStudyTools === 'boolean' ? showStudyTools : (!nextKind || nextKind === 'student');
  if (S.userKind === nextKind && S.showStudyTools === nextStudy) return;
  var was = isStudent(); S.userKind = nextKind; S.showStudyTools = nextStudy;
  var hello = $('chat-hello');
  if (hello) {
    var hTitle = word('Hi! Ask me about your classes and deadlines.', 'Hi! Ask me what is coming up, or ask me to remind you.');
    hello.querySelector('.hello-title').textContent = typeof tr === 'function' ? tr(hTitle) : hTitle;
    var chips = hello.querySelector('.chips'); clear(chips);
    [word("What's due this week?", "What's on this week?"), word('Make me a study plan', 'Remind me to...'), 'What can you do?'].forEach(function (t) {
      var c = el('button', 'chip', t); c.type = 'button';
      if (t === 'Remind me to...') c.dataset.fill = 'Remind me to '; else c.dataset.ask = t;
      chips.appendChild(c);
    });
  }
  $('collect-now').title = word('Reads new mail and your school sites now', 'Reads new mail and your websites now');
  if (was === isStudent() && S.view !== 'settings') return;
  if (S.view === 'home') loadHome();
  if (S.view === 'schedule') loadSchedule();
  if (S.view === 'vault') loadVault();
  if (S.view === 'settings') loadSettings();
}
function loadUserKind() { getJSON('/api/about-you').then(function (d) { applyUserKind(d.user_kind, d.show_study_tools); }).catch(function () {}); }
function kindButtons(host, done, onPick) {
  var row = el('div', 'who'), msg = el('div', 'pl-msg'); msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  row.setAttribute('role', 'group'); row.setAttribute('aria-label', 'Who are you?');
  var btns = [];
  KINDS.forEach(function (k) {
    var b = btn(k[1], S.userKind === k[0] ? 'primary' : ''); b.setAttribute('aria-pressed', String(S.userKind === k[0]));
    btns.push([k[0], b]);
    b.onclick = function () {
      sendJSON('POST', '/api/about-you', {user_kind: k[0]}).then(function (x) {
        if (!x.httpOk) { msg.textContent = x.message || 'Not saved.'; return; }
        applyUserKind(x.user_kind, x.show_study_tools);
        btns.forEach(function (pair) { pair[1].className = pair[0] === k[0] ? 'btn primary' : 'btn'; pair[1].setAttribute('aria-pressed', String(pair[0] === k[0])); });
        if (onPick) onPick(x);
        if (done) done();
      }).catch(function () { msg.textContent = 'Not saved. Try again.'; });
    };
    row.appendChild(b);
  });
  host.appendChild(row); host.appendChild(msg);
}
var Guide = (function () {
  var STEPS = [['Welcome', welcome], ['Who are you?', who], ['Your assistant', assistant], ['The AI', ai], ['What you can do', tour], ['Your websites', school], ['First check', check], ['Reminders', reminders]];
  var wrap = null, body, foot, dots, at = 0, back = null;
  function open(step) {
    if (wrap) { show(step || 0); return; }
    back = document.activeElement;
    wrap = el('div', 'guide-back'); var card = el('section', 'guide glass strong');
    card.setAttribute('role', 'dialog'); card.setAttribute('aria-modal', 'true'); card.setAttribute('aria-label', 'Setup guide');
    dots = el('div', 'muted small'); body = el('div', 'guide-body'); foot = el('div', 'guide-foot');
    var inner = el('div', 'scroll-in scroll'); inner.appendChild(dots); inner.appendChild(body); inner.appendChild(foot);
    card.appendChild(inner); wrap.appendChild(card); document.body.appendChild(wrap);
    document.querySelector('.app').inert = true;
    show(step || 0);
  }
  function close() {
    if (!wrap) return;
    wrap.remove(); wrap = null; document.querySelector('.app').inert = false;
    if (back && back.focus) back.focus();
    sendJSON('POST', '/api/first-start/done', {}); loadHome(); if (S.view === 'settings') loadSettings();
  }
  function show(i) {
    at = i; clear(body); clear(foot);
    dots.textContent = typeof tr === 'function' ? tr('Step ' + (i + 1) + ' of ' + STEPS.length) : ('Step ' + (i + 1) + ' of ' + STEPS.length);
    var h = el('h2'); h.tabIndex = -1; body.appendChild(h);
    var next = btn(i === STEPS.length - 1 ? 'Finish' : 'Next', 'primary'), prev = btn('Back'), later = btn('Set up later');
    next.onclick = function () { if (at === STEPS.length - 1) close(); else show(at + 1); };
    prev.onclick = function () { show(at - 1); }; later.onclick = close; prev.hidden = i === 0; later.hidden = i === STEPS.length - 1;
    foot.appendChild(later); foot.appendChild(prev); foot.appendChild(next);
    STEPS[i][1](body, h, next); h.focus();
  }
  addEventListener('keydown', function (e) { if (e.key === 'Escape' && wrap) close(); });
  function para(host, t, cls) { var p = el('p', cls || null, t); host.appendChild(p); return p; }

  function welcome(host, h, next) {
    h.textContent = typeof tr === 'function' ? tr('Never miss a deadline') : 'Never miss a deadline';
    var mine = S.userKind === 'student';  // not asked yet: no school words
    para(host, mine ? 'I read your school email and course sites, find what is due and when, and show it in one place.'
      : 'I read your email and the websites you choose, find what is due and when, and show it in one place.');
    para(host, 'Your mail is read on this PC only. The AI runs here too, so nothing you receive is sent to a cloud AI.');
    para(host, t('Setting up takes three things: the AI, your ' + (mine ? 'school sign-in' : 'email sign-in') + ', and a first check. You can skip any of them.'));
    var langWrap = el('div', 'who'); langWrap.id = 'guide-lang';
    langWrap.setAttribute('role', 'group'); langWrap.setAttribute('aria-label', 'Language / 語言');
    [['en', 'English'], ['zh-HK', '繁體中文']].forEach(function (opt) {
      var curLang = typeof uiLang !== 'undefined' ? uiLang : 'en';
      var b = btn(opt[1], curLang === opt[0] ? 'primary' : '');
      b.setAttribute('aria-pressed', String(curLang === opt[0]));
      b.onclick = function () {
        if (typeof setUiLang === 'function') setUiLang(opt[0]);
        if (wrap) show(0);
      };
      langWrap.appendChild(b);
    });
    host.appendChild(langWrap);
    next.textContent = typeof tr === 'function' ? tr('Start') : 'Start';
  }
  function who(host, h) {
    h.textContent = typeof tr === 'function' ? tr('Who are you?') : 'Who are you?';
    para(host, t('Pick one. It only changes what I show you, and you can change it later: just tell the AI, for example "I am retired now".'));
    var stRow = el('label', 'guide-tick'), stBox = el('input'), stTxt = el('span', null, 'Show study tools (courses, timetable, grades)');
    stBox.type = 'checkbox'; stBox.id = 'guide-study-tools'; stBox.checked = isStudent();
    stRow.appendChild(stBox); stRow.appendChild(document.createTextNode(' ')); stRow.appendChild(stTxt);
    stBox.onchange = function () {
      sendJSON('POST', '/api/about-you', {show_study_tools: stBox.checked}).then(function (x) {
        if (x.httpOk !== false) applyUserKind(x.user_kind, x.show_study_tools);
      }).catch(function () {});
    };
    kindButtons(host, null, function (x) { stBox.checked = Boolean(x.show_study_tools); });
    host.appendChild(stRow);
    para(host, 'Studying and working at the same time? Pick Working and tick Show study tools.', 'muted small');
  }
  function assistant(host, h) {
    var t = typeof tr === 'function' ? tr : function (s) { return s; };
    h.textContent = t('Your assistant');
    para(host, t('Give your AI a name and pick how it talks. You can skip this or change it later in Settings, Assistant.'));
    var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
    var nameLab = el('label', null, t('Name')), nameIn = el('input', 'field'); nameIn.maxLength = 60;
    var charLab = el('label', null, t('Character')), charIn = el('textarea', 'field'); charIn.rows = 3; charIn.maxLength = 400;
    var saveBtn = btn(t('Save'), 'primary'), row = el('div', 'pd-btns'); row.appendChild(saveBtn);
    [nameLab, nameIn, charLab, charIn, row, status].forEach(function (n) { host.appendChild(n); });
    getJSON('/api/about-ai').then(function (d) {
      if (!host.isConnected || !d || !d.parts) return;
      nameIn.value = d.parts.ai_name || '';
      charIn.value = d.parts.ai_character || '';
      if (d.longest && d.longest.ai_name) nameIn.maxLength = d.longest.ai_name;
      if (d.longest && d.longest.ai_character) charIn.maxLength = d.longest.ai_character;
    }).catch(function () {});
    saveBtn.onclick = function () {
      saveBtn.disabled = true; status.textContent = t('Saving...');
      sendJSON('POST', '/api/about-ai', {part: 'ai_name', text: nameIn.value}).then(function (r1) {
        if (!r1.httpOk || r1.ok === false) throw new Error(r1.detail || r1.message || 'error');
        return sendJSON('POST', '/api/about-ai', {part: 'ai_character', text: charIn.value});
      }).then(function (r2) {
        saveBtn.disabled = false;
        if (!r2.httpOk || r2.ok === false) { status.textContent = t('Not saved. Try again.'); return; }
        status.textContent = t('Saved.');
      }).catch(function () { saveBtn.disabled = false; status.textContent = t('Not saved. Try again.'); });
    };
  }
  function ai(host, h, next) {
    h.textContent = typeof tr === 'function' ? tr('Set up the AI') : 'Set up the AI';
    para(host, typeof tr === 'function' ? tr('The AI is what reads your messages and answers your questions.') : 'The AI is what reads your messages and answers your questions.');
    aiSetupBox(host, {
      onChange: function (d) {
        if (d && (d.installed || d.server_up)) {
          next.textContent = typeof tr === 'function' ? tr('See how to use it') : 'See how to use it';
        }
      }
    });
  }
  function tour(host, h) {
    var t = typeof tr === 'function' ? tr : function (s) { return s; };
    h.textContent = t('What you can do');
    para(host, t('Once the AI is ready, here are the main ways to use Deskside. Everything stays on this PC unless you approve sharing or sending.'));
    var list = el('div', 'guide-cards');
    var items = [
      [
        'Ask & Chat',
        'Ask about deadlines, reminders, notes, or daily plans in English, 中文 or 廣東話. Attach a PDF form to fill in, or use the mic and call buttons to talk.',
        'Try: "What is due this week?" or "Remind me tomorrow at 9am"'
      ],
      [
        'Friends',
        'Open the Friends tab to connect with people you know. Set Share rules to decide which topics can be shared — private details always wait for your approval.',
        'Open Friends → Share rules to change this anytime.'
      ],
      [
        'AI group',
        'In a group chat on Friends, turn on Let the local AI speak so the AI can join normal chat using only recent group messages. It never shares private facts without a card you approve.',
        'Open Friends → create or open a group chat.'
      ],
      [
        'Computer & web help',
        'Ask Deskside to open an app, fill in a box, or check a website. Reading runs by itself; anything that sends or changes something pauses for your yes first. Payments, passwords, and deleting stay yours.',
        'Try: "Open Notepad and write..." or "Check my course page"'
      ],
      [
        'Scam check',
        'Press Is this a scam? on Home and paste an SMS, WhatsApp message, email, or screenshot. It checks on this PC only and does not save what you paste.',
        'Works with Ctrl+V screenshots too.'
      ]
    ];
    items.forEach(function (it) {
      var card = el('div', 'guide-card');
      card.appendChild(el('h3', null, t(it[0])));
      card.appendChild(el('p', null, t(it[1])));
      card.appendChild(el('p', 'guide-ex', t(it[2])));
      list.appendChild(card);
    });
    host.appendChild(list);
  }
  function school(host, h) {
    var mine = isStudent();
    h.textContent = typeof tr === 'function' ? tr(mine ? 'Connect your school' : 'Your websites') : (mine ? 'Connect your school' : 'Your websites');
    para(host, (mine ? 'Choose your university.' : 'This is optional. Add your email, or a website you check often.')
      + ' A separate Chrome window opens, and you sign in there yourself. I never see or type your password, and I only read.');
    var pick = el('select', 'field'); pick.setAttribute('aria-label', 'Your university');
    var extra = el('div'), oRow = el('label', 'guide-tick'), oBox = el('input'), go = btn('Connect', 'primary'), msg = el('div', 'pl-msg'), list = el('div');
    oBox.type = 'checkbox'; oBox.checked = mine; oRow.appendChild(oBox); oRow.appendChild(document.createTextNode(mine ? ' My school email (Outlook)' : ' My Outlook email'));
    msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
    var btns = el('div', 'pd-btns'); btns.appendChild(go);
    var url = el('input', 'field'), urlLabel = mine ? 'Address of your course site' : 'Address of a website you check often';
    url.type = mine ? 'url' : 'text'; url.placeholder = urlLabel; url.setAttribute('aria-label', urlLabel);
    if (!mine) { pick.hidden = true; extra.appendChild(url); }
    [pick, extra, oRow, btns, msg, list].forEach(function (n) { host.appendChild(n); });
    if (!mine) para(host, 'Use Gmail? Add it later in Settings, Mail account.', 'muted small');
    var presets = [], ticks = [], timer = null;
    getJSON('/api/sites').then(function (d) {
      presets = (d.presets || []).filter(function (p) { return p.kind !== 'outlook'; });
      pick.appendChild(new Option('Choose your university', ''));
      var seen = {}; presets.forEach(function (p) { if (!seen[p.university]) { seen[p.university] = 1; pick.appendChild(new Option(p.university, p.university)); } });
      pick.appendChild(new Option('Another school', 'other'));
      if ((d.sites || []).length) states();
    }).catch(function () { msg.textContent = 'Could not read the list of schools.'; });
    pick.onchange = function () {
      clear(extra); ticks = [];
      if (pick.value === 'other') { extra.appendChild(url); return; }
      presets.filter(function (p) { return p.university === pick.value; }).forEach(function (p, i) {
        var row = el('label', 'guide-tick'), c = el('input'); c.type = 'checkbox'; c.checked = i === 0;
        row.appendChild(c); row.appendChild(document.createTextNode(' ' + p.label)); extra.appendChild(row); ticks.push([c, p]);
      });
    };
    go.onclick = function () {
      var want = ticks.filter(function (t) { return t[0].checked; }).map(function (t) { return {preset: t[1].code}; });
      var typed = url.value.trim();
      if (!mine && typed) want.push({name: typed.replace(/^https?:\/\//i, '').replace(/^www\./i, '').split('/')[0].slice(0, 40), start_url: typed});
      if (mine && pick.value === 'other' && typed) want.push({name: 'Course site', start_url: typed});
      if (oBox.checked) want.push({preset: 'Outlook'});
      if (!want.length) { msg.textContent = mine ? 'Choose your university or tick Outlook first.' : 'Type a website address or tick Outlook first.'; return; }
      go.disabled = true; msg.textContent = 'Opening the sign-in window...';
      var had = {}, problem = '';
      getJSON('/api/sites').then(function (d) {
        (d.sites || []).forEach(function (s) { had[s.start_url] = s.name; });
        return want.reduce(function (p, w) {
          return p.then(function () {
            var known = presets.concat([]).filter(function (x) { return x.code === w.preset; })[0], isOutlook = w.preset === 'Outlook' && (d.sites || []).some(function (s) { return s.kind === 'outlook'; });
            if (isOutlook || (known && had[known.start_url])) return null;
            return sendJSON('POST', '/api/sites', w).then(function (x) { if (!x.httpOk) problem = x.message || 'One site could not be added.'; });
          });
        }, Promise.resolve());
      }).then(function () { return getJSON('/api/agent-chrome'); }).then(function (c) {
        return c.running ? {httpOk: true} : sendJSON('POST', '/api/agent-chrome/start', {});
      }).then(function (x) {
        if (!x.httpOk) { msg.textContent = x.message || 'Chrome did not open.'; go.disabled = false; return null; }
        return getJSON('/api/agent-chrome').then(function (c) {
          return (c.sites || []).filter(function (s) { return s.state === 'not_open'; }).reduce(function (p, s) {
            return p.then(function () { return sendJSON('POST', '/api/agent-chrome/open-site', {name: s.name}); });
          }, Promise.resolve());
        }).then(function () { go.disabled = false; msg.textContent = problem || 'Sign in to each tab in the Chrome window, then come back here.'; states(); });
      }).catch(function () { go.disabled = false; msg.textContent = 'That did not work. Try again.'; });
    };
    function states() {
      clearTimeout(timer);
      if (!list.isConnected) return;
      getJSON('/api/agent-chrome').then(function (d) {
        var W = {signed_in: ['Signed in', 'ok'], signing_in: ['Waiting for you to sign in', 'notice'], signed_out: ['Waiting for you to sign in', 'notice'], not_open: ['Not open', 'quiet']};
        clear(list);
        (d.sites || []).forEach(function (s) {
          var row = el('div', 'crow'), w = W[s.state] || ['Open', 'quiet'];
          row.appendChild(el('span', null, s.name)); row.appendChild(el('span', 'tag ' + w[1], w[0])); list.appendChild(row);
        });
        timer = setTimeout(states, 4000);
      }).catch(function () { timer = setTimeout(states, 8000); });
    }
  }
  function check(host, h) {
    h.textContent = typeof tr === 'function' ? tr('Your first check') : 'Your first check';
    var intro = para(host, 'I read your new messages and ' + word('course pages', 'websites') + ' now. The first time can take a few minutes.');
    var go = btn('Check now', 'primary'), btns = el('div', 'pd-btns'), msg = el('div', 'pl-msg'), out = el('div');
    msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
    btns.appendChild(go); host.appendChild(btns); host.appendChild(msg); host.appendChild(out);
    getJSON('/api/first-start').then(function (d) { if (!d.connected) { intro.textContent = 'Nothing is connected yet, so there is nothing to check. Go back one step, or do this later.'; go.hidden = true; } }).catch(function () {});
    getJSON('/api/ai-setup').then(function (d) { if (!d.installed && !d.server_up) para(host, 'The AI is not ready yet. I can collect your messages now and read them once it is.', 'muted small'); }).catch(function () {});
    function poll() {
      if (!out.isConnected) return;
      getJSON('/api/collect').then(function (d) {
        msg.textContent = d.message || ''; go.disabled = d.running;
        if (d.running) { setTimeout(poll, 2500); return; }
        getJSON('/api/home').then(function (x) {
          clear(out); var nd = x.next_deadline;
          if (nd) { out.appendChild(el('div', 'label', 'Your next deadline')); out.appendChild(el('h3', null, withCourse(nd.course, nd.title))); out.appendChild(el('div', 'muted', fmtWhen(nd.due_at))); }
          else out.appendChild(el('p', null, 'No upcoming deadline found yet. New ones appear on Home as they arrive.'));
        });
      }).catch(function () { go.disabled = false; });
    }
    go.onclick = function () {
      go.disabled = true; msg.textContent = 'Checking...';
      sendJSON('POST', '/api/collect', {}).then(function (x) { msg.textContent = x.message || ''; if (x.httpOk) poll(); else go.disabled = false; });
    };
  }
  function reminders(host, h) {
    h.textContent = typeof tr === 'function' ? tr('Reminders') : 'Reminders';
    para(host, 'While the app is open, Home always shows what is due next.');
    getJSON('/api/discord-bot').then(function (d) {
      if (!host.isConnected) return;
      if (d.autostart !== null) loadBackground(host);
    }).catch(function () {});
  }
  return {open: open};
})();
