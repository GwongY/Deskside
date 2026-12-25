/* ---------------------------------------------------------------- fast verification codes (memory-only, textContent only) */
var codesPollTimer = null;
var codesPollRunning = false;
var codesFeatureOn = false;
var codesRevealed = {};
var codesLastData = null;
var codesSettingsRefresh = null;

function getCodesJSON() {
  return fetch('/api/codes', {
    cache: 'no-store',
    headers: {'X-Secretary-Request': '1'}
  }).then(function (r) {
    if (r.status === 423 && onVaultLocked) onVaultLocked();
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  });
}

function fmtCountdown(secs) {
  var s = Math.max(0, Math.floor(Number(secs) || 0));
  var m = Math.floor(s / 60), rem = s % 60;
  return m > 0 ? ('Expires in ' + m + 'm ' + (rem < 10 ? '0' : '') + rem + 's') : ('Expires in ' + rem + 's');
}

function fmtTimingLine(item) {
  var parts = [];
  if (typeof item.sender_to_gmail_s === 'number' && item.sender_to_gmail_s >= 0 && item.sender_to_gmail_s <= 86400) {
    parts.push('Sender to Gmail: ' + item.sender_to_gmail_s + ' s.');
  }
  if (typeof item.gmail_to_app_s === 'number' && item.gmail_to_app_s >= 0) {
    parts.push('Gmail to app: ' + item.gmail_to_app_s + ' s.');
  }
  return parts.join(' ');
}

function clearCodesBanner() {
  var host = $('codes-banner');
  if (host) { clear(host); host.hidden = true; }
  codesRevealed = {};
}

function renderCodesBanner(data) {
  var host = $('codes-banner');
  if (!host) return;
  var list = (data && data.codes) || [];
  if (!list.length) {
    clear(host);
    host.hidden = true;
    return;
  }
  host.hidden = false;
  clear(host);
  list.forEach(function (item) {
    var card = el('section', 'code-card glass strong');
    card.setAttribute('aria-label', 'Verification code');

    var top = el('div', 'code-top');
    var main = el('div', 'code-main');
    var hiddenBehindWarning = Boolean(item.high_warning && !codesRevealed[item.id]);

    if (hiddenBehindWarning) {
      main.appendChild(el('span', 'tag danger', 'Warning: code hidden'));
    } else {
      main.appendChild(el('span', 'code-value num', item.code));
    }

    var senderText = item.sender_name && item.sender_address && item.sender_name !== item.sender_address
      ? (item.sender_name + ' <' + item.sender_address + '>')
      : (item.sender_address || item.sender_name || 'Unknown sender');
    main.appendChild(el('span', null, senderText));

    if (item.found_in_spam) {
      main.appendChild(el('span', 'tag notice', 'Found in Spam'));
    }

    var actions = el('div', 'pd-btns');
    var statusMsg = el('span', 'muted small');
    if (hiddenBehindWarning) {
      var showBtn = btn('Show anyway');
      showBtn.onclick = function () {
        codesRevealed[item.id] = true;
        renderCodesBanner(codesLastData);
      };
      actions.appendChild(showBtn);
    } else {
      var copyBtn = btn('Copy', 'primary');
      copyBtn.onclick = function () {
        copyBtn.disabled = true;
        sendJSON('POST', '/api/codes/' + encodeURIComponent(item.id) + '/copy', {}).then(function (r) {
          copyBtn.disabled = false;
          statusMsg.textContent = (r && r.ok) ? 'Copied (clears in 60 s).' : 'Could not copy.';
        }).catch(function () {
          copyBtn.disabled = false;
          statusMsg.textContent = 'Could not copy.';
        });
      };
      actions.appendChild(copyBtn);
    }
    var disBtn = btn('Dismiss');
    disBtn.onclick = function () {
      disBtn.disabled = true;
      sendJSON('POST', '/api/codes/' + encodeURIComponent(item.id) + '/dismiss', {}).then(function () {
        delete codesRevealed[item.id];
        pollCodesOnce();
      }).catch(function () { disBtn.disabled = false; });
    };
    actions.appendChild(disBtn);
    actions.appendChild(statusMsg);

    top.appendChild(main);
    top.appendChild(actions);
    card.appendChild(top);

    if (item.high_warning) {
      var warn = el('div', 'code-warn');
      var reasons = (item.warning_reasons && item.warning_reasons.length)
        ? item.warning_reasons.join(' ')
        : 'This message triggered a high phishing warning.';
      warn.textContent = 'Warning: ' + reasons;
      card.appendChild(warn);
    }

    var meta = el('div', 'code-meta');
    if (item.account_address) meta.appendChild(el('span', null, 'To: ' + item.account_address));
    meta.appendChild(el('span', 'num', fmtCountdown(item.expires_in_seconds)));
    card.appendChild(meta);

    var timingText = fmtTimingLine(item);
    if (timingText) {
      card.appendChild(el('div', 'code-timing', timingText));
    }

    card.appendChild(el('div', 'code-notice', 'If you did not ask for this code, ignore it and do not share it.'));
    host.appendChild(card);
  });
}

