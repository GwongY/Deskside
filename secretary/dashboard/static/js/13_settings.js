/* Settings is long: a row of jump links to every section (Bosco's test: the vault buttons sat far down the page). */
function settingsNav(host) {
  var old = host.querySelector('.sec-nav'); if (old) old.remove();
  var secs = Array.prototype.slice.call(host.querySelectorAll('.sec'));
  if (secs.length < 4) return;
  var nav = el('nav', 'sec-nav'); nav.setAttribute('aria-label', 'Jump to a Settings section');
  // grouped so the bar reads in a glance: what to set up first, then your sites and mail, Discord, then data
  var GROUPS = [['Set up', ['Setup checklist', 'Model', 'Agent Chrome', 'Mail account', 'Email sending and notes folder', 'Lecture transcripts', 'Recording transcripts']],
                [word('School', 'Websites'), ['Sites', 'Grades', 'Portal test pages']],
                ['Mail', ['Newsletters and promo senders', 'Skipped mail \u2014 was this right?', 'What I\u2019ve learned', 'Mail sorting expert']],
                ['Discord', ['Discord bot', 'Discord detail', 'Who can talk to your bot']],
                ['Your data', ['Privacy', 'Personal details', 'Memory', 'My data', 'Account vaults']]];
  var groups = {}, order = [];
  function group(name) {
    if (!groups[name]) { var g = el('div', 'grp'); g.appendChild(el('span', 'grp-label', name)); groups[name] = g; order.push(name); }
    return groups[name];
  }
  GROUPS.forEach(function (g) { group(g[0]); });
  secs.forEach(function (sx, i) {
    var h = sx.querySelector('h2'); if (!h) return;
    if (!sx.id) sx.id = 'set-sec-' + i;
    var name = h.textContent, home = 'More';
    GROUPS.forEach(function (g) { if (g[1].indexOf(name) >= 0) home = g[0]; });
    var b = el('button', null, name); b.type = 'button';
    b.onclick = function () { scrollToSettingsSection(sx, true); var f = sx.querySelector('button, input, select, a[href]'); if (f) f.focus({preventScroll: true}); };
    group(home).appendChild(b);
  });
  order.forEach(function (n) { if (groups[n].children.length > 1) nav.appendChild(groups[n]); });
  host.insertBefore(nav, host.firstChild);
  var oldTop = host.querySelector('.sec-top'); if (oldTop) oldTop.remove();
  var top = el('button', 'sec-top', 'Sections'); top.type = 'button'; top.hidden = true;
  top.setAttribute('aria-label', 'Back to the list of Settings sections');
  top.onclick = function () { scrollToSettingsSection(nav, true); var f = nav.querySelector('button'); if (f) f.focus({preventScroll: true}); };
  host.appendChild(top);
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(function (es) { es.forEach(function (e) { top.hidden = e.isIntersecting; }); }).observe(nav);
  }
}

function scrollToSettingsSection(secEl, smooth) {
  var sc = document.querySelector('#v-settings .page-in');
  if (!sc || !secEl) return;
  var y = sc.scrollTop + secEl.getBoundingClientRect().top - sc.getBoundingClientRect().top - 16;
  sc.scrollTo({top: Math.max(0, y), behavior: smooth ? 'smooth' : 'auto'});
}

function findSettingsSection(title) {
  var host = $('p-settings'), want = String(title || '').trim().toLowerCase(), hit = null;
  if (!host || !want) return null;
  Array.prototype.forEach.call(host.querySelectorAll('.sec h2'), function (h) {
    if (!hit && String(h.textContent || '').trim().toLowerCase() === want) hit = h.parentNode.parentNode;
  });
  return hit;
}

function jumpToPendingSettingsSection() {
  var title = S.pendingSettingsSection;
  if (!title) return;
  S.pendingSettingsSection = null;
  var token = S.settingsJumpToken || 0;
  var sc = document.querySelector('#v-settings .page-in'), host = $('p-settings');
  var hit = findSettingsSection(title);
  if (!hit && !settingsAdvancedOpen) {
    openAdvancedSettings();
    hit = findSettingsSection(title);
  }
  if (!hit || !sc || !host) return;
  scrollToSettingsSection(hit, false);
  var cancelled = false, ro = null, quietTimer = null, stopTimer = null;
  function done() {
    if (ro) { ro.disconnect(); ro = null; }
    clearTimeout(quietTimer); clearTimeout(stopTimer);
    sc.removeEventListener('wheel', cancel);
    sc.removeEventListener('touchstart', cancel);
    sc.removeEventListener('pointerdown', cancel);
  }
  function cancel() { cancelled = true; done(); }
  function settle() {
    done();
    if (!cancelled && (S.settingsJumpToken || 0) === token) {
      scrollToSettingsSection(hit, false);
      var f = hit.querySelector('button, input, select, a[href]') || hit.querySelector('h2');
      if (f && f.focus) f.focus({preventScroll: true});
    }
  }
  sc.addEventListener('wheel', cancel, {once: true, passive: true});
  sc.addEventListener('touchstart', cancel, {once: true, passive: true});
  sc.addEventListener('pointerdown', cancel, {once: true, passive: true});
  if ('ResizeObserver' in window) {
    ro = new ResizeObserver(function () {
      if (cancelled || (S.settingsJumpToken || 0) !== token) { done(); return; }
      scrollToSettingsSection(hit, false);
      clearTimeout(quietTimer);
      quietTimer = setTimeout(settle, 400);
    });
    ro.observe(host);
  }
  quietTimer = setTimeout(settle, 400);
  stopTimer = setTimeout(settle, 1500);
}

