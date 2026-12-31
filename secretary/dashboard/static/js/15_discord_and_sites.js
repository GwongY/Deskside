/* The Discord bot: is it running, and Start or Stop it here (no command line). */
function loadDiscordBot(host) {
  var s = sec(host, 'Discord bot'), body = el('div'); s.appendChild(body);
  var line = el('div'), status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  var btns = el('div', 'pd-btns'), start = btn('Start the bot', 'primary'), stop = btn('Stop'), chk = btn('Check again');
  btns.appendChild(start); btns.appendChild(stop); btns.appendChild(chk);
  body.appendChild(el('div', 'muted small', 'The bot answers your Discord DMs and sends reminders. It keeps running when you close the dashboard; Stop closes it.'));
  body.appendChild(line); body.appendChild(btns); body.appendChild(status);
  /* The bot token: pasted here once (never in chat). The page never shows it again, only whether one is saved. */
  var tokHead = el('div', 'crow'), tokState = el('span'), tokTag = el('span', 'tag quiet', '');
  tokHead.appendChild(tokState); tokHead.appendChild(tokTag); body.appendChild(tokHead);
  body.appendChild(el('div', 'muted small', 'Get it in the Discord Developer Portal: your app, then Bot, then Reset Token, then Copy. Paste it below. It is sealed on this PC and never shown or sent anywhere except to Discord.'));
  var tok = fieldRow(body, 'Bot token', '', 'Paste the bot token');
  tok.input.type = 'password'; tok.input.autocomplete = 'off'; tok.input.spellcheck = false;
  var tokBtns = el('div', 'pd-btns'), saveTok = btn('Save token'), clearTok = btn('Remove saved token');
  tokBtns.appendChild(saveTok); tokBtns.appendChild(clearTok); tok.row.appendChild(tokBtns);
  var confirmRow = el('div', 'pd-btns'), confirmMsg = el('span', 'muted small'), yes = btn('Confirm', 'primary'), no = btn('Cancel');
  confirmRow.appendChild(confirmMsg); confirmRow.appendChild(yes); confirmRow.appendChild(no); confirmRow.hidden = true; body.appendChild(confirmRow);
  var pending = null;
  function ask(kind) {
    if (kind === 'save' && !tok.input.value.trim()) { status.textContent = 'Paste the token first.'; return; }
    pending = kind; confirmRow.hidden = false;
    confirmMsg.textContent = kind === 'save' ? 'Save this token? It replaces any token saved before.' : 'Remove the saved token? The bot cannot start without one.';
  }
  saveTok.onclick = function () { ask('save'); };
  clearTok.onclick = function () { ask('clear'); };
  no.onclick = function () { pending = null; confirmRow.hidden = true; status.textContent = 'Nothing changed.'; };
  yes.onclick = function () {
    var payload = pending === 'save' ? {value: tok.input.value.trim(), confirm: true} : {clear: true, confirm: true};
    yes.disabled = true; status.textContent = 'Working...';
    sendJSON('POST', '/api/discord-bot/token', payload).then(function (x) {
      yes.disabled = false; status.textContent = x.message || '';
      if (x.httpOk) { tok.input.value = ''; confirmRow.hidden = true; pending = null; }
      render();
    });
  };
  function render() {
    getJSON('/api/discord-bot').then(function (d) {
      clear(line);
      var t = d.token || {};
      tokState.textContent = t.set ? (t.source === 'app' ? 'Bot token: saved here' : 'Bot token: set in .env') : 'Bot token: not set';
      tokTag.className = 'tag ' + (t.set ? 'ok' : 'notice');
      tokTag.textContent = t.set ? (t.protection === 'windows' ? 'Sealed with Windows' : t.protection === 'file' ? 'In a private file' : 'From .env') : 'Needed to start';
      clearTok.disabled = t.source !== 'app';
      var row = el('div', 'crow'); row.appendChild(el('span', null, d.message || ''));
      row.appendChild(el('span', 'tag ' + (d.running ? 'ok' : 'quiet'), d.running ? 'Running' : 'Off')); line.appendChild(row);
      start.disabled = !d.can_start || !t.set; stop.disabled = !d.started_here;
    }).catch(function (e) { clear(line); loadError(line, e); });
  }
  function act(path, b) {
    b.disabled = true; status.textContent = 'Working...';
    sendJSON('POST', path, {}).then(function (x) { status.textContent = x.message || ''; setTimeout(render, 1500); });
  }
  start.onclick = function () { act('/api/discord-bot/start', start); };
  stop.onclick = function () { act('/api/discord-bot/stop', stop); };
  chk.onclick = function () { status.textContent = ''; render(); };
  render();
}

function loadDiscordDetail(host) {
  var s = sec(host, 'Discord detail'), body = el('div'); s.appendChild(body);
  body.appendChild(el('div', 'muted small', 'Discord is a cloud service: it stores what the bot sends. Minimal sends counts only, with no title, sender or quote.'));
  var row = el('div', 'crow'), seg = el('div', 'seg'); seg.id = 'discord-seg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'Discord detail');
  var msg = el('div', 'pl-msg'); msg.setAttribute('role', 'status');
  row.appendChild(el('span', null, 'What the bot may say'));
  var btns = {};
  ['full', 'minimal'].forEach(function (lv) {
    var b = el('button', null, cap(lv)); b.type = 'button'; b.setAttribute('aria-pressed', 'false'); btns[lv] = b; seg.appendChild(b);
    b.onclick = function () {
      sendJSON('POST', '/api/discord-detail', {level: lv}).then(function (r) {
        msg.textContent = r.message || '';
        if (r.httpOk) mark(lv);
      }).catch(function (e) { msg.textContent = 'Not changed: ' + e.message; });
    };
  });
  function mark(lv) { Object.keys(btns).forEach(function (k) { btns[k].setAttribute('aria-pressed', String(k === lv)); }); }
  row.appendChild(seg); body.appendChild(row); body.appendChild(msg);
  getJSON('/api/discord-detail').then(function (d) { mark(d.level); }).catch(function () {});
}

/* Sites (docs/PORTAL_READER_SPEC.md section 3): the private sites the reader opens, read only. Adding or
   switching a site is local config (no approval card). Site names and hosts enter through textContent only. */