function pollCodesOnce() {
  return getCodesJSON().then(function (d) {
    codesLastData = d;
    codesFeatureOn = Boolean(d && d.enabled);
    renderCodesBanner(d);
    if (codesSettingsRefresh) codesSettingsRefresh(d);
    return d;
  }).catch(function () { return null; });
}

function startCodesPoll() {
  if (codesPollRunning) return;
  codesPollRunning = true;
  function tick() {
    pollCodesOnce().then(function () {
      if (!codesPollRunning) return;
      if (codesFeatureOn) {
        codesPollTimer = setTimeout(tick, 1000);
      } else {
        codesPollTimer = null;
        codesPollRunning = false;
      }
    });
  }
  tick();
}

function ensureCodesPolling() {
  if (!codesPollRunning) startCodesPoll();
}

function loadCodesSettings(host) {
  var box = el('div', 'codes-box');
  host.appendChild(box);
  var line = el('div', 'crow'), label = el('span', null, 'Show verification codes quickly');
  var seg = el('div', 'seg'), btns = {};
  seg.id = 'codes-seg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'Show verification codes quickly');
  seg.appendChild(el('span', 'lens')).setAttribute('aria-hidden', 'true');
  line.appendChild(label); line.appendChild(seg); box.appendChild(line);
  box.appendChild(el('div', 'muted small', 'The app will look at every new inbox mail on this PC and keep none of it.'));

  var acctsBox = el('div'); box.appendChild(acctsBox);
  var actRow = el('div', 'pd-btns'), checkBtn = btn('Check now');
  var status = el('div', 'pl-msg'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  actRow.appendChild(checkBtn); box.appendChild(actRow); box.appendChild(status);

  function renderState(d) {
    var on = Boolean(d && d.enabled);
    btns.On.setAttribute('aria-pressed', String(on));
    btns.Off.setAttribute('aria-pressed', String(!on));
    btns.On.disabled = btns.Off.disabled = false;
    checkBtn.disabled = !on;
    clear(acctsBox);
    var accts = (d && d.accounts) || [];
    if (!accts.length) {
      acctsBox.appendChild(el('div', 'muted small', 'Add a Gmail account above to watch for verification codes.'));
    } else {
      accts.forEach(function (a) {
        var r = el('div', 'crow');
        r.appendChild(el('span', null, a.address));
        var cls = a.status === 'watching' ? 'ok' : (a.status === 'auth_error' || a.status === 'error') ? 'danger' : (a.status === 'reconnecting' || a.status === 'connecting') ? 'notice' : 'quiet';
        r.appendChild(el('span', 'tag ' + cls, a.detail || a.status || 'Off'));
        acctsBox.appendChild(r);
      });
    }
    placeLenses();
  }

  ['On', 'Off'].forEach(function (lab) {
    var b = el('button', null, lab); b.type = 'button'; b.setAttribute('aria-pressed', 'false'); btns[lab] = b; seg.appendChild(b);
    b.onclick = function () {
      var wantOn = lab === 'On';
      btns.On.disabled = btns.Off.disabled = true;
      status.textContent = wantOn ? 'Turning on...' : 'Turning off...';
      sendJSON('POST', '/api/codes/toggle', {enabled: wantOn}).then(function (r) {
        status.textContent = r && r.ok ? (wantOn ? 'On. Watching for new verification codes.' : 'Off.') : ((r && r.message) || 'Could not update setting.');
        if (wantOn) ensureCodesPolling();
        pollCodesOnce();
      }).catch(function () {
        status.textContent = 'Could not update setting.';
        pollCodesOnce();
      });
    };
  });

  checkBtn.onclick = function () {
    checkBtn.disabled = true;
    status.textContent = 'Checking inbox and Spam...';
    sendJSON('POST', '/api/codes/check-now', {}).then(function (r) {
      checkBtn.disabled = !codesFeatureOn;
      if (r && r.httpOk === false) {
        status.textContent = r.message || 'Please wait before checking again.';
      } else if (r && r.ok) {
        status.textContent = 'Checked ' + plural(r.checked || 0, 'account', 'accounts') + '. Found ' + plural(r.found || 0, 'code', 'codes') + '.';
      } else {
        status.textContent = (r && r.reason) ? ('Not checked: ' + r.reason) : 'Check finished.';
      }
      pollCodesOnce();
    }).catch(function () {
      checkBtn.disabled = !codesFeatureOn;
      status.textContent = 'Could not check right now.';
    });
  };

  codesSettingsRefresh = function (d) {
    if (!document.body.contains(box)) { codesSettingsRefresh = null; return; }
    renderState(d);
  };
  pollCodesOnce().then(function (d) { if (d) renderState(d); });
}