function openSettingsSection(title) {  // jump to one Settings section by its heading (survives async height shifts)
  S.pendingSettingsSection = title || '';
  S.settingsJumpToken = (S.settingsJumpToken || 0) + 1;
  if (S.view !== 'settings') {
    if (location.hash !== '#settings') location.hash = '#settings';  // hashchange invokes route() once
    else route();
  } else {
    jumpToPendingSettingsSection();
  }
}

function settingValues() { return getJSON('/api/setting-values').then(function (d) { return d.settings || {}; }); }
/* One path setting with Save: the change opens a card in Ask, nothing changes before it is approved. */
function settingPathRow(body, key, label, ph, phrase) {
  var holder = el('div'); body.appendChild(holder);
  settingValues().then(function (v) {
    var cur = v[key] || {}, f = fieldRow(holder, label, cur.raw === 'off' ? '' : cur.raw, ph), sv = btn('Save');
    sv.onclick = function () { var val = f.input.value.trim(); openAsk('set ' + phrase + ' to ' + (val || 'off')); };
    var b = el('div', 'pd-btns'); b.appendChild(sv); f.row.appendChild(b);
  }).catch(function () {});
}
function fieldRow(body, label, value, ph) {
  var r = el('div', 'pd-row'), i = el('input', 'field'); i.type = 'text'; i.value = value || ''; i.placeholder = ph || ''; i.setAttribute('aria-label', label);
  r.appendChild(el('label', null, label)); r.appendChild(i); body.appendChild(r); return {row: r, input: i};
}