var SITE_STATUS = {ok: 'Read fine', partial: 'Read, some parts failed', signed_out: 'Needs you to sign in', chrome_closed: 'Chrome was not open', error: 'Error', not_built: 'Reader not built yet'};
function _withIcon(name, text, isBrand) {
  var wrap = el('span');
  wrap.style.display = 'inline-flex';
  wrap.style.alignItems = 'center';
  wrap.style.gap = '8px';
  wrap.appendChild(isBrand && typeof brandIcon === 'function' ? brandIcon(name) : icon(name));
  wrap.appendChild(el('span', null, text));
  return wrap;
}

function loadSites(host) {
  var s = sec(host, 'Sites'), body = el('div'); s.appendChild(body);
  body.appendChild(el('div', 'muted small', 'The private sites the agent opens in Agent Chrome, signed in by you. The scheduled reader only reads them. When you ask in chat, the agent can also follow links and type in search boxes; a step that changes the site (Submit, Register, Add, Save) waits for your approval card. It never signs in, types passwords, pays, ' + word('drops a course or confirms a registration.', 'or confirms a booking.')));
  var listFold = document.createElement('details'), listSum = el('summary'), listBody = el('div', 'fold-body');
  listSum.appendChild(_withIcon('globe', 'Your sites'));
  listFold.className = 'fold';
  listFold.appendChild(listSum); listFold.appendChild(listBody);
  listFold.addEventListener('toggle', function () { Water.redraw(); });
  var list = el('div'); listBody.appendChild(list); body.appendChild(listFold);
  var msg = el('div', 'pl-msg'); msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  function siteRow(x) {
    var r = el('div', 'crow'), left = el('div');
    var siteBrand = x.kind === 'outlook' ? 'microsoft' : (x.kind === 'canvas' || x.kind === 'blackboard') ? x.kind : '';
    left.appendChild(_withIcon(siteBrand || 'globe', x.name + ' (' + x.kind + ', ' + x.host + ')', !!siteBrand));
    var st = x.last_run ? ('Last run ' + new Date(x.last_run).toLocaleString('en-GB', {timeZone: HKT, day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}) + ': ' + (SITE_STATUS[x.last_status] || x.last_status || '-')) : 'Not run yet';
    var ls = x.last_stats || {};
    if (x.last_run && ls.pages !== undefined) st += '. ' + plural(ls.pages || 0, 'page', 'pages') + (ls.submitted ? ', ' + ls.submitted + ' submitted' : '') + (ls.grades ? ', ' + plural(ls.grades, 'grade', 'grades') : '');
    left.appendChild(el('div', 'muted small', st));
    var b = btn(x.enabled ? 'Turn off' : 'Turn on'); b.setAttribute('aria-label', (x.enabled ? 'Turn off ' : 'Turn on ') + x.name);
    b.onclick = function () {
      b.disabled = true;
      sendJSON('POST', '/api/sites/' + encodeURIComponent(x.id) + '/enabled', {enabled: !x.enabled}).then(function (res) {
        msg.textContent = res.message || ''; refresh();
      }).catch(function (e) { msg.textContent = 'Not changed: ' + e.message; b.disabled = false; });
    };
    var e = btn('Edit'); e.setAttribute('aria-label', 'Edit ' + x.name);
    var wrap = el('div'), box = el('div'); box.hidden = true;
    e.onclick = function () { box.hidden = !box.hidden; if (!box.hidden && !box.firstChild) editForm(x, box); };
    var acts = el('div', 'pd-btns'); acts.style.flexShrink = '0'; acts.style.alignItems = 'center';
    acts.appendChild(el('span', 'tag ' + (x.enabled ? 'ok' : 'quiet'), x.enabled ? 'On' : 'Off'));
    acts.appendChild(b); acts.appendChild(e);
    r.appendChild(left); r.appendChild(acts);
    wrap.appendChild(r); wrap.appendChild(box);
    if (x.kind === 'generic') {
      var t = btn(x.has_recipe ? 'Taught steps' : 'Teach'); t.setAttribute('aria-label', 'Teach mode for ' + x.name);
      var tbox = el('div'); tbox.hidden = true;
      t.onclick = function () { tbox.hidden = !tbox.hidden; if (!tbox.hidden) teachPanel(x, tbox); };
      acts.appendChild(t); wrap.appendChild(tbox);
    }
    return wrap;
  }
  /* Teach mode (portal sites): record the owner's own clicks in the agent Chrome, then save them as steps the
     reader replays read-only. Steps that typed or submitted are refused and listed. A step that opens a new
     host needs the same signed approval card as adding a host. Site text is shown with textContent only. */
  function teachPanel(x, box) {
    clear(box);
    var out = el('div', 'pl-msg'); out.setAttribute('role', 'status'); out.setAttribute('aria-live', 'polite');
    var steps = el('div'), row = el('div', 'pd-btns'); row.style.marginTop = '8px';
    var start = btn('Start teaching'), done = btn('Done: save steps', 'primary'), cancel = btn('Cancel teaching');
    var replay = btn('Replay now'), del = btn('Delete steps');
    var keep = el('input', 'field'); keep.type = 'text'; keep.placeholder = tr('Keep only steps (e.g. 1 3), blank = all');
    keep.style.width = '100%'; keep.style.marginTop = '8px';
    keep.setAttribute('aria-label', 'Steps to keep for ' + x.name);
    [start, done, cancel, replay, del].forEach(function (n) { row.appendChild(n); });
    box.appendChild(el('div', 'muted small', 'Start, then click through ' + x.name + ' in the agent Chrome to the pages to read. Do not type there: forms are blocked while recording.'));
    box.appendChild(row); box.appendChild(keep); box.appendChild(steps); box.appendChild(out);
    function path(id, sub) { return '/api/sites/' + encodeURIComponent(id) + sub; }
    function show() {
      getJSON(path(x.id, '/recipe')).then(function (d) {
        clear(steps);
        if (!d.has_recipe) steps.appendChild(el('div', 'muted small', 'No taught steps yet.'));
        else if (!d.valid) steps.appendChild(el('div', 'muted small', 'The taught steps are no longer valid and are not run. Teach again or delete them.'));
        (d.lines || []).forEach(function (l) { steps.appendChild(el('div', 'small', l)); });
        if (d.repair) {
          var rb = el('div', 'card'); rb.appendChild(el('h3', null, x.name + ' changed its layout'));
          rb.appendChild(el('div', 'muted small', 'I found the moved links and read the site as usual. Your steps stay as they are until you approve this fix.'));
          (d.repair.lines || []).forEach(function (l) { rb.appendChild(el('div', 'small', l)); });
          var rr = el('div', 'crow'), yes = btn('Use the fixed steps', 'primary'), no = btn('Keep my steps');
          rr.appendChild(yes); rr.appendChild(no); rb.appendChild(rr); steps.appendChild(rb);
          yes.onclick = function () { repairAct('approve'); }; no.onclick = function () { repairAct('reject'); };
        }
        if ((d.history || []).length) {
          var hv = d.history[0], roll = btn('Put back the previous version');
          var hr = el('div', 'crow'); hr.appendChild(el('span', 'muted small', 'Previous version: ' + hv.steps + ' steps, saved ' + String(hv.saved_at || '').slice(0, 16).replace('T', ' ') + ' (' + (hv.reason || '') + ')'));
          hr.appendChild(roll); steps.appendChild(hr);
          roll.onclick = function () {
            roll.disabled = true;
            sendJSON('POST', path(x.id, '/recipe/rollback'), {}).then(function (res) { out.textContent = res.message || ''; show(); })
              .catch(function (err) { roll.disabled = false; out.textContent = 'Not changed: ' + err.message; });
          };
        }
        done.disabled = cancel.disabled = !d.teaching; start.disabled = !!d.teaching;
        replay.disabled = del.disabled = !d.has_recipe;
      }).catch(function (e) { loadError(steps, e); });
    }
    function repairAct(action) {
      out.textContent = 'Working...';
      sendJSON('POST', path(x.id, '/recipe/repair'), {action: action}).then(function (res) { out.textContent = res.message || ''; show(); })
        .catch(function (err) { out.textContent = 'Not changed: ' + err.message; });
    }
    function teach(action, extra) {
      out.textContent = 'Working...';
      return sendJSON('POST', path(x.id, '/teach'), Object.assign({action: action}, extra || {})).then(function (res) {
        out.textContent = res.message || res.detail || '';
        if (res.summary) { var pre = el('pre', 'small', res.summary); box.appendChild(pre); }
        if (res.approval) { box.appendChild(approvalCard(res.approval)); return; }
        show(); if (res.saved) refresh();
      }).catch(function (err) { out.textContent = 'Not done: ' + err.message; });
    }
    start.onclick = function () { teach('start'); };
    cancel.onclick = function () { teach('cancel'); };
    done.onclick = function () {
      var nums = (keep.value.match(/\d+/g) || []).map(function (n) { return parseInt(n, 10); }).slice(0, 20);
      teach('done', {keep: nums});
    };
    replay.onclick = function () {
      replay.disabled = true; out.textContent = 'Replaying (read only)...';
      sendJSON('POST', path(x.id, '/recipe/replay'), {}).then(function (res) {
        out.textContent = res.message || ''; replay.disabled = false;
      }).catch(function (err) { replay.disabled = false; out.textContent = 'Not replayed: ' + err.message; });
    };
    del.onclick = function () {
      confirmBox(box, {title: 'Delete the taught steps for ' + x.name + '?', label: 'Delete',
        lines: ['The reader then reads ' + x.name + ' from its start page. The site and its hosts stay.'],
        onConfirm: function () {
          return sendJSON('POST', path(x.id, '/recipe/delete'), {}).then(function (res) {
            out.textContent = res.message || ''; if (res.httpOk) { show(); refresh(); } return res;
          });
        }});
    };
    show();
  }
  /* Edit one site. No new host: saved at once (undo it from What I did). A new host: the same signed
     approval card as chat, shown here; nothing changes before Approve. */
  function editForm(x, box) {
    function field(label, value, type) {
      var w = el('div', 'crow'), i = el('input', 'field'); i.type = type || 'text'; i.value = value === undefined || value === null ? '' : String(value);
      i.setAttribute('aria-label', label + ' for ' + x.name); w.appendChild(el('span', 'muted small', label)); w.appendChild(i); box.appendChild(w); return i;
    }
    var fName = field('Name', x.name), fUrl = field('Start address', x.start_url, 'url');
    var kw = el('div', 'crow'), fKind = el('select', 'field'); fKind.setAttribute('aria-label', 'Kind for ' + x.name);
    ['canvas', 'moodle', 'blackboard', 'brightspace', 'generic'].forEach(function (k) { var o = el('option', null, cap(k)); o.value = k; fKind.appendChild(o); });
    fKind.value = x.kind; kw.appendChild(el('span', 'muted small', 'Kind')); kw.appendChild(fKind); box.appendChild(kw);
    var fHosts = field('Allowed hosts (comma separated)', (x.allowed_hosts || []).join(', '));
    var fSignin = field('Sign-in hosts (comma separated)', (x.signin_hosts || []).join(', '));
    var fBudget = field('Page budget (requests per run)', x.page_budget, 'number');
    var fTime = field('Time limit (seconds per run)', x.time_limit_s, 'number');
    var ew = el('div', 'crow'), fOn = el('input'); fOn.type = 'checkbox'; fOn.checked = !!x.enabled; fOn.setAttribute('aria-label', 'Enabled');
    ew.appendChild(el('span', 'muted small', 'On')); ew.appendChild(fOn); box.appendChild(ew);
    var save = btn('Save', 'primary'), out = el('div', 'pl-msg'); out.setAttribute('role', 'status');
    box.appendChild(save); box.appendChild(out);
    function hosts(v) { return v.split(',').map(function (h) { return h.trim(); }).filter(Boolean); }
    save.onclick = function () {
      var body = {}, same = function (a, b) { return JSON.stringify(a) === JSON.stringify(b); };
      if (fName.value !== x.name) body.name = fName.value;
      if (fUrl.value !== x.start_url) body.start_url = fUrl.value;
      if (fKind.value !== x.kind) body.kind = fKind.value;
      if (!same(hosts(fHosts.value), x.allowed_hosts || [])) body.allowed_hosts = hosts(fHosts.value);
      if (!same(hosts(fSignin.value), x.signin_hosts || [])) body.signin_hosts = hosts(fSignin.value);
      if (String(fBudget.value) !== String(x.page_budget)) body.page_budget = parseInt(fBudget.value, 10);
      if (String(fTime.value) !== String(x.time_limit_s)) body.time_limit_s = parseInt(fTime.value, 10);
      if (fOn.checked !== !!x.enabled) body.enabled = fOn.checked;
      if (!Object.keys(body).length) { out.textContent = 'Nothing to change.'; return; }
      save.disabled = true; out.textContent = 'Saving...';
      sendJSON('POST', '/api/sites/' + encodeURIComponent(x.id), body).then(function (res) {
        save.disabled = false; out.textContent = res.message || '';
        if (res.approval) { box.appendChild(approvalCard(res.approval)); return; }
        if (res.httpOk && res.changed) refresh();
      }).catch(function (err) { save.disabled = false; out.textContent = 'Not changed: ' + err.message; });
    };
  }
  var form = el('div');
  var addSiteFold = document.createElement('details'), addSiteSum = el('summary'), addSiteBody = el('div', 'fold-body');
  addSiteSum.appendChild(_withIcon('plus', 'Add a site'));
  addSiteFold.className = 'fold';
  addSiteFold.appendChild(addSiteSum); addSiteFold.appendChild(addSiteBody);
  addSiteFold.addEventListener('toggle', function () { Water.redraw(); });
  addSiteBody.appendChild(form); addSiteBody.appendChild(msg);
  body.appendChild(addSiteFold);
  if (typeof loadConnectors === 'function') {
    var connFold = document.createElement('details'), connSum = el('summary'), connBody = el('div', 'fold-body'), connFilled = false;
    connSum.appendChild(_withIcon('plug', 'Connectors (MCP)'));
    connFold.className = 'fold';
    connFold.appendChild(connSum); connFold.appendChild(connBody);
    connFold.addEventListener('toggle', function () {
      if (connFold.open && !connFilled) { connFilled = true; loadConnectors(connBody, true); }
      Water.redraw();
    });
    body.appendChild(connFold);
  }
  var preset = el('select', 'field'); preset.setAttribute('aria-label', 'Preset');
  var name = el('input', 'field'); name.type = 'text'; name.maxLength = 40; name.placeholder = tr(word('Name, e.g. eStudent', 'Name, e.g. Library')); name.setAttribute('aria-label', 'Site name');
  var url = el('input', 'field'); url.type = 'url'; url.maxLength = 500; url.placeholder = tr(word('Start address, e.g. canvas.ust.hk/courses', 'Start address, e.g. www.example.com/news')); url.setAttribute('aria-label', 'Start URL');
  var kind = el('select', 'field'); kind.setAttribute('aria-label', 'Kind');
  var add = btn('Add site', 'primary');
  [preset, name, url, kind, add].forEach(function (n) { var w = el('div', 'crow'); w.appendChild(n); form.appendChild(w); });
  add.onclick = function () {
    add.disabled = true; msg.textContent = 'Adding...';
    sendJSON('POST', '/api/sites', {name: name.value, start_url: url.value, kind: kind.value, preset: preset.value}).then(function (res) {
      add.disabled = false; msg.textContent = res.message || '';
      if (res.httpOk) { name.value = ''; url.value = ''; preset.value = ''; kind.value = ''; refresh(); }
    }).catch(function (e) { add.disabled = false; msg.textContent = 'Not added: ' + e.message; });
  };
  function refresh() {
    getJSON('/api/sites').then(function (d) {
      clear(list); (d.sites || []).forEach(function (x) { list.appendChild(siteRow(x)); });
      if (!(d.sites || []).length) empty(list, word('No school sites yet. Pick your school\u2019s site from the list below, or say \u201cadd my HKU Moodle\u201d in chat.', 'No sites yet. Add one below.'));
      if (!preset.options.length) {
        var o = el('option', null, 'No preset (type the URL)'); o.value = ''; preset.appendChild(o);
        (d.presets || []).filter(function (p) { return isStudent() || p.kind === 'outlook'; }).forEach(function (p) { var op = el('option', null, p.label + ' (' + p.start_url.split('//').pop() + ')'); op.value = p.code; preset.appendChild(op); });
        var k0 = el('option', null, 'Kind: detect from the URL'); k0.value = ''; kind.appendChild(k0);
        (d.kinds || []).filter(function (k) { return isStudent() || k === 'generic' || k === 'outlook'; }).forEach(function (k) { var op = el('option', null, cap(k)); op.value = k; kind.appendChild(op); });
      }
    }).catch(function (e) { clear(list); loadError(list, e); });
  }
  refresh();
}

