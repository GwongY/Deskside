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
      go.textContent = d.can_resume ? 'Continue' : externalUp ? ('Download managed copy (' + gb(d.total_bytes) + ')') : (opts.label || 'Set up the AI');
      if (d.installed) { text.textContent = opts.doneText || 'The AI is set up. It loads by itself when you chat or when mail waits.'; small.textContent = ''; }
      else if (externalUp) {
        text.textContent = 'An AI model is already running on this PC, so you can skip this step and use it right away.';
        small.textContent = 'Want this app to manage its own copy instead? You can download ' + gb(d.total_bytes) + ' below.';
      }
      else if (!d.supported) { text.textContent = 'The one-button setup works on Windows and on Macs with an Apple chip.'; small.textContent = ''; }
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

var Guide = (function () {
  var STEPS = [['Welcome', welcome], ['The AI', ai], ['Your school', school], ['First check', check], ['Reminders', reminders]];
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
    dots.textContent = 'Step ' + (i + 1) + ' of ' + STEPS.length;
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
    h.textContent = 'Never miss a deadline';
    para(host, 'I read your school email and course sites, find what is due and when, and show it in one place.');
    para(host, 'Your mail is read on this PC only. The AI runs here too, so nothing you receive is sent to a cloud AI.');
    para(host, 'Setting up takes three things: the AI, your school sign-in, and a first check. You can skip any of them.');
    next.textContent = 'Start';
  }
  function ai(host, h) {
    h.textContent = 'Set up the AI';
    para(host, 'The AI is what reads your messages and answers your questions.');
    aiSetupBox(host);
  }
  function school(host, h) {
    h.textContent = 'Connect your school';
    para(host, 'Choose your university. A separate Chrome window opens, and you sign in there yourself. I never see or type your password, and I only read.');
    var pick = el('select', 'field'); pick.setAttribute('aria-label', 'Your university');
    var extra = el('div'), oRow = el('label', 'guide-tick'), oBox = el('input'), go = btn('Connect', 'primary'), msg = el('div', 'pl-msg'), list = el('div');
    oBox.type = 'checkbox'; oBox.checked = true; oRow.appendChild(oBox); oRow.appendChild(document.createTextNode(' My school email (Outlook)'));
    msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
    var btns = el('div', 'pd-btns'); btns.appendChild(go);
    [pick, extra, oRow, btns, msg, list].forEach(function (n) { host.appendChild(n); });
    var url = el('input', 'field'); url.type = 'url'; url.placeholder = 'Address of your course site'; url.setAttribute('aria-label', 'Address of your course site');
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
      if (pick.value === 'other' && url.value.trim()) want.push({name: 'Course site', start_url: url.value.trim()});
      if (oBox.checked) want.push({preset: 'Outlook'});
      if (!want.length) { msg.textContent = 'Choose your university or tick Outlook first.'; return; }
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
    h.textContent = 'Your first check';
    var intro = para(host, 'I read your new messages and course pages now. The first time can take a few minutes.');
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
    h.textContent = 'Reminders';
    para(host, 'While the app is open, Home always shows what is due next.');
    getJSON('/api/discord-bot').then(function (d) {
      if (!host.isConnected) return;
      if ((d.token || {}).set || (d.token || {}).saved || d.can_start) loadBackground(host);
      else para(host, 'Reminders while the app is closed are sent through Discord, which needs its own setup. You can add it later: Settings, Show advanced settings, Discord bot.');
    }).catch(function () {});
  }
  return {open: open};
})();