/* The local model server: is it running, and Start or Stop it here (no command line). */
function loadModelServer(host) {
  var s = sec(host, 'Model', 'On this PC'), body = el('div'); s.appendChild(body);
  var line = el('div'), status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  var btns = el('div', 'pd-btns'), base = btn('Start (base model)', 'primary'), exp = btn(word('Start with campus experts', 'Start with trained helpers')), stop = btn('Stop'), chk = btn('Check again'), rst = btn('Restart', 'primary');
  rst.hidden = true;
  btns.appendChild(rst); btns.appendChild(base); btns.appendChild(exp); btns.appendChild(stop); btns.appendChild(chk);
  body.appendChild(line); body.appendChild(btns); body.appendChild(status);
  var files = el('div'); body.appendChild(files);
  var timer = null;
  function render() {
    getJSON('/api/model-server').then(function (d) {
      clear(line);
      var tg = el('span', 'tag ' + (d.crashed ? 'notice' : d.up ? 'ok' : d.loading ? 'notice' : 'quiet'), d.crashed ? 'Stopped' : d.up ? 'Running' : d.loading ? 'Starting' : 'Offline');
      var row = el('div', 'crow'); row.appendChild(el('span', null, d.message)); row.appendChild(tg); line.appendChild(row);
      if (d.adapters && d.adapters.length) line.appendChild(el('div', 'muted small', 'Expert files loaded: ' + d.adapters.map(function (a) { return a.id + ' = ' + a.file; }).join(', ') + '.'));
      base.disabled = !!d.up || !d.can_start_base; exp.disabled = !!d.up || !d.can_start_experts; stop.disabled = !d.started_here;
      rst.hidden = !d.crashed; rst.disabled = !d.can_restart;
      var need = !d.up && !d.can_start_base ? d.missing_base : (!d.up && !d.can_start_experts ? d.missing_experts : []);
      if (need && need.length && !d.up) line.appendChild(el('div', 'warnline', 'To start it here, set ' + need.join(', ') + ' below.'));
      if (!d.crashed && (d.loading || (d.started_here && !d.up))) { clearTimeout(timer); timer = setTimeout(render, 3000); }
    }).catch(function (e) { clear(line); loadError(line, e); });
  }
  function act(path, payload, b) {
    b.disabled = true; status.textContent = 'Working...';
    sendJSON('POST', path, payload).then(function (x) { status.textContent = x.message || ''; render(); });
  }
  base.onclick = function () { act('/api/model-server/start', {experts: false}, base); };
  exp.onclick = function () { act('/api/model-server/start', {experts: true}, exp); };
  stop.onclick = function () { act('/api/model-server/stop', {}, stop); };
  rst.onclick = function () { act('/api/model-server/restart', {}, rst); };
  chk.onclick = function () { status.textContent = ''; render(); };
  settingValues().then(function (v) {
    files.appendChild(el('div', 'muted small', 'Where the files are (full paths on this PC). Saving opens a card in Ask; nothing changes before you approve it.'));
    function one(key, label, ph, phrase) {
      var cur = v[key] || {}, f = fieldRow(files, label, cur.raw === 'off' ? '' : cur.raw, ph), sv = btn('Save');
      sv.onclick = function () { var val = f.input.value.trim(); openAsk('set ' + phrase + ' to ' + (val || 'off')); };
      var b = el('div', 'pd-btns'); b.appendChild(sv); f.row.appendChild(b);
    }
    one('llama_server_bin', 'Model server program', 'C:\\AI\\llama.cpp\\b13435\\llama-server.exe', 'model server program');
    one('llm_model_file', 'Model file', 'C:\\AI\\models\\Nanbeige4.3-3B-Q4_K_M.gguf', 'model file');
    one('llm_lora_files', 'Expert files, in order', 'deadline-lora.gguf, triage-lora.gguf (full paths)', 'expert files');
    files.appendChild(el('div', 'muted small', 'The model name the app asks for is ' + ((v.llm_model || {}).value || '-') + '; the server is started with that name. Which step uses which expert is set in Mail sorting expert below.'));
    // the screen-reading helper (vision model): used only when a page's text is not enough
    files.appendChild(el('h3', null, 'Screen-reading helper'));
    var vline = el('div'), vstatus = el('div', 'pl-msg'); vstatus.setAttribute('role', 'status'); vstatus.setAttribute('aria-live', 'polite');
    var vb = el('div', 'pd-btns'), vstart = btn('Start helper'), vstop = btn('Stop helper');
    vb.appendChild(vstart); vb.appendChild(vstop); files.appendChild(vline); files.appendChild(vb); files.appendChild(vstatus);
    var vtimer = null;
    function vrender() {
      getJSON('/api/vision-server').then(function (d) {
        clear(vline);
        var r = el('div', 'crow'); r.appendChild(el('span', null, d.message));
        r.appendChild(el('span', 'tag ' + (d.up ? 'ok' : d.loading ? 'notice' : 'quiet'), d.up ? 'Running' : d.loading ? 'Starting' : 'Off'));
        vline.appendChild(r);
        vstart.disabled = !!d.up || !d.can_start; vstop.disabled = !d.started_here;
        if (!d.up && !d.can_start) {
          var hmsg = !d.has_engine
            ? 'Not installed yet. Set up the main AI engine (llama-server) first, then press "Download the helper" below (or fill in the vision model paths).'
            : 'Not installed yet. Press "Download the helper" below (or fill in the vision model and projector .gguf paths) to enable Start helper.';
          vline.appendChild(el('div', 'muted small', hmsg));
        }
        if (d.loading || (d.started_here && !d.up)) { clearTimeout(vtimer); vtimer = setTimeout(vrender, 3000); }
      }).catch(function (e) { clear(vline); loadError(vline, e); });
    }
    vstart.onclick = function () { vstart.disabled = true; vstatus.textContent = 'Working...'; sendJSON('POST', '/api/vision-server/start', {}).then(function (x) { vstatus.textContent = x.message || ''; vrender(); }); };
    vstop.onclick = function () { vstop.disabled = true; vstatus.textContent = 'Working...'; sendJSON('POST', '/api/vision-server/stop', {}).then(function (x) { vstatus.textContent = x.message || ''; vrender(); }); };
    var vget = el('div'); vstatus.parentNode.insertBefore(vget, vstatus.nextSibling);
    aiSetupBox(vget, {what: 'vision', label: 'Download the helper', intro: 'Optional. It reads pages whose text cannot be read, such as pictures.', doneText: 'The helper is on this PC.'});
    one('vision_model_file', 'Vision model file', 'C:\\AI\\models\\fara1.5-4b\\Fara1.5-4B-Q4_K_M.gguf', 'vision model file');
    one('vision_mmproj_file', 'Vision projector file', 'C:\\AI\\models\\fara1.5-4b\\mmproj-Fara1.5-4B-f16.gguf', 'vision projector file');
    vrender();
    // optional helpers that run in their own model server on this PC
    files.appendChild(el('h3', null, 'Photo reading'));
    files.appendChild(el('div', 'muted small', 'Optional. Reads photos in your notes folder, such as a letter. It needs a text-reading model that you run on this PC. Leave it empty to turn it off.'));
    one('ocr_base_url', 'Photo-reading address', '127.0.0.1:8093/v1', 'photo-reading address');
    files.appendChild(el('h3', null, 'Planner model'));
    files.appendChild(el('div', 'muted small', 'Optional. The planner decides each step of a longer task. Leave both boxes empty to use the main model.'));
    one('llm_planner_model', 'Planner model name', 'same as the main model', 'planner model');
    one('llm_planner_base_url', 'Planner address', 'same as the main model', 'planner address');
    var pth = String((v.llm_planner_thinking || {}).raw || 'true').toLowerCase() !== 'false';
    var pr = el('div', 'crow'), pw = el('div', 'pd-btns'), pb = btn(pth ? 'Turn off' : 'Turn on');
    pr.appendChild(el('span', null, 'Think before each step: ' + (pth ? 'On. Slower, with better choices on harder tasks.' : 'Off. Faster, with weaker choices on harder tasks.')));
    pb.onclick = function () { openAsk('set planner thinking to ' + (pth ? 'off' : 'on')); };
    pw.appendChild(pb); pr.appendChild(pw); files.appendChild(pr);
  }).catch(function () {});
  render();
}