/* Who can talk to the Discord bot (secretary/bot/pairing.py). Names come from Discord: textContent only. */
function loadPairing(host) {
  var s = sec(host, 'Who can talk to your bot'), body = el('div'); s.appendChild(body);
  body.appendChild(el('div', 'muted small', 'Only accounts you approve here can use the Discord bot. Anyone else who DMs it gets a pairing code or a short decline, never your data.'));
  var list = el('div'), msg = el('div', 'muted small'); body.appendChild(list);
  var form = el('div', 'crow');
  var code = el('input', 'field'); code.type = 'text'; code.maxLength = 12; code.placeholder = 'Pairing code from the bot'; code.setAttribute('aria-label', 'Pairing code');
  var go = btn('Approve', 'primary'); form.appendChild(code); form.appendChild(go); body.appendChild(form); body.appendChild(msg);
  go.onclick = function () {
    go.disabled = true; msg.textContent = 'Checking...';
    sendJSON('POST', '/api/pairing/approve', {code: code.value}).then(function (res) {
      go.disabled = false; msg.textContent = res.message || ''; if (res.ok) { code.value = ''; refresh(); }
    }).catch(function (e) { go.disabled = false; msg.textContent = 'Not approved: ' + e.message; });
  };
  function refresh() {
    getJSON('/api/pairing').then(function (d) {
      clear(list);
      if (d.env_owner) list.appendChild(el('div', 'muted small', 'Your account from the setup file (.env) can always use the bot.'));
      (d.approved || []).forEach(function (a) {
        var r = el('div', 'crow'); r.appendChild(el('span', null, a.name || 'Discord account'));
        r.appendChild(el('span', 'muted small', 'last used ' + (a.last_seen ? a.last_seen.slice(0, 16).replace('T', ' ') : 'never')));
        var rm = btn('Remove'); rm.onclick = function () {
          rm.disabled = true;
          sendJSON('POST', '/api/pairing/revoke', {user_id: Number(a.user_id)}).then(function (res) { msg.textContent = res.message || ''; refresh(); })
            .catch(function (e) { rm.disabled = false; msg.textContent = 'Not removed: ' + e.message; });
        };
        r.appendChild(rm); list.appendChild(r);
      });
      (d.pending || []).forEach(function (x) {
        var r = el('div', 'crow'); r.appendChild(el('span', null, (x.name || 'Someone') + ' asked to pair'));
        r.appendChild(el('span', 'muted small', 'code expires ' + x.expires_at.slice(11, 16) + ' UTC')); list.appendChild(r);
      });
      if (!d.env_owner && !(d.approved || []).length) list.appendChild(el('div', 'muted small', 'Nobody yet. DM the bot from your own Discord account and type the code it sends you here.'));
      if (d.locked_until) list.appendChild(el('div', 'muted small', 'Approving is paused after too many wrong codes, until ' + d.locked_until.replace('T', ' ') + ' UTC.'));
    }).catch(function (e) { clear(list); loadError(list, e); });
  }
  refresh();
}