/* The Agent Chrome: open or not, why not, and which of your sites look signed in. */
function loadAgentChrome(host) {
  var s = sec(host, 'Agent Chrome', 'Port 9333'), body = el('div'); s.appendChild(body);
  var line = el('div'), sites = el('div'), status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  var btns = el('div', 'pd-btns'), start = btn('Start Agent Chrome', 'primary'), restart = btn('Close and restart'), chk = btn('Check again');
  btns.appendChild(start); btns.appendChild(restart); btns.appendChild(chk);
  body.appendChild(el('div', 'muted small', 'The separate Chrome the agent uses for ' + word('your school sites', 'your sites') + '. You sign in there yourself; the agent never types a password.'));
  body.appendChild(el('div', 'muted small', 'It has its own profile (the chrome-profile folder), so it does not share your everyday Chrome\u2019s saved passwords or sign-ins. Sign in once inside Agent Chrome; it remembers you there.'));
  body.appendChild(line); body.appendChild(btns); body.appendChild(status); body.appendChild(sites);
  settingPathRow(body, 'chrome_path', 'Chrome program (only if Chrome is not found)', 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', 'chrome program');
  /* Your school's Login button when your school sign-in is already open: pressed by the agent, or a card each time */
  var sso = el('div'); body.appendChild(sso);
  settingValues().then(function (v) {
    var on = String((v.polyu_sso_auto || {}).raw || 'true').toLowerCase() !== 'false';
    var r = el('div', 'crow');
    r.appendChild(el('span', null, word('Resume my school sign-in automatically: ', 'Resume my sign-in automatically: ') + (on ? 'On. When ' + word('a school page', 'one of your sites') + ' shows Login with no password or code box, I press it myself while reading.' : 'Off. I ask on a card before pressing Login.')));
    var b = btn(on ? 'Turn off' : 'Turn on'); b.onclick = function () { openAsk('set resume my school sign-in automatically to ' + (on ? 'off' : 'on')); };
    var bw = el('div', 'pd-btns'); bw.appendChild(b); r.appendChild(bw); sso.appendChild(r);
    sso.appendChild(el('div', 'muted small', 'A page that asks for your password or a code always stops; you sign in yourself. Each press is in the activity log.'));
  }).catch(function () {});
  var STATE = {signed_in: ['Signed in', 'ok'], signed_out: ['Needs you to sign in', 'notice'], signing_in: ['On the sign-in page', 'notice'], unknown: ['Can\u2019t tell yet', 'quiet'], not_open: ['Not open', 'quiet']};
  function render() {
    getJSON('/api/agent-chrome').then(function (d) {
      clear(line); clear(sites);
      var row = el('div', 'crow'); row.appendChild(el('span', null, d.message || ''));
      row.appendChild(el('span', 'tag ' + (d.running ? 'ok' : d.problem === 'profile_in_use' ? 'danger' : 'quiet'), d.running ? 'Connected' : 'Not connected'));
      line.appendChild(row);
      start.disabled = !!d.running || d.problem === 'no_chrome';
      restart.hidden = !(d.running || d.problem === 'profile_in_use');
      (d.sites || []).forEach(function (x) {
        var r = el('div', 'crow'), st = STATE[x.state] || STATE.not_open;
        var txt = x.name + ': ' + st[0] + (x.state === 'not_open' && x.last_status === 'signed_out' ? ' (the last read found it signed out)' : '');
        r.appendChild(el('span', null, txt));
        var bt = el('div', 'pd-btns');
        bt.appendChild(el('span', 'tag ' + st[1], st[0]));
        if (d.running && x.state !== 'signed_in') {
          var o = btn('Open to sign in'); o.onclick = function () { o.disabled = true; sendJSON('POST', '/api/agent-chrome/open-site', {name: x.name}).then(function (y) { status.textContent = y.message || ''; o.disabled = false; setTimeout(render, 1500); }); };
          bt.appendChild(o);
        }
        r.appendChild(bt); sites.appendChild(r);
      });
      if (d.running && (d.sites || []).length) sites.appendChild(el('div', 'muted small', 'Read from the open tabs (nothing is clicked): signed in means the page shows a way to sign out. After you sign in, press Check again.'));
    }).catch(function (e) { clear(line); loadError(line, e); });
  }
  start.onclick = function () {
    start.disabled = true; status.textContent = 'Starting Chrome and waiting for the agent connection...';
    sendJSON('POST', '/api/agent-chrome/start', {}).then(function (x) { status.textContent = x.message || ''; render(); });
  };
  restart.onclick = function () {
    confirmBox(body, {title: 'Close every Agent Chrome window?', lines: ['Your everyday Chrome is not touched.', 'Unsaved typing in Agent Chrome tabs is lost. Your sign-ins stay.'], label: 'Close and restart',
      onConfirm: function () { status.textContent = 'Restarting...'; return sendJSON('POST', '/api/agent-chrome/restart', {confirm: true}).then(function (x) { status.textContent = x.message || ''; render(); return x; }); }});
  };
  chk.onclick = function () { status.textContent = ''; render(); };
  render();
}

/* Email sending (default off) and the notes folder: shown with buttons; a card in Ask saves the change. */
/* The Gmail your school Outlook forwards to: address and app password, pasted here once (never in chat).
   The page shows the address and whether a password is saved, never the password. */
function loadOutlookWeb(host) {
  /* the first choice: Outlook on the web, read in Agent Chrome where the student signs in themselves */
  var box = el('div'), msg = el('div', 'pl-msg'); msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  box.appendChild(el('p', 'set-intro', 'Read your ' + word('school email', 'email') + ' straight from Outlook. It works with any school or work Outlook, and with outlook.com. I open Outlook in Agent Chrome, where you sign in yourself, and I only read: nothing is sent, deleted, moved or marked read.'));
  var state = el('div'), btns = el('div', 'pd-btns'); box.appendChild(state); box.appendChild(btns); box.appendChild(msg); host.appendChild(box);
  function render() {
    clear(btns);
    getJSON('/api/sites').then(function (d) {
      var mine = (d.sites || []).filter(function (x) { return x.kind === 'outlook'; })[0];
      if (!mine) {
        state.textContent = 'Outlook is not added yet.';
        var add = btn('Use Outlook', 'primary');
        add.onclick = function () {
          add.disabled = true; msg.textContent = 'Adding Outlook...';
          sendJSON('POST', '/api/sites', {preset: 'Outlook'}).then(function (x) { msg.textContent = (x.message || 'Outlook added.') + ' Now sign in once in Agent Chrome.'; render(); })
            .catch(function (e) { msg.textContent = 'Not added: ' + e.message; add.disabled = false; });
        };
        btns.appendChild(add);
        return;
      }
      state.textContent = mine.enabled ? (mine.last_status === 'signed_out' ? 'Outlook is added, but you need to sign in again in Agent Chrome.' : 'Outlook is added. I read it each time I check for updates.') : 'Outlook is added but turned off (Advanced settings, Sites).';
      var open = btn('Open Outlook to sign in');
      open.onclick = function () {
        open.disabled = true;
        sendJSON('POST', '/api/agent-chrome/open-site', {name: mine.name}).then(function (y) { msg.textContent = y.message || ''; open.disabled = false; })
          .catch(function (e) { msg.textContent = e.message; open.disabled = false; });
      };
      btns.appendChild(open);
    }).catch(function () { state.textContent = 'Could not read your sites.'; });
  }
  render();
}

function loadMailAccount(host) {
  var s = sec(host, 'Mail account'), body;
  loadOutlookWeb(s);
  body = moreBlock(s, 'Or read through Gmail forwarding', 'Hide Gmail forwarding', word('Only if you already forward your school mail to a Gmail.', 'If you use Gmail, or forward your mail to one.'));
  var line = el('div'), status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  body.appendChild(el('div', 'muted small', word('Your school email forwards a copy of each mail to a Gmail, and I read that Gmail.', 'I can read your Gmail.') + ' I only read: nothing is marked read, moved or deleted, except a mail you approve archiving on a card.'));
  /* first-time guide: how to get the app password, step by step (the Google page opens in this browser) */
  var guide = el('details'), sum = el('summary', null, 'How to set it up (5 steps)'); guide.appendChild(sum);
  var ol = el('ol'), guideLink = null;  /* its address comes from the app (this page holds no web address) */
  [[word('In your school Outlook: Settings, Mail, Forwarding: forward your mail to your Gmail and keep a copy.', 'Use the Gmail you already have. Mail in another inbox? Turn on forwarding to it there.')],
   ['In your Google Account, turn on 2-Step Verification (Security). Google only makes app passwords after that.'],
   ['Open Google\u2019s App passwords page: ', true, 'myaccount.google.com/apppasswords'],
   ['Name it Campus Secretary and press Create. Google shows 16 letters in four groups.'],
   ['Copy them into App password below, type your Gmail address, press Test connection, then Save and Confirm.']].forEach(function (st) {
    var li = el('li', null, st[0]);
    if (st[1]) { guideLink = el('a', null, st[2]); guideLink.target = '_blank'; guideLink.rel = 'noopener noreferrer'; li.appendChild(guideLink); }
    ol.appendChild(li);
  });
  guide.appendChild(ol); body.appendChild(guide);
  body.appendChild(line);
  var addr = fieldRow(body, 'Gmail address', '', 'you@gmail.com'); addr.input.type = 'email'; addr.input.autocomplete = 'off';
  var pw = fieldRow(body, 'App password', '', '16 letters from Google'); pw.input.type = 'password'; pw.input.autocomplete = 'off'; pw.input.spellcheck = false;
  var btns = el('div', 'pd-btns'), test = btn('Test connection'), save = btn('Save', 'primary'), remove = btn('Remove saved account');
  btns.appendChild(test); btns.appendChild(save); btns.appendChild(remove); body.appendChild(btns);
  var confirmRow = el('div', 'pd-btns'), confirmMsg = el('span', 'muted small'), yes = btn('Confirm', 'primary'), no = btn('Cancel');
  confirmRow.appendChild(confirmMsg); confirmRow.appendChild(yes); confirmRow.appendChild(no); confirmRow.hidden = true;
  body.appendChild(confirmRow); body.appendChild(status);
  /* more Gmail accounts (read the same way; each is sealed) */
  var moreHead = el('div', 'muted small', 'Read another Gmail too (for example a second forwarding address):');
  var moreList = el('div'), ma = fieldRow(body, 'Another Gmail', '', 'other@gmail.com'), mp = fieldRow(body, 'Its app password', '', '16 letters');
  ma.input.type = 'email'; ma.input.autocomplete = 'off'; mp.input.type = 'password'; mp.input.autocomplete = 'off';
  body.insertBefore(moreHead, ma.row); body.insertBefore(moreList, ma.row);
  var moreBtns = el('div', 'pd-btns'), mTest = btn('Test'), mAdd = btn('Add account'); moreBtns.appendChild(mTest); moreBtns.appendChild(mAdd); body.appendChild(moreBtns);
  mTest.onclick = function () {
    mTest.disabled = true; status.textContent = 'Signing in to Gmail (read-only)...';
    sendJSON('POST', '/api/mail-account/test', {address: ma.input.value.trim(), app_password: mp.input.value.trim()}).then(function (x) { mTest.disabled = false; status.textContent = x.message || ''; });
  };
  mAdd.onclick = function () {
    if (!ma.input.value.trim() || !mp.input.value.trim()) { status.textContent = 'Type the Gmail and its app password first.'; return; }
    pending = 'more'; confirmRow.hidden = false; confirmMsg.textContent = 'Add this mail account? I will read it the same way, read-only.';
  };
  var pending = null;
  function payload() { return {address: addr.input.value.trim(), app_password: pw.input.value.trim()}; }
  test.onclick = function () {
    test.disabled = true; status.textContent = 'Signing in to Gmail (read-only)...';
    sendJSON('POST', '/api/mail-account/test', payload()).then(function (x) { test.disabled = false; status.textContent = x.message || ''; });
  };
  save.onclick = function () {
    if (!addr.input.value.trim()) { status.textContent = 'Type the Gmail address first.'; return; }
    pending = 'save'; confirmRow.hidden = false;
    confirmMsg.textContent = 'Save this mail account? It replaces the one saved before.';
  };
  remove.onclick = function () { pending = 'remove'; confirmRow.hidden = false; confirmMsg.textContent = 'Remove the saved mail account? Mail is not collected until you add one again.'; };
  no.onclick = function () { pending = null; confirmRow.hidden = true; status.textContent = 'Nothing changed.'; };
  yes.onclick = function () {
    var path = '/api/mail-account', body2;
    if (pending === 'remove') body2 = {remove: true, confirm: true};
    else if (pending === 'more') { path = '/api/mail-account/more'; body2 = {address: ma.input.value.trim(), app_password: mp.input.value.trim(), confirm: true}; }
    else if (pending && pending.indexOf('drop:') === 0) { path = '/api/mail-account/more'; body2 = {address: pending.slice(5), remove: true, confirm: true}; }
    else body2 = Object.assign(payload(), {confirm: true});
    yes.disabled = true; status.textContent = 'Working...';
    sendJSON('POST', path, body2).then(function (x) {
      yes.disabled = false; status.textContent = x.message || '';
      if (x.httpOk) { pw.input.value = ''; mp.input.value = ''; if (pending === 'more') ma.input.value = ''; confirmRow.hidden = true; pending = null; }
      render();
    });
  };
  function render() {
    getJSON('/api/mail-account').then(function (d) {
      clear(line);
      var row = el('div', 'crow'), p = d.password || {};
      row.appendChild(el('span', null, d.configured ? ('Reading ' + d.address) : (d.address ? (d.address + ': app password needed') : 'No mail account yet')));
      if ((d.configured || d.address) && body.hidden) body.previousSibling.firstChild.click();  /* already used: show it */
      row.appendChild(el('span', 'tag ' + (d.configured ? 'ok' : 'notice'), d.configured ? (p.protection === 'windows' ? 'Sealed with Windows' : p.protection === 'env' ? 'From .env' : 'Saved') : 'Not set up'));
      line.appendChild(row);
      if (guideLink && d.guide_url) guideLink.href = d.guide_url;
      if (d.address && !addr.input.value) addr.input.value = d.address;
      remove.disabled = !d.saved_here;
      clear(moreList);
      (d.more || []).forEach(function (a) {
        var r = el('div', 'crow'), x = btn('Remove'); r.appendChild(el('span', null, 'Also reading ' + a)); r.appendChild(x);
        x.onclick = function () { pending = 'drop:' + a; confirmRow.hidden = false; confirmMsg.textContent = 'Stop reading ' + a + '?'; };
        moreList.appendChild(r);
      });
      mAdd.disabled = !d.configured || (d.more || []).length >= (d.max_more || 4);
    }).catch(function (e) { clear(line); loadError(line, e); });
  }
  render();
  if (typeof loadCodesSettings === 'function') loadCodesSettings(s);
}

function loadSendingAndNotes(host) {
  var s = sec(host, 'Email sending and notes folder'), body = el('div'); s.appendChild(body);
  settingValues().then(function (v) {
    var mode = (v.email_send_mode || {}).raw === 'send' ? 'send' : 'drafts';
    var r = el('div', 'crow'); r.appendChild(el('span', null, 'Email sending: ' + mode + (mode === 'drafts' ? ' (approved replies are saved as Outlook drafts)' : ' (approved replies are sent from Outlook)')));
    var seg = el('div', 'pd-btns');
    [['drafts', 'Save drafts'], ['send', 'Send']].forEach(function (m) {
      var b = btn(m[1], m[0] === 'drafts' ? 'primary' : null); b.disabled = m[0] === mode;
      b.onclick = function () { openAsk('set email sending to ' + m[0]); }; seg.appendChild(b);
    });
    r.appendChild(seg); body.appendChild(r);
    var acct = (v.outlook_send_account || {}).value || '(not set)';
    body.appendChild(el('div', 'muted small', 'Outlook account: ' + acct + '. Daily limit: ' + ((v.email_send_max_per_day || {}).value || '-') + '. Every email still needs its own approval card; drafts is the safe first step.'));
    var cur = (v.notes_dir || {}).raw, f = fieldRow(body, 'Notes folder', cur && cur !== 'off' ? cur : '', 'C:\\Users\\you\\Documents\\Notes');
    var sv = btn('Save'), clr = btn('Turn off'), b2 = el('div', 'pd-btns'); b2.appendChild(sv); b2.appendChild(clr); f.row.appendChild(b2);
    sv.onclick = function () { var val = f.input.value.trim(); if (val) openAsk('set notes folder to ' + val); };
    clr.onclick = function () { openAsk('set notes folder to off'); };
    body.appendChild(el('div', 'muted small', 'The agent only reads this folder; transcripts of recordings are saved into it. Restart the app after changing it.'));
  }).catch(function (e) { loadError(body, e); });
}

function loadPortalPages(host) {
  var s = sec(host, 'Portal test pages', 'On this PC'), body = el('div'); s.appendChild(body);
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  body.appendChild(el('div', 'muted small', 'Saves a copy of the page open in Agent Chrome, with your name, numbers, emails and form values removed, so the browser agent can be tested on it. It only reads the tab. Copies stay in data/portal_pages.'));
  function field(label, ph) { var r = el('div', 'pd-row'), i = el('input', 'field'); i.type = 'text'; i.placeholder = ph; i.setAttribute('aria-label', label); r.appendChild(el('label', null, label)); r.appendChild(i); body.appendChild(r); return i; }
  var name = field('Name', word('timetable, sections or learn-assignments', 'bookings or messages')), words = field('Words to hide', 'your name, comma separated');
  var sr = el('label', 'small'), sc = el('input'); sc.type = 'checkbox'; sr.appendChild(sc); sr.appendChild(document.createTextNode(' Also change every digit')); body.appendChild(sr);
  var save = btn('Save the open Agent Chrome page', 'primary'), b = el('div', 'pd-btns'); b.appendChild(save); body.appendChild(b); body.appendChild(status);
  var list = el('div'); body.appendChild(list);
  function render() {
    clear(list);
    getJSON('/api/portal-pages').then(function (d) {
      if (!(d.pages || []).length) { empty(list, 'No saved pages yet.'); return; }
      d.pages.forEach(function (p) {
        var r = el('div', 'crow');
        r.appendChild(el('span', null, p.name + ': ' + (p.problems && p.problems.length ? 'PROBLEM: ' + p.problems.join('; ') : 'OK, ' + plural(p.controls || 0, 'control', 'controls') + (p.reads && p.reads.length ? ', reads ' + p.reads.join(', ') : ''))));
        var del = btn('Delete'); del.onclick = function () { sendJSON('DELETE', '/api/portal-pages/' + encodeURIComponent(p.name)).then(function (x) { status.textContent = x.httpOk === false ? x.message : 'Deleted ' + p.name + '.'; render(); }); };
        var bt = el('div', 'pd-btns'); bt.appendChild(del); r.appendChild(bt); list.appendChild(r);
      });
    }).catch(function (e) { loadError(list, e); });
  }
  save.onclick = function () {
    save.disabled = true; status.textContent = 'Saving...';
    sendJSON('POST', '/api/portal-pages/capture', {name: name.value.trim(), redact: words.value, scramble: sc.checked}).then(function (x) {
      save.disabled = false;
      status.textContent = x.httpOk === false ? x.message : x.message + (x.problems && x.problems.length ? ' Check: ' + x.problems.join('; ') : ' No problems found.');
      render();
    }).catch(function (e) { save.disabled = false; status.textContent = 'Could not save: ' + e.message; });
  };
  render();
}

function loadTranscripts(host) {
  var s = sec(host, word('Lecture transcripts', 'Recording transcripts'), 'On this PC'), body = el('div'); s.appendChild(body);
  body.appendChild(el('div', 'muted small', 'Turns recordings in your notes folder into timestamped transcripts beside them, with the speech model on this PC. Nothing is uploaded.'));
  var row = el('div', 'pd-row'), lang = el('select', 'field');
  [['', 'Detect'], ['yue', 'Cantonese'], ['zh', 'Mandarin'], ['en', 'English'], ['ja', 'Japanese']].forEach(function (o) { var op = el('option', null, o[1]); op.value = o[0]; lang.appendChild(op); });
  lang.setAttribute('aria-label', 'Language'); row.appendChild(el('label', null, 'Language')); row.appendChild(lang); body.appendChild(row);
  var go = btn('Transcribe new recordings', 'primary'), b = el('div', 'pd-btns'), status = el('div', 'pl-msg');
  status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  b.appendChild(go); body.appendChild(b); body.appendChild(status);
  settingPathRow(body, 'whisper_model_dir', 'Speech model folder', 'C:\\AI\\models\\faster-whisper-large-v3', 'speech model folder');
  function poll() {
    getJSON('/api/transcribe').then(function (d) {
      if (d.message) status.textContent = d.message;
      go.disabled = d.running;
      if (d.running) setTimeout(poll, 5000);
    }).catch(function () {});
  }
  go.onclick = function () {
    go.disabled = true;
    sendJSON('POST', '/api/transcribe', {language: lang.value}).then(function (x) { status.textContent = x.message || ''; if (x.httpOk === false) { go.disabled = false; return; } setTimeout(poll, 3000); });
  };
  poll();
}