/* Grades the Canvas reader stored (read only). Course and assignment names come from the site: textContent only. */
function loadGrades(host) {
  var s = sec(host, 'Grades'), body = el('div'); s.appendChild(body);
  body.appendChild(el('div', 'muted small', 'Read from your course sites on each collect. Ask in chat: "what are my grades".'));
  var list = el('div'); body.appendChild(list);
  getJSON('/api/grades').then(function (d) {
    var rows = d.grades || [];
    if (!rows.length) { list.appendChild(el('div', 'muted small', 'No grades stored yet.')); return; }
    var groups = {};
    rows.forEach(function (g) { var k = g.site + ' \u00b7 ' + g.course; (groups[k] = groups[k] || []).push(g); });
    Object.keys(groups).forEach(function (k) {
      var gs = groups[k], total = gs.filter(function (g) { return g.is_total; })[0];
      var h = el('div', 'crow'); h.appendChild(el('span', null, k));
      if (total) h.appendChild(el('span', 'tag quiet', 'Total ' + score(total)));
      list.appendChild(h);
      gs.filter(function (g) { return !g.is_total; }).slice(0, 20).forEach(function (g) {
        var r = el('div', 'crow'); r.appendChild(el('span', 'muted small', g.title)); r.appendChild(el('span', 'muted small num', score(g))); list.appendChild(r);
      });
    });
  }).catch(function (e) { loadError(list, e); });
  function score(g) {
    var t = g.score !== null && g.score !== undefined ? (g.points_possible ? g.score + '/' + g.points_possible : String(g.score)) : '';
    if (g.grade) t += (t ? ' ' : '') + '(' + g.grade + ')';
    return t || 'Not graded yet';
  }
}

/* Local MCP connectors (Settings -> Sites -> Connectors (MCP)). Real brand icons, 1-click sign-in pop-up, multi-account. */
function loadConnectors(host, noHead) {
  var body = noHead ? host : el('div');
  if (!noHead) sec(host, 'Connectors (MCP)').appendChild(body);
  body.appendChild(el('div', 'muted small', 'Connect local MCP servers on this PC (stdio or 127.0.0.1 only). Read-only tools (T0) run automatically; writes (T2) need your approval card; destructive tools (T3) are blocked.'));
  var list = el('div'); body.appendChild(list);
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');

  var DEFAULT_TEMPLATES = [
    {id: 'gmail-mcp', name: 'Gmail (MCP)', transport: 'stdio', command: ['npx', '-y', '@gongrzhe/server-gmail-autoauth-mcp'], url: '', description: 'Local Gmail MCP server (uses local Google credentials).'},
    {id: 'ms365-mcp', name: 'Microsoft 365 (MCP)', transport: 'stdio', command: ['npx', '-y', '@softeria/ms-365-mcp-server'], url: '', description: 'Outlook mail, calendar & OneDrive via local Microsoft 365 MCP.'},
    {id: 'gcal-mcp', name: 'Google Calendar (MCP)', transport: 'stdio', command: ['npx', '-y', '@cocal/google-calendar-mcp'], url: '', description: 'Local Google Calendar MCP server.'},
    {id: 'notion-mcp', name: 'Notion (MCP)', transport: 'stdio', command: ['npx', '-y', '@notionhq/notion-mcp-server'], url: '', description: 'Local Notion MCP server.'},
    {id: 'filesystem', name: 'Local folder (MCP)', transport: 'stdio', command: ['npx', '-y', '@modelcontextprotocol/server-filesystem'], url: '', description: 'Read/browse one local folder you choose.'}
  ];
  var CONN_BRAND = {'gmail-mcp': 'gmail', 'ms365-mcp': 'microsoft', 'gcal-mcp': 'gcal', 'notion-mcp': 'notion', 'filesystem': 'folder'};
  var OAUTH_PROVIDER = {'gmail-mcp': 'gmail', 'ms365-mcp': 'ms365', 'gcal-mcp': 'gcal', 'notion-mcp': 'notion'};
  var OAUTH_PLACEHOLDER = {
    gmail: '12345.apps.googleusercontent.com',
    gcal: '12345.apps.googleusercontent.com',
    ms365: 'xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx',
    notion: 'Notion OAuth Client ID'
  };
  var MULTI_ACCT = {'gmail-mcp': true, 'ms365-mcp': true, 'gcal-mcp': true, 'notion-mcp': true};
  var templates = DEFAULT_TEMPLATES.slice();
  var itemsNow = [];
  var oauthByProvider = {
    gmail: {connected: false, client_configured: false, client_id: '', accounts: [], needs_secret: false},
    gcal: {connected: false, client_configured: false, client_id: '', accounts: [], needs_secret: false},
    ms365: {connected: false, client_configured: false, client_id: '', accounts: [], needs_secret: false},
    notion: {connected: false, client_configured: false, client_id: '', accounts: [], needs_secret: true}
  };
  var serverReady = true;
  var oauthPollTimer = null;

  var customFold = document.createElement('details'), cSum = el('summary'), cBody = el('div', 'fold-body');
  cSum.appendChild(_withIcon('plus', 'Custom MCP server'));
  customFold.className = 'fold';
  customFold.appendChild(cSum); customFold.appendChild(cBody);
  customFold.addEventListener('toggle', function () { Water.redraw(); });
  var nameIn = el('input', 'field'); nameIn.type = 'text'; nameIn.maxLength = 60; nameIn.placeholder = tr('Name, e.g. Gmail (MCP)'); nameIn.setAttribute('aria-label', 'Connector name');
  var valIn = el('input', 'field'); valIn.type = 'text'; valIn.maxLength = 300; valIn.placeholder = tr('Command or local address (127.0.0.1:8000/mcp)'); valIn.setAttribute('aria-label', 'Command or local URL');
  var addBtn = btn('Add connector', 'primary');
  [nameIn, valIn, addBtn].forEach(function (n) { var w = el('div', 'crow'); w.appendChild(n); cBody.appendChild(w); });
  body.appendChild(customFold); body.appendChild(status);

  var TIER_TAG = {
    T0: ['ok', 'T0 Read-only'],
    T2: ['notice', 'T2 Needs approval'],
    T3: ['danger', 'T3 Blocked']
  };

  function runTest(c, testBtn, toolsBox) {
    if (testBtn) testBtn.disabled = true;
    toolsBox.hidden = false; clear(toolsBox);
    toolsBox.appendChild(el('div', 'muted small', tr('Connecting...')));
    sendJSON('POST', '/api/connectors/' + encodeURIComponent(c.id) + '/test', {}).then(function (res) {
      if (testBtn) testBtn.disabled = false;
      clear(toolsBox);
      toolsBox.appendChild(el('div', 'muted small', res.message || ''));
      (res.tools || []).forEach(function (t) {
        var trRow = el('div', 'crow'), meta = TIER_TAG[t.tier] || ['quiet', t.tier];
        var tLeft = el('div'); tLeft.style.minWidth = '0';
        tLeft.appendChild(el('div', 'small', t.name));
        if (t.description) tLeft.appendChild(el('div', 'muted small', t.description));
        trRow.appendChild(tLeft);
        trRow.appendChild(el('span', 'tag ' + meta[0], meta[1]));
        toolsBox.appendChild(trRow);
      });
    }).catch(function (e) {
      if (testBtn) testBtn.disabled = false;
      clear(toolsBox); toolsBox.appendChild(el('div', 'muted small', e.message));
    });
  }

  function connectPayload(payload, triggerBtn, done, autoTest) {
    if (triggerBtn) triggerBtn.disabled = true;
    status.textContent = tr('Working...');
    sendJSON('POST', '/api/connectors', payload).then(function (r) {
      if (triggerBtn) triggerBtn.disabled = false;
      if (!r.httpOk) { status.textContent = r.message || r.detail || 'Could not save connector.'; return; }
      status.textContent = r.message || 'Saved.';
      if (done) done(r.connector);
      draw(r.connectors || []);
      if (autoTest && r.connector) {
        var tb = list.querySelector('[data-conn-tools="' + r.connector.id + '"]');
        if (tb) runTest(r.connector, null, tb);
      }
    }).catch(function (e) { if (triggerBtn) triggerBtn.disabled = false; status.textContent = e.message; });
  }

  addBtn.onclick = function () {
    var rawVal = valIn.value.trim();
    var isHttp = /^127\.0\.0\.1|^localhost/i.test(rawVal);
    connectPayload({
      name: nameIn.value.trim(),
      transport: isHttp ? 'http' : 'stdio',
      command: isHttp ? [] : rawVal,
      url: isHttp ? rawVal : '',
      template: '',
      account: ''
    }, addBtn, function () { nameIn.value = ''; valIn.value = ''; customFold.open = false; }, true);
  };

  function startOAuthPopup(provider, triggerBtn, noteBox) {
    if (triggerBtn) triggerBtn.disabled = true;
    var cur = oauthByProvider[provider] || {};
    var prevCount = (cur.accounts || []).length;
    sendJSON('POST', '/api/connectors/oauth/' + encodeURIComponent(provider) + '/start', {open_browser: false}).then(function (res) {
      if (triggerBtn) triggerBtn.disabled = false;
      if (!res.httpOk) { status.textContent = res.message || res.detail || 'Could not start sign-in.'; return; }
      if (res.auth_url) window.open(res.auth_url, 'deskside_oauth', 'width=540,height=680');
      status.textContent = tr('Complete sign-in in the pop-up window...');
      if (noteBox) { noteBox.hidden = false; noteBox.textContent = tr('Complete sign-in in the pop-up window...'); }
      clearInterval(oauthPollTimer);
      var tries = 0;
      oauthPollTimer = setInterval(function () {
        tries++;
        if (tries > 45 || !body.isConnected) { clearInterval(oauthPollTimer); return; }
        getJSON('/api/connectors').then(function (d) {
          if (d && d.oauth) oauthByProvider = Object.assign(oauthByProvider, d.oauth);
          var nextSt = oauthByProvider[provider] || {};
          if ((nextSt.accounts || []).length > prevCount || (prevCount === 0 && nextSt.connected)) {
            clearInterval(oauthPollTimer);
            status.textContent = tr('Connected.');
            draw((d && d.connectors) || itemsNow);
          }
        }).catch(function () {});
      }, 2000);
    }).catch(function (e) { if (triggerBtn) triggerBtn.disabled = false; status.textContent = e.message; });
  }

  function renderConnectedControls(c, acts, toolsBox, disconnectLabel) {
    acts.appendChild(el('span', 'tag ' + (c.enabled ? 'ok' : 'quiet'), c.enabled ? 'On' : 'Off'));
    var testBtn = btn('Test');
    var togBtn = btn(c.enabled ? 'Turn off' : 'Turn on');
    var delBtn = btn(disconnectLabel || 'Delete');
    testBtn.onclick = function () { runTest(c, testBtn, toolsBox); };
    togBtn.onclick = function () {
      togBtn.disabled = true;
      sendJSON('POST', '/api/connectors/' + encodeURIComponent(c.id) + '/toggle', {enabled: !c.enabled}).then(function (res) {
        if (res.httpOk) draw(res.connectors || []); else { togBtn.disabled = false; status.textContent = res.message || 'Not changed.'; }
      }).catch(function (e) { togBtn.disabled = false; status.textContent = e.message; });
    };
    delBtn.onclick = function () {
      delBtn.disabled = true;
      sendJSON('DELETE', '/api/connectors/' + encodeURIComponent(c.id), {}).then(function (res) {
        if (res.httpOk) { status.textContent = res.message || 'Removed.'; draw(res.connectors || []); }
        else { delBtn.disabled = false; status.textContent = res.message || res.detail || 'Could not remove.'; }
      }).catch(function (e) { delBtn.disabled = false; status.textContent = e.message; });
    };
    [testBtn, togBtn, delBtn].forEach(function (b) { acts.appendChild(b); });
  }

  function drawOAuthStarter(t, matches, provider) {
    var st = oauthByProvider[provider] || {connected: false, client_configured: false, client_id: '', accounts: []};
    var wrap = el('div'), r = el('div', 'crow'), left = el('div'), setupBox = el('div'), noteBox = el('div', 'muted small');
    left.style.minWidth = '0'; setupBox.hidden = true; noteBox.hidden = true;
    left.appendChild(_withIcon(CONN_BRAND[t.id] || 'plug', t.name, true));
    if (t.description) left.appendChild(el('div', 'muted small', t.description));
    var acts = el('div', 'pd-btns'); acts.style.flexShrink = '0'; acts.style.alignItems = 'center';
    var accts = st.accounts || [];
    if (!accts.length && st.connected && st.address) accts = [{address: st.address}];

    function openSetupOrPopup(triggerBtn) {
      if (st.client_configured) {
        startOAuthPopup(provider, triggerBtn, noteBox);
      } else {
        setupBox.hidden = !setupBox.hidden;
      }
    }

    var primaryBtn = btn(accts.length ? tr('+ Add account') : tr('Connect'), accts.length ? '' : 'primary');
    primaryBtn.disabled = !serverReady;
    primaryBtn.onclick = function () { openSetupOrPopup(primaryBtn); };
    acts.appendChild(primaryBtn);
    r.appendChild(left); r.appendChild(acts); wrap.appendChild(r); wrap.appendChild(noteBox);

    var cidIn = el('input', 'field'); cidIn.type = 'text'; cidIn.maxLength = 200;
    cidIn.value = st.client_id || '';
    cidIn.placeholder = OAUTH_PLACEHOLDER[provider] || 'OAuth Client ID';
    cidIn.setAttribute('aria-label', t.name + ' OAuth Client ID');
    var secIn = el('input', 'field'); secIn.type = 'password'; secIn.autocomplete = 'off';
    secIn.placeholder = st.needs_secret ? 'Client secret (required)' : 'Client secret (optional for Desktop PKCE)';
    secIn.setAttribute('aria-label', 'Client secret');
    var saveGo = btn(tr('Save & Sign in'), 'primary');
    var mcpAlt = btn(tr('Use local MCP command instead'));
    saveGo.onclick = function () {
      saveGo.disabled = true; status.textContent = tr('Working...');
      sendJSON('POST', '/api/connectors/oauth/' + encodeURIComponent(provider) + '/config', {
        client_id: cidIn.value.trim(),
        client_secret: secIn.value.trim()
      }).then(function (res) {
        saveGo.disabled = false;
        if (!res.httpOk) { status.textContent = res.message || res.detail || 'Could not save.'; return; }
        if (res.oauth) oauthByProvider = Object.assign(oauthByProvider, res.oauth);
        st = oauthByProvider[provider] || st;
        st.client_configured = true; st.client_id = cidIn.value.trim(); secIn.value = '';
        setupBox.hidden = true;
        startOAuthPopup(provider, primaryBtn, noteBox);
      }).catch(function (e) { saveGo.disabled = false; status.textContent = e.message; });
    };
    mcpAlt.onclick = function () {
      setupBox.hidden = true;
      connectPayload({name: t.name, transport: 'stdio', command: t.command || [], url: '', template: t.id, account: ''}, mcpAlt, null, true);
    };
    var cfgBtns = el('div', 'pd-btns'); cfgBtns.appendChild(saveGo); cfgBtns.appendChild(mcpAlt);
    setupBox.appendChild(el('div', 'muted small', t.name + ' OAuth Client ID'));
    [cidIn, secIn, cfgBtns].forEach(function (n) { var rw = el('div', 'crow'); rw.appendChild(n); setupBox.appendChild(rw); });
    wrap.appendChild(setupBox);

    var oauthMatches = matches.filter(function (m) { return m.transport === 'oauth'; });
    var stdioMatches = matches.filter(function (m) { return m.transport !== 'oauth'; });

    accts.forEach(function (a) {
      var label = a.workspace_name ? (a.workspace_name + (a.address ? ' \u00B7 ' + a.address : '')) : (a.address || (t.name + ' account'));
      var ar = el('div', 'crow'), aActs = el('div', 'pd-btns'), toolsBox = el('div');
      aActs.style.flexShrink = '0'; aActs.style.alignItems = 'center';
      toolsBox.hidden = true;
      ar.style.paddingLeft = '28px';
      ar.appendChild(el('span', 'small', label));
      aActs.appendChild(el('span', 'tag ok', 'On'));
      var matchedConn = oauthMatches.filter(function (m) {
        return !a.address || (m.account || '').toLowerCase() === a.address.toLowerCase();
      })[0] || oauthMatches[0];
      if (matchedConn) {
        toolsBox.dataset.connTools = matchedConn.id;
        var testBtn = btn('Test');
        testBtn.onclick = function () { runTest(matchedConn, testBtn, toolsBox); };
        aActs.appendChild(testBtn);
      }
      var disc = btn('Disconnect');
      disc.onclick = function () {
        disc.disabled = true;
        sendJSON('POST', '/api/connectors/oauth/' + encodeURIComponent(provider) + '/disconnect', {address: a.address || ''}).then(function (res) {
          if (res.oauth) oauthByProvider = Object.assign(oauthByProvider, res.oauth);
          status.textContent = res.message || 'Disconnected.';
          draw(res.connectors || itemsNow);
        }).catch(function (e) { disc.disabled = false; status.textContent = e.message; });
      };
      aActs.appendChild(disc); ar.appendChild(aActs); wrap.appendChild(ar);
      if (matchedConn) wrap.appendChild(toolsBox);
    });

    stdioMatches.forEach(function (m) {
      var mr = el('div', 'crow'), mActs = el('div', 'pd-btns'), toolsBox = el('div');
      mr.style.paddingLeft = '28px'; mActs.style.flexShrink = '0'; mActs.style.alignItems = 'center';
      toolsBox.hidden = true; toolsBox.dataset.connTools = m.id;
      mr.appendChild(el('span', 'small', m.account ? (m.name + ' \u00B7 ' + m.account) : (m.name + ' (stdio)')));
      renderConnectedControls(m, mActs, toolsBox, 'Disconnect');
      mr.appendChild(mActs); wrap.appendChild(mr); wrap.appendChild(toolsBox);
    });
    return wrap;
  }

  function draw(items) {
    itemsNow = items || [];
    clear(list);
    var starters = templates.filter(function (t) { return t.id && t.id.indexOf('custom-') !== 0; });
    var starterIds = {};
    starters.forEach(function (t) {
      starterIds[t.id] = true;
      var matches = itemsNow.filter(function (c) { return c.template === t.id; });
      var provider = OAUTH_PROVIDER[t.id];
      if (provider) {
        list.appendChild(drawOAuthStarter(t, matches, provider));
        return;
      }
      var wrap = el('div'), r = el('div', 'crow'), left = el('div');
      left.style.minWidth = '0';
      left.appendChild(_withIcon(CONN_BRAND[t.id] || 'plug', t.name, !!CONN_BRAND[t.id]));
      if (t.description) left.appendChild(el('div', 'muted small', t.description));
      var acts = el('div', 'pd-btns'); acts.style.flexShrink = '0'; acts.style.alignItems = 'center';
      if (!matches.length) {
        var go = btn('Connect', 'primary');
        go.disabled = !serverReady;
        go.onclick = function () {
          connectPayload({
            name: t.name,
            transport: t.transport || 'stdio',
            command: t.command || [],
            url: t.url || '',
            template: t.id,
            account: ''
          }, go, null, true);
        };
        acts.appendChild(go);
      } else if (MULTI_ACCT[t.id]) {
        var addMore = btn(tr('+ Add account'));
        addMore.disabled = !serverReady;
        addMore.onclick = function () {
          var nextIdx = matches.length + 1;
          connectPayload({
            name: t.name,
            transport: t.transport || 'stdio',
            command: t.command || [],
            url: t.url || '',
            template: t.id,
            account: 'Account ' + nextIdx
          }, addMore, null, true);
        };
        acts.appendChild(addMore);
      }
      r.appendChild(left); r.appendChild(acts); wrap.appendChild(r);
      matches.forEach(function (match) {
        var mr = matches.length > 1 || match.account ? el('div', 'crow') : el('div');
        var toolsBox = el('div'); toolsBox.hidden = true; toolsBox.dataset.connTools = match.id;
        if (matches.length > 1 || match.account) {
          mr.style.paddingLeft = '28px';
          mr.appendChild(el('span', 'small', match.account || match.name));
          var mActs = el('div', 'pd-btns'); mActs.style.flexShrink = '0'; mActs.style.alignItems = 'center';
          renderConnectedControls(match, mActs, toolsBox, 'Disconnect');
          mr.appendChild(mActs); wrap.appendChild(mr);
        } else {
          renderConnectedControls(match, acts, toolsBox, 'Disconnect');
        }
        wrap.appendChild(toolsBox);
      });
      list.appendChild(wrap);
    });
    itemsNow.filter(function (c) { return !c.template || !starterIds[c.template]; }).forEach(function (c) {
      var wrap = el('div'), r = el('div', 'crow'), left = el('div'), toolsBox = el('div');
      left.style.minWidth = '0'; toolsBox.hidden = true; toolsBox.dataset.connTools = c.id;
      left.appendChild(_withIcon(CONN_BRAND[c.template] || 'plug', c.name + (c.account ? ' \u00B7 ' + c.account : '') + ' (' + c.transport + ')', !!CONN_BRAND[c.template]));
      left.appendChild(el('div', 'muted small', c.transport === 'http' ? c.url : (c.command || []).join(' ')));
      var acts = el('div', 'pd-btns'); acts.style.flexShrink = '0'; acts.style.alignItems = 'center';
      renderConnectedControls(c, acts, toolsBox, 'Delete');
      r.appendChild(left); r.appendChild(acts); wrap.appendChild(r); wrap.appendChild(toolsBox); list.appendChild(wrap);
    });
  }

  getJSON('/api/connectors').then(function (d) {
    d = d || {};
    if (d.oauth) oauthByProvider = Object.assign(oauthByProvider, d.oauth);
    serverReady = true;
    var remote = (d.templates || []).filter(function (t) { return t.id && t.id.indexOf('custom-') !== 0; });
    if (remote.length) templates = remote;
    draw(d.connectors || []);
  }).catch(function (e) {
    var msg = (e && e.message) ? String(e.message) : '';
    if (/404/.test(msg)) {
      serverReady = false;
      status.textContent = tr('Restart Deskside to activate Connectors.');
      draw([]);
    } else {
      clear(list); loadError(list, e);
    }
  });
}

