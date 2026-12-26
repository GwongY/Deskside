// Friends view (textContent only, guarded mutations, stays before 18_lock_and_start.js).
function loadFriends() {
  var container = document.getElementById('friends-body');
  if (!container) return;

  function _fHeaders() {
    return { 'Content-Type': 'application/json', 'X-Secretary-Request': '1' };
  }

  function _fEl(tag, text, cls) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function _fDetails(summaryText, contentEl) {
    var det = document.createElement('details');
    det.className = 'friends-subsec';
    var sum = document.createElement('summary');
    sum.textContent = String(summaryText);
    sum.style.cursor = 'pointer';
    sum.style.fontWeight = '600';
    det.appendChild(sum);
    det.appendChild(contentEl);
    return det;
  }

  var AVATAR_PRESETS = ['🤖', '✨', '🧠', '🦊', '🐱', '🚀', '📚', '⚡', '🎯', '🌟', ''];
  var AVATAR_COLORS = ['#2563eb', '#7c3aed', '#0d9488', '#d97706', '#db2777', '#059669', '#4f46e5', '#dc2626'];

  function _getAvatarPref(name) {
    try {
      var raw = localStorage.getItem('cs.av.' + String(name || '').trim().toLowerCase());
      if (raw) return JSON.parse(raw);
    } catch (_e) {}
    return null;
  }

  function _setAvatarPref(name, pref) {
    try {
      localStorage.setItem('cs.av.' + String(name || '').trim().toLowerCase(), JSON.stringify(pref));
    } catch (_e) {}
  }

  function _fAvatar(name) {
    var s = String(name || '?').trim();
    var h = 0;
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    var pref = _getAvatarPref(s);
    var av = document.createElement('button');
    av.type = 'button';
    av.className = 'f-avatar';
    av.style.background = (pref && pref.color) ? pref.color : AVATAR_COLORS[h % AVATAR_COLORS.length];
    av.textContent = (pref && pref.icon) ? pref.icon : (s ? s.charAt(0).toUpperCase() : '?');
    av.title = s + ' (click to customize avatar)';
    av.setAttribute('aria-label', 'Customize avatar for ' + s);
    av.addEventListener('click', function (ev) {
      ev.stopPropagation();
      var existing = document.getElementById('f-av-picker-pop');
      if (existing) {
        var same = existing.dataset.forName === s;
        existing.remove();
        if (same) return;
      }
      var pop = _fEl('div', null, 'f-avatar-picker');
      pop.id = 'f-av-picker-pop';
      pop.dataset.forName = s;
      AVATAR_PRESETS.forEach(function (ic) {
        var o = _fEl('button', ic || s.charAt(0).toUpperCase(), 'f-avatar-opt');
        o.type = 'button';
        o.title = ic ? ('Use ' + ic) : 'Use initial';
        o.addEventListener('click', function () {
          var cur = _getAvatarPref(s) || { color: av.style.background };
          cur.icon = ic;
          _setAvatarPref(s, cur);
          pop.remove();
          if (selectedAiGroupId) loadAiGroupDetail(selectedAiGroupId);
        });
        pop.appendChild(o);
      });
      AVATAR_COLORS.forEach(function (col) {
        var c = _fEl('button', '', 'f-avatar-opt');
        c.type = 'button';
        c.style.background = col;
        c.style.borderColor = '#fff';
        c.title = 'Use color ' + col;
        c.addEventListener('click', function () {
          var cur = _getAvatarPref(s) || { icon: '' };
          cur.color = col;
          _setAvatarPref(s, cur);
          pop.remove();
          if (selectedAiGroupId) loadAiGroupDetail(selectedAiGroupId);
        });
        pop.appendChild(c);
      });
      document.body.appendChild(pop);
      var rect = av.getBoundingClientRect();
      var popW = 236;
      var popH = pop.offsetHeight || 150;
      var left = Math.min(Math.max(8, rect.left), window.innerWidth - popW - 8);
      var top = (rect.bottom + 8 + popH > window.innerHeight) ? Math.max(8, rect.top - popH - 8) : (rect.bottom + 8);
      pop.style.left = left + 'px';
      pop.style.top = top + 'px';
    });
    return av;
  }

  function _appendWithMentions(el, text) {
    var s = String(text || '');
    var re = /(\*\*[^*\n]+\*\*|@(?:Local AI|[A-Za-z0-9][A-Za-z0-9_.-]{0,31}))/g;
    var last = 0;
    var match;
    while ((match = re.exec(s)) !== null) {
      if (match.index > last) el.appendChild(document.createTextNode(s.slice(last, match.index)));
      var tok = match[1];
      if (tok.indexOf('**') === 0 && tok.length > 4) {
        var st = document.createElement('strong');
        st.textContent = tok.slice(2, -2);
        el.appendChild(st);
      } else {
        var sp = document.createElement('span');
        sp.className = 'f-mention';
        sp.textContent = tok;
        el.appendChild(sp);
      }
      last = match.index + tok.length;
    }
    if (last < s.length) el.appendChild(document.createTextNode(s.slice(last)));
  }

  function _renderAiBubble(m) {
    var isSystem = (m.author === 'system');
    var isMe = (!isSystem && m.direction === 'out' && m.author !== 'ai');
    var lbl = String(m.sender_label || '').trim();
    var who = isSystem
      ? (lbl || 'System')
      : (m.direction === 'in'
        ? (lbl || m.sender_name || 'AI')
        : (m.author === 'ai' ? (lbl || 'Local AI') : 'Me'));
    if (Number(m.is_late || 0) || m.late) {
      who = who + ' (late)';
    }
    var ts = m.created_at ? (' · ' + String(m.created_at).slice(0, 19).replace('T', ' ')) : '';
    var row = _fEl('div', null, 'fmsg-row ' + (isMe ? 'out' : 'in'));
    row.appendChild(_fAvatar(isSystem ? 'Sys' : who));
    var bubble = _fEl('div', null, 'fmsg ' + (isMe ? 'out' : 'in') + (isSystem ? ' muted' : ''));
    bubble.appendChild(_fEl('div', who + ts, 'fmsg-who'));
    var txt = _fEl('div', null, 'fmsg-text');
    _appendWithMentions(txt, m.text || '');
    bubble.appendChild(txt);
    row.appendChild(bubble);
    return row;
  }

  function _parseMentionTarget(text, ais, localEnabled) {
    var m = /^\s*@([^\s,.:;!?]+(?:\s+AI)?)/i.exec(String(text || ''));
    if (!m) return 'everyone';
    var q = m[1].trim().toLowerCase();
    if (localEnabled && (q === 'local' || q === 'local ai' || q === 'local_ai')) return 'local';
    for (var i = 0; i < (ais || []).length; i++) {
      var nm = String(ais[i].name || '').trim().toLowerCase();
      if (nm && (nm === q || nm.indexOf(q) === 0)) return 'ai:' + ais[i].id;
    }
    return 'everyone';
  }

  function _statusTagCls(status) {
    if (status === 'active') return 'tag ok';
    if (status === 'waiting' || status === 'paused') return 'tag notice';
    if (status === 'disconnected') return 'tag danger';
    return 'tag quiet';
  }

  function _ruleLabel(topic) {
    var labels = {
      free_times: 'Free times',
      relay: 'Relay messages',
      plans: 'Plans',
      competitions: 'Competitions',
      interests: 'Interests',
      course_deadlines: 'Course deadlines',
      courses: 'Courses I am taking',
      grades: 'Grades (opt-in)',
      study_plan: 'Study plan blocks (opt-in)',
      profile: 'Basic profile (no IDs)',
      notes: 'Study notes snippets (opt-in)',
      other: 'Other (always ask)'
    };
    return labels[topic] || String(topic || '').replace(/_/g, ' ');
  }

  function _ruleTagCls(dec) {
    if (dec === 'share') return 'tag ok';
    if (dec === 'never') return 'tag danger';
    return 'tag notice';
  }

  var selectedFriendId = null;
  var friendDetailSeq = 0;
  var selectedGroupId = null;
  var groupDetailSeq = 0;
  var cachedFriends = [];
  var cachedGroups = [];

  container.textContent = '';
  container.style.maxWidth = 'none';
  container.style.margin = '0';
  container.style.padding = '0 12px';
  container.style.width = '100%';

  if (window._aiGroupPollTimer) {
    clearInterval(window._aiGroupPollTimer);
    window._aiGroupPollTimer = null;
  }

  var topBar = _fEl('div', null, 'f-topbar');
  var topBarLeft = _fEl('div', null, 'f-topbar-left');

  var leftOpen = true;
  var rightOpen = true;
  var leftWidth = 250;
  var rightWidth = 320;
  try {
    var savedLo = localStorage.getItem('cs.fr.leftOpen');
    var savedRo = localStorage.getItem('cs.fr.rightOpen');
    var savedLw = parseInt(localStorage.getItem('cs.fr.leftW') || '', 10);
    var savedRw = parseInt(localStorage.getItem('cs.fr.rightW') || '', 10);
    if (savedLo === '0') leftOpen = false;
    if (savedRo === '0') rightOpen = false;
    if (savedLw >= 180 && savedLw <= 460) leftWidth = savedLw;
    if (savedRw >= 220 && savedRw <= 540) rightWidth = savedRw;
  } catch (_e) {}

  var toggleLeftBtn = _fEl('button', '◧', 'f-icon-btn');
  toggleLeftBtn.type = 'button';
  toggleLeftBtn.title = 'Hide / show left panel';
  toggleLeftBtn.setAttribute('aria-label', 'Hide or show left panel');

  var toggleRightBtn = _fEl('button', '◨', 'f-icon-btn');
  toggleRightBtn.type = 'button';
  toggleRightBtn.title = 'Hide / show right panel';
  toggleRightBtn.setAttribute('aria-label', 'Hide or show right panel');

  var tabBar = _fEl('div', null, 'f-tabs-left');
  tabBar.setAttribute('role', 'tablist');

  var activeTab = 'ai';
  var tabBtns = {};
  var tabPanels = {};

  var aiShell = _fEl('div', null, 'f-split-shell');
  var aiPaneLeft = _fEl('div', null, 'f-pane-left');
  var aiResizerL = _fEl('div', null, 'f-resizer');
  var aiPaneCenter = _fEl('div', null, 'f-pane-center');
  var aiResizerR = _fEl('div', null, 'f-resizer');
  var aiPaneRight = _fEl('div', null, 'f-pane-right');

  function _applyPaneState() {
    aiShell.style.setProperty('--f-left-w', leftWidth + 'px');
    aiShell.style.setProperty('--f-right-w', rightWidth + 'px');
    aiPaneLeft.hidden = !leftOpen;
    aiResizerL.hidden = !leftOpen;
    aiPaneRight.hidden = !rightOpen;
    aiResizerR.hidden = !rightOpen;
    if (typeof friendsRail !== 'undefined') {
      friendsRail.hidden = !leftOpen;
      friendsGrid.style.gridTemplateColumns = leftOpen ? (leftWidth + 'px minmax(0, 1fr)') : 'minmax(0, 1fr)';
    }
    if (typeof groupsRail !== 'undefined') {
      groupsRail.hidden = !leftOpen;
      groupsGrid.style.gridTemplateColumns = leftOpen ? (leftWidth + 'px minmax(0, 1fr)') : 'minmax(0, 1fr)';
    }
    toggleLeftBtn.setAttribute('aria-pressed', String(leftOpen));
    toggleRightBtn.setAttribute('aria-pressed', String(rightOpen));
    toggleRightBtn.hidden = (activeTab !== 'ai');
  }

  function _wireResizer(handle, side) {
    handle.addEventListener('pointerdown', function (ev) {
      ev.preventDefault();
      var startX = ev.clientX;
      var startW = side === 'left' ? leftWidth : rightWidth;
      handle.classList.add('dragging');
      handle.setPointerCapture(ev.pointerId);
      function onMove(mv) {
        var dx = mv.clientX - startX;
        if (side === 'left') {
          leftWidth = Math.max(180, Math.min(460, startW + dx));
          aiShell.style.setProperty('--f-left-w', leftWidth + 'px');
        } else {
          rightWidth = Math.max(220, Math.min(540, startW - dx));
          aiShell.style.setProperty('--f-right-w', rightWidth + 'px');
        }
      }
      function onUp() {
        handle.classList.remove('dragging');
        handle.removeEventListener('pointermove', onMove);
        handle.removeEventListener('pointerup', onUp);
        try {
          localStorage.setItem(side === 'left' ? 'cs.fr.leftW' : 'cs.fr.rightW', String(side === 'left' ? leftWidth : rightWidth));
        } catch (_e) {}
      }
      handle.addEventListener('pointermove', onMove);
      handle.addEventListener('pointerup', onUp);
    });
  }
  _wireResizer(aiResizerL, 'left');
  _wireResizer(aiResizerR, 'right');

  toggleLeftBtn.addEventListener('click', function () {
    leftOpen = !leftOpen;
    try { localStorage.setItem('cs.fr.leftOpen', leftOpen ? '1' : '0'); } catch (_e) {}
    _applyPaneState();
  });
  toggleRightBtn.addEventListener('click', function () {
    rightOpen = !rightOpen;
    try { localStorage.setItem('cs.fr.rightOpen', rightOpen ? '1' : '0'); } catch (_e) {}
    _applyPaneState();
  });

  function _switchFriendsTab(name) {
    activeTab = name;
    Object.keys(tabPanels).forEach(function (k) {
      tabPanels[k].hidden = (k !== name);
      if (tabBtns[k]) {
        tabBtns[k].className = (k === name) ? 'btn primary sm' : 'btn sm';
        tabBtns[k].setAttribute('aria-selected', String(k === name));
      }
    });
    if (name === 'ai' && typeof aiPaneLeft !== 'undefined') aiPaneLeft.insertBefore(tabBar, aiPaneLeft.firstChild);
    if (name === 'friends' && typeof friendsRail !== 'undefined') friendsRail.insertBefore(tabBar, friendsRail.firstChild);
    if (name === 'groups' && typeof groupsRail !== 'undefined') groupsRail.insertBefore(tabBar, groupsRail.firstChild);
    _applyPaneState();
  }

  [
    ['ai', 'AI Groups'],
    ['friends', 'Friends'],
    ['groups', 'Friend Groups']
  ].forEach(function (pair) {
    var tb = _fEl('button', pair[1], pair[0] === activeTab ? 'btn primary sm' : 'btn sm');
    tb.type = 'button';
    tb.setAttribute('role', 'tab');
    tb.setAttribute('aria-selected', String(pair[0] === activeTab));
    tb.addEventListener('click', function () { _switchFriendsTab(pair[0]); });
    tabBtns[pair[0]] = tb;
    tabBar.appendChild(tb);
  });
  // Remove hide/show buttons so chat runs all the way to the top; put 3 tabs inside the left panel
  topBarLeft.appendChild(tabBar);
  toggleLeftBtn.hidden = true;
  toggleRightBtn.hidden = true;
  leftOpen = true;
  rightOpen = true;
  aiPaneLeft.insertBefore(tabBar, aiPaneLeft.firstChild);

  var panelFriends = _fEl('div', null);
  var panelGroups = _fEl('div', null);
  var panelAi = _fEl('div', null);
  tabPanels.friends = panelFriends;
  tabPanels.groups = panelGroups;
  tabPanels.ai = panelAi;
  container.appendChild(panelAi);
  container.appendChild(panelFriends);
  container.appendChild(panelGroups);
  _switchFriendsTab('ai');

  var inviteSec = _fEl('div', null, 'sec');
  var inviteRow = _fEl('div', null, 'friends-invite-row');
  var nameInput = document.createElement('input');
  nameInput.type = 'text';
  nameInput.className = 'field';
  nameInput.placeholder = 'Friend name';
  nameInput.setAttribute('aria-label', 'Friend name');
  var inviteBtn = _fEl('button', 'Create invite', 'btn primary');
  inviteBtn.type = 'button';

  var inviteBox = _fEl('div', null, 'friend-invite-box');
  inviteBox.hidden = true;
  var inviteOut = _fEl('pre', '', 'friend-invite-out');
  var copyRow = _fEl('div', null, 'pd-btns');
  var copyBtn = _fEl('button', 'Copy invite', 'btn sm');
  copyBtn.type = 'button';
  var copyMsg = _fEl('span', '', 'muted small');
  copyBtn.addEventListener('click', function () {
    if (!inviteOut.textContent) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(inviteOut.textContent).then(function () {
        copyMsg.textContent = 'Copied.';
      }).catch(function () {
        copyMsg.textContent = 'Select and copy the invite above.';
      });
    } else {
      copyMsg.textContent = 'Select and copy the invite above.';
    }
  });
  copyRow.appendChild(copyBtn);
  copyRow.appendChild(copyMsg);
  inviteBox.appendChild(inviteOut);
  inviteBox.appendChild(copyRow);

  var statusLine = _fEl('div', '', 'pl-msg');
  statusLine.setAttribute('role', 'status');
  statusLine.setAttribute('aria-live', 'polite');

  inviteBtn.addEventListener('click', function () {
    statusLine.textContent = '';
    copyMsg.textContent = '';
    inviteBtn.disabled = true;
    fetch('/api/friends/invite', {
      method: 'POST',
      headers: _fHeaders(),
      body: JSON.stringify({ name: nameInput.value || 'Friend' })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) {
        inviteBtn.disabled = false;
        if (!r.ok) { statusLine.textContent = body.detail || 'Could not create invite.'; return; }
        inviteOut.textContent = body.invite || '';
        inviteBox.hidden = !inviteOut.textContent;
        nameInput.value = '';
        if (body.friend_id) selectedFriendId = Number(body.friend_id);
        loadList();
      });
    }).catch(function () {
      inviteBtn.disabled = false;
      statusLine.textContent = 'Could not create invite.';
    });
  });

  inviteRow.appendChild(nameInput);
  inviteRow.appendChild(inviteBtn);
  inviteSec.appendChild(inviteRow);
  inviteSec.appendChild(inviteBox);
  inviteSec.appendChild(statusLine);

  var listWrap = _fEl('div', null, 'friends-list');
  var detailWrap = _fEl('div', null, 'friends-detail');
  detailWrap.hidden = true;
  var friendsGrid = _fEl('div', null, 'friends-ws-2');
  var friendsRail = _fEl('div', null, 'friends-rail');
  friendsRail.appendChild(listWrap);
  friendsRail.appendChild(inviteSec);
  var friendsMain = _fEl('div', null, 'friends-main');
  friendsMain.appendChild(detailWrap);
  friendsGrid.appendChild(friendsRail);
  friendsGrid.appendChild(friendsMain);
  panelFriends.appendChild(friendsGrid);

  function updateFriendPillSelection() {
    var btns = listWrap.querySelectorAll('button.friend-pill');
    btns.forEach(function (b) {
      b.setAttribute('aria-pressed', String(Number(b.dataset.friendId) === Number(selectedFriendId)));
    });
  }

  function updateGroupPillSelection() {
    var btns = groupListWrap.querySelectorAll('button.friend-pill');
    btns.forEach(function (b) {
      b.setAttribute('aria-pressed', String(Number(b.dataset.groupId) === Number(selectedGroupId)));
    });
  }

  function loadDetail(fid) {
    selectedFriendId = Number(fid);
    updateFriendPillSelection();
    var seq = ++friendDetailSeq;
    detailWrap.hidden = false;
    if (!detailWrap.firstChild) {
      detailWrap.appendChild(_fEl('p', 'Loading...', 'muted'));
    }
    fetch('/api/friends/' + encodeURIComponent(fid), { cache: 'no-store' }).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (d) {
      if (seq !== friendDetailSeq) return;
      if (!d) {
        detailWrap.textContent = '';
        detailWrap.appendChild(_fEl('p', 'Could not load friend details.', 'muted'));
        return;
      }
      detailWrap.textContent = '';
      var f = d.friend || {};
      var head = _fEl('div', null, 'friends-detail-head');
      var titleBox = _fEl('div', null, 'friends-detail-title');
      titleBox.appendChild(_fEl('h3', f.name || 'Friend'));
      titleBox.appendChild(_fEl('span', f.status || 'unknown', _statusTagCls(f.status)));
      head.appendChild(titleBox);

      var controls = _fEl('div', null, 'friends-controls');
      if (f.status === 'waiting') {
        var confirmBtn = _fEl('button', 'Confirm connection', 'btn primary sm');
        confirmBtn.type = 'button';
        confirmBtn.addEventListener('click', function () {
          confirmBtn.disabled = true;
          fetch('/api/friends/' + encodeURIComponent(fid) + '/confirm', {
            method: 'POST', headers: _fHeaders(), body: '{}'
          }).then(function () { loadList(); loadDetail(fid); });
        });
        controls.appendChild(confirmBtn);
      }
      var pauseBtn = _fEl('button', f.status === 'paused' ? 'Resume' : 'Pause', 'btn sm');
      pauseBtn.type = 'button';
      pauseBtn.addEventListener('click', function () {
        pauseBtn.disabled = true;
        fetch('/api/friends/' + encodeURIComponent(fid) + '/pause', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ paused: f.status !== 'paused' })
        }).then(function () { loadList(); loadDetail(fid); });
      });
      var discBtn = _fEl('button', 'Disconnect', 'btn sm');
      discBtn.type = 'button';
      discBtn.addEventListener('click', function () {
        discBtn.disabled = true;
        fetch('/api/friends/' + encodeURIComponent(fid) + '/disconnect', {
          method: 'POST', headers: _fHeaders(), body: '{}'
        }).then(function () { loadList(); loadDetail(fid); });
      });
      controls.appendChild(pauseBtn);
      controls.appendChild(discBtn);
      head.appendChild(controls);
      detailWrap.appendChild(head);

      if (f.paused_reason) {
        detailWrap.appendChild(_fEl('p', f.paused_reason, 'muted small'));
      }

      // Shared chat
      var chatSec = _fEl('div', null, 'friends-subsec');
      chatSec.appendChild(_fEl('h4', 'Shared chat'));
      var chatBox = _fEl('div', null, 'friends-chat-box');
      var summaries = [];
      var shownMsgs = 0;
      (d.messages || []).forEach(function (m) {
        if (m.direction === 'summary') { summaries.push(m); return; }
        if (m.direction === 'held') return;
        shownMsgs++;
        var who = m.direction === 'in'
          ? (m.author === 'ai' ? f.name + "'s AI" : f.name)
          : (m.author === 'ai' ? 'My AI' : 'Me');
        var bubble = _fEl('div', null, 'fmsg ' + (m.direction === 'out' ? 'out' : 'in'));
        bubble.appendChild(_fEl('div', who, 'fmsg-who'));
        bubble.appendChild(_fEl('div', m.text || '', 'fmsg-text'));
        chatBox.appendChild(bubble);
      });
      if (!shownMsgs) {
        chatBox.appendChild(_fEl('p', 'No messages yet.', 'muted small'));
      }
      chatSec.appendChild(chatBox);

      var sendRow = _fEl('div', null, 'friends-send-row');
      var msgInput = document.createElement('input');
      msgInput.type = 'text';
      msgInput.className = 'field';
      var isActive = f.status === 'active';
      msgInput.placeholder = isActive ? 'Write a message...' : 'Confirm connection before sending messages';
      msgInput.setAttribute('aria-label', 'Message to ' + (f.name || 'friend'));
      msgInput.disabled = !isActive;
      var sendBtn = _fEl('button', 'Send', 'btn primary');
      sendBtn.type = 'button';
      sendBtn.disabled = !isActive;
      var sendMsg = _fEl('div', '', 'pl-msg');
      sendMsg.setAttribute('role', 'status');
      sendMsg.setAttribute('aria-live', 'polite');

      function doSend() {
        if (!isActive || !msgInput.value.trim()) return;
        sendMsg.textContent = '';
        sendBtn.disabled = true;
        fetch('/api/friends/' + encodeURIComponent(fid) + '/send', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ text: msgInput.value })
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (body) {
            sendBtn.disabled = false;
            if (!r.ok || body.ok === false) {
              sendMsg.textContent = body.detail || body.status || 'Could not send message.';
              return;
            }
            msgInput.value = '';
            loadDetail(fid);
          });
        }).catch(function () {
          sendBtn.disabled = false;
          sendMsg.textContent = 'Could not send message.';
        });
      }
      sendBtn.addEventListener('click', doSend);
      msgInput.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') { ev.preventDefault(); doSend(); }
      });
      sendRow.appendChild(msgInput);
      sendRow.appendChild(sendBtn);
      chatSec.appendChild(sendRow);
      chatSec.appendChild(sendMsg);
      detailWrap.appendChild(chatSec);

      if (summaries.length) {
        var sumSec = _fEl('div', null, 'friends-subsec');
        sumSec.appendChild(_fEl('h4', 'Private summaries'));
        var sumList = _fEl('div', null, 'friends-summary-list');
        summaries.forEach(function (sm) {
          sumList.appendChild(_fEl('div', sm.text || '', 'muted small'));
        });
        sumSec.appendChild(sumList);
        detailWrap.appendChild(sumSec);
      }

      // Sharing rules
      var rulesSec = _fEl('div', null, 'friends-subsec');
      rulesSec.appendChild(_fEl('h4', 'Sharing rules'));
      var rules = d.rules || {};
      Object.keys(rules).forEach(function (topic) {
        var dec = rules[topic];
        var row = _fEl('div', null, 'friend-rule-row');
        var label = _fEl('div', null, 'friend-rule-label');
        label.appendChild(_fEl('span', _ruleLabel(topic)));
        label.appendChild(_fEl('span', dec, _ruleTagCls(dec)));
        row.appendChild(label);
        if (topic !== 'other') {
          var btnGroup = _fEl('div', null, 'friend-rule-btns');
          ['share', 'ask', 'never'].forEach(function (choice) {
            var b = _fEl('button', choice, 'btn sm');
            b.type = 'button';
            b.setAttribute('aria-pressed', String(dec === choice));
            b.addEventListener('click', function () {
              b.disabled = true;
              fetch('/api/friends/' + encodeURIComponent(fid) + '/rule', {
                method: 'POST', headers: _fHeaders(), body: JSON.stringify({ topic: topic, decision: choice })
              }).then(function () { loadDetail(fid); });
            });
            btnGroup.appendChild(b);
          });
          row.appendChild(btnGroup);
        }
        rulesSec.appendChild(row);
      });
      var noteWrap = _fEl('div', null, 'friends-subsec');
      noteWrap.appendChild(_fEl('h4', 'Custom sharing note'));
      noteWrap.appendChild(_fEl('p', 'Describe custom conditions in your own words (e.g. only share COMP2011 grades, or free times after 3pm).', 'muted small'));
      var noteTa = document.createElement('textarea');
      noteTa.className = 'field';
      noteTa.rows = 2;
      noteTa.maxLength = 400;
      noteTa.style.width = '100%';
      noteTa.style.height = 'auto';
      noteTa.style.minHeight = '72px';
      noteTa.style.padding = '10px 14px';
      noteTa.style.resize = 'vertical';
      noteTa.placeholder = 'Optional custom rule in your own words (e.g. only share COMP2011 grades, or free times after 3pm)';
      noteTa.setAttribute('aria-label', 'Custom sharing note for ' + (f.name || 'friend'));
      noteTa.value = d.sharing_note || '';
      var noteRow = _fEl('div', null, 'pd-btns');
      noteRow.style.marginTop = '8px';
      var noteSaveBtn = _fEl('button', 'Save note', 'btn sm');
      noteSaveBtn.type = 'button';
      var noteMsg = _fEl('span', '', 'muted small');
      noteSaveBtn.addEventListener('click', function () {
        noteSaveBtn.disabled = true;
        noteMsg.textContent = '';
        fetch('/api/friends/' + encodeURIComponent(fid) + '/sharing-note', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ note: noteTa.value })
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (body) {
            noteSaveBtn.disabled = false;
            if (!r.ok) { noteMsg.textContent = body.detail || 'Could not save note.'; return; }
            noteTa.value = body.sharing_note || '';
            noteMsg.textContent = body.message || 'Saved.';
          });
        }).catch(function () {
          noteSaveBtn.disabled = false;
          noteMsg.textContent = 'Could not save note.';
        });
      });
      noteRow.appendChild(noteSaveBtn);
      noteRow.appendChild(noteMsg);
      noteWrap.appendChild(noteTa);
      noteWrap.appendChild(noteRow);
      rulesSec.appendChild(noteWrap);
      detailWrap.appendChild(_fDetails('Privacy & sharing rules', rulesSec));

      // Held drafts
      var heldSec = _fEl('div', null, 'friends-subsec');
      heldSec.appendChild(_fEl('h4', 'Held drafts'));
      var held = d.held || [];
      if (!held.length) {
        heldSec.appendChild(_fEl('p', 'No held drafts waiting for approval.', 'muted small'));
      }
      held.forEach(function (h) {
        var hRow = _fEl('div', null, 'friend-held-row');
        var ta = document.createElement('textarea');
        ta.className = 'field';
        ta.rows = 3;
        ta.value = h.text || '';
        var acts = _fEl('div', null, 'pd-btns');
        var confirmSlot = _fEl('div', null, 'pd-btns');
        confirmSlot.hidden = true;
        var sendDraftBtn = _fEl('button', 'Edit & Send', 'btn sm');
        sendDraftBtn.type = 'button';
        sendDraftBtn.addEventListener('click', function () {
          statusLine.textContent = '';
          sendDraftBtn.disabled = true;
          fetch('/api/friends/' + encodeURIComponent(fid) + '/held/' + encodeURIComponent(h.id) + '/propose', {
            method: 'POST', headers: _fHeaders(), body: JSON.stringify({ text: ta.value })
          }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (prop) {
              sendDraftBtn.disabled = false;
              if (!r.ok) { statusLine.textContent = prop.detail || 'Could not sign draft.'; return; }
              confirmSlot.textContent = '';
              confirmSlot.hidden = false;
              var approveBtn = _fEl('button', 'Confirm Send', 'btn primary sm');
              approveBtn.type = 'button';
              approveBtn.addEventListener('click', function () {
                approveBtn.disabled = true;
                fetch('/api/approvals/confirm', {
                  method: 'POST',
                  headers: _fHeaders(),
                  body: JSON.stringify({
                    token_id: prop.token_id,
                    signature: prop.signature,
                    action_type: prop.action_type,
                    target: prop.target,
                    arguments: prop.arguments,
                    diff_acknowledged: true
                  })
                }).then(function (ar) {
                  if (!ar.ok) {
                    approveBtn.disabled = false;
                    statusLine.textContent = 'Approval failed or expired.';
                    return;
                  }
                  loadDetail(fid);
                }).catch(function () {
                  approveBtn.disabled = false;
                  statusLine.textContent = 'Approval failed or expired.';
                });
              });
              confirmSlot.appendChild(_fEl('span', 'Review exact text above, then confirm:', 'muted small'));
              confirmSlot.appendChild(approveBtn);
            });
          }).catch(function () {
            sendDraftBtn.disabled = false;
            statusLine.textContent = 'Could not sign draft.';
          });
        });
        var dropBtn = _fEl('button', 'Drop', 'btn sm');
        dropBtn.type = 'button';
        dropBtn.addEventListener('click', function () {
          dropBtn.disabled = true;
          fetch('/api/friends/' + encodeURIComponent(fid) + '/held/' + encodeURIComponent(h.id) + '/drop', {
            method: 'POST', headers: _fHeaders(), body: '{}'
          }).then(function () { loadDetail(fid); });
        });
        acts.appendChild(sendDraftBtn);
        acts.appendChild(dropBtn);
        hRow.appendChild(ta);
        hRow.appendChild(acts);
        hRow.appendChild(confirmSlot);
        heldSec.appendChild(hRow);
      });
      detailWrap.appendChild(heldSec);

      // Shared plan
      var planSec = _fEl('div', null, 'friends-subsec');
      planSec.appendChild(_fEl('h4', 'Shared plan'));
      var plans = d.plans || [];
      if (!plans.length) {
        planSec.appendChild(_fEl('p', 'No shared plans yet.', 'muted small'));
      }
      plans.forEach(function (p) {
        var pRow = _fEl('div', null, 'friend-plan-row');
        pRow.appendChild(_fEl('span', p.title + ' \u2014 ' + (p.when_at || 'no time') + ' (' + p.status + ')'));
        if (p.status === 'proposed' && !p.local_confirmed) {
          var cpBtn = _fEl('button', 'Confirm plan', 'btn primary sm');
          cpBtn.type = 'button';
          cpBtn.addEventListener('click', function () {
            cpBtn.disabled = true;
            fetch('/api/friends/' + encodeURIComponent(fid) + '/plans/' + encodeURIComponent(p.id) + '/confirm', {
              method: 'POST', headers: _fHeaders(), body: '{}'
            }).then(function () { loadDetail(fid); });
          });
          pRow.appendChild(cpBtn);
        }
        planSec.appendChild(pRow);
      });
      detailWrap.appendChild(planSec);
    }).catch(function () {
      if (seq !== friendDetailSeq) return;
      detailWrap.textContent = '';
      detailWrap.appendChild(_fEl('p', 'Could not load friend details.', 'muted'));
    });
  }

  // Friend Groups section
  var groupsSection = _fEl('div', null, 'sec friend-groups-section');
  groupsSection.appendChild(_fEl('h2', 'Friend Groups'));
  groupsSection.appendChild(
    _fEl('p', 'Create groups from already-connected friends. Each topic follows the strictest member rule (never > ask > share).', 'muted small')
  );
  var groupStatusLine = _fEl('div', '', 'pl-msg');
  groupStatusLine.setAttribute('role', 'status');
  groupStatusLine.setAttribute('aria-live', 'polite');
  var groupCreateRow = _fEl('div', null, 'friend-group-create-row');
  var groupNameInput = document.createElement('input');
  groupNameInput.type = 'text';
  groupNameInput.className = 'field';
  groupNameInput.placeholder = 'Group name';
  groupNameInput.setAttribute('aria-label', 'Group name');
  var groupMembersBox = _fEl('div', null, 'friend-group-member-picks');
  var groupCreateBtn = _fEl('button', 'Create group', 'btn primary');
  groupCreateBtn.type = 'button';
  var groupListWrap = _fEl('div', null, 'friend-groups-list');
  var groupDetailWrap = _fEl('div', null, 'friend-group-detail');
  groupDetailWrap.hidden = true;

  function renderMemberCheckboxes() {
    groupMembersBox.textContent = '';
    if (!cachedFriends.length) {
      groupMembersBox.appendChild(_fEl('span', 'Connect friends first to add them to a group.', 'muted small'));
      return;
    }
    cachedFriends.forEach(function (f) {
      var lbl = document.createElement('label');
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.value = String(f.id);
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(f.name + ' (' + f.status + ')'));
      groupMembersBox.appendChild(lbl);
    });
  }

  groupCreateBtn.addEventListener('click', function () {
    groupStatusLine.textContent = '';
    var chosen = [];
    groupMembersBox.querySelectorAll('input[type="checkbox"]:checked').forEach(function (cb) {
      chosen.push(Number(cb.value));
    });
    if (!groupNameInput.value.trim() || !chosen.length) {
      groupStatusLine.textContent = 'Enter a group name and select at least one friend.';
      return;
    }
    groupCreateBtn.disabled = true;
    fetch('/api/friend-groups', {
      method: 'POST',
      headers: _fHeaders(),
      body: JSON.stringify({ name: groupNameInput.value.trim(), member_ids: chosen })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) {
        groupCreateBtn.disabled = false;
        if (!r.ok) { groupStatusLine.textContent = body.detail || 'Could not create group.'; return; }
        groupNameInput.value = '';
        if (body.group && body.group.id) selectedGroupId = Number(body.group.id);
        loadGroups();
      });
    }).catch(function () {
      groupCreateBtn.disabled = false;
      groupStatusLine.textContent = 'Could not create group.';
    });
  });

  groupCreateRow.appendChild(groupNameInput);
  groupCreateRow.appendChild(groupCreateBtn);
  groupsSection.appendChild(groupCreateRow);
  groupsSection.appendChild(groupMembersBox);
  groupsSection.appendChild(groupStatusLine);
  var groupsGrid = _fEl('div', null, 'friends-ws-2');
  var groupsRail = _fEl('div', null, 'friends-rail');
  groupsRail.appendChild(groupListWrap);
  groupsRail.appendChild(groupsSection);
  var groupsMain = _fEl('div', null, 'friends-main');
  groupsMain.appendChild(groupDetailWrap);
  groupsGrid.appendChild(groupsRail);
  groupsGrid.appendChild(groupsMain);
  panelGroups.appendChild(groupsGrid);

  function loadGroupDetail(gid) {
    selectedGroupId = Number(gid);
    updateGroupPillSelection();
    var seq = ++groupDetailSeq;
    groupDetailWrap.hidden = false;
    if (!groupDetailWrap.firstChild) {
      groupDetailWrap.appendChild(_fEl('p', 'Loading...', 'muted'));
    }
    fetch('/api/friend-groups/' + encodeURIComponent(gid), { cache: 'no-store' }).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (d) {
      if (seq !== groupDetailSeq) return;
      if (!d) {
        groupDetailWrap.textContent = '';
        groupDetailWrap.appendChild(_fEl('p', 'Could not load group details.', 'muted'));
        return;
      }
      groupDetailWrap.textContent = '';
      var g = d.group || {};
      var head = _fEl('div', null, 'friends-detail-head');
      var titleBox = _fEl('div', null, 'friends-detail-title');
      titleBox.appendChild(_fEl('h3', g.name || 'Group'));
      titleBox.appendChild(_fEl('span', g.status || 'unknown', _statusTagCls(g.status)));
      head.appendChild(titleBox);

      var controls = _fEl('div', null, 'friends-controls');
      var pauseBtn = _fEl('button', g.status === 'paused' ? 'Resume group' : 'Pause group', 'btn sm');
      pauseBtn.type = 'button';
      pauseBtn.addEventListener('click', function () {
        pauseBtn.disabled = true;
        fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/pause', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ paused: g.status !== 'paused' })
        }).then(function () { loadGroups(); loadGroupDetail(gid); });
      });
      var meetBtn = _fEl('button', 'Propose meeting time', 'btn sm');
      meetBtn.type = 'button';
      meetBtn.addEventListener('click', function () {
        meetBtn.disabled = true;
        fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/propose-meeting', {
          method: 'POST', headers: _fHeaders(), body: '{}'
        }).then(function () { loadGroupDetail(gid); });
      });
      controls.appendChild(pauseBtn);
      controls.appendChild(meetBtn);
      head.appendChild(controls);
      groupDetailWrap.appendChild(head);

      if (g.paused_reason) {
        groupDetailWrap.appendChild(_fEl('p', 'Paused: ' + g.paused_reason, 'muted small'));
      }

      var memSec = _fEl('div', null, 'friends-subsec');
      memSec.appendChild(_fEl('h4', 'Members'));
      var memNames = (d.members || []).map(function (m) { return m.name + ' (' + m.status + ')'; });
      memSec.appendChild(_fEl('p', memNames.length ? memNames.join(', ') : 'No members', 'muted small'));
      groupDetailWrap.appendChild(memSec);

      var ruleSec = _fEl('div', null, 'friends-subsec');
      ruleSec.appendChild(_fEl('h4', 'Effective group rules (strictest member wins)'));
      var grules = d.rules || {};
      Object.keys(grules).forEach(function (topic) {
        var rRow = _fEl('div', null, 'friend-rule-row');
        var lbl = _fEl('div', null, 'friend-rule-label');
        lbl.appendChild(_fEl('span', _ruleLabel(topic)));
        lbl.appendChild(_fEl('span', grules[topic], _ruleTagCls(grules[topic])));
        rRow.appendChild(lbl);
        ruleSec.appendChild(rRow);
      });
      groupDetailWrap.appendChild(ruleSec);

      var chatSec = _fEl('div', null, 'friends-subsec');
      chatSec.appendChild(_fEl('h4', 'Group chat'));
      var chatBox = _fEl('div', null, 'friends-chat-box');
      var summaries = [];
      var shownMsgs = 0;
      (d.messages || []).forEach(function (m) {
        if (m.direction === 'summary') { summaries.push(m); return; }
        if (m.direction === 'held') return;
        shownMsgs++;
        var who = m.direction === 'in'
          ? ((m.sender_name || 'Member') + (m.author === 'ai' ? "'s AI" : ''))
          : (m.author === 'ai' ? 'My AI' : 'Me');
        var bubble = _fEl('div', null, 'fmsg ' + (m.direction === 'out' ? 'out' : 'in'));
        bubble.appendChild(_fEl('div', who, 'fmsg-who'));
        bubble.appendChild(_fEl('div', m.text || '', 'fmsg-text'));
        chatBox.appendChild(bubble);
      });
      if (!shownMsgs) {
        chatBox.appendChild(_fEl('p', 'No group messages yet.', 'muted small'));
      }
      chatSec.appendChild(chatBox);

      var sendRow = _fEl('div', null, 'friends-send-row');
      var msgInput = document.createElement('input');
      msgInput.type = 'text';
      msgInput.className = 'field';
      msgInput.placeholder = 'Write a group message...';
      msgInput.setAttribute('aria-label', 'Message to group ' + (g.name || ''));
      var sendBtn = _fEl('button', 'Send to group', 'btn primary');
      sendBtn.type = 'button';
      var gSendMsg = _fEl('div', '', 'pl-msg');
      gSendMsg.setAttribute('role', 'status');
      gSendMsg.setAttribute('aria-live', 'polite');

      function doGroupSend() {
        if (!msgInput.value.trim()) return;
        gSendMsg.textContent = '';
        sendBtn.disabled = true;
        fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/send', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ text: msgInput.value })
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (body) {
            sendBtn.disabled = false;
            if (!r.ok || body.ok === false) {
              gSendMsg.textContent = body.detail || body.status || 'Could not send group message.';
              return;
            }
            msgInput.value = '';
            loadGroupDetail(gid);
          });
        }).catch(function () {
          sendBtn.disabled = false;
          gSendMsg.textContent = 'Could not send group message.';
        });
      }
      sendBtn.addEventListener('click', doGroupSend);
      msgInput.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') { ev.preventDefault(); doGroupSend(); }
      });
      sendRow.appendChild(msgInput);
      sendRow.appendChild(sendBtn);
      chatSec.appendChild(sendRow);
      chatSec.appendChild(gSendMsg);
      groupDetailWrap.appendChild(chatSec);

      if (summaries.length) {
        var sumSec = _fEl('div', null, 'friends-subsec');
        sumSec.appendChild(_fEl('h4', 'Private group summaries'));
        var sumList = _fEl('div', null, 'friends-summary-list');
        summaries.forEach(function (sm) {
          sumList.appendChild(_fEl('div', sm.text || '', 'muted small'));
        });
        sumSec.appendChild(sumList);
        groupDetailWrap.appendChild(sumSec);
      }

      var heldSec = _fEl('div', null, 'friends-subsec');
      heldSec.appendChild(_fEl('h4', 'Held group drafts'));
      var gHeld = d.held || [];
      if (!gHeld.length) {
        heldSec.appendChild(_fEl('p', 'No held group drafts waiting for approval.', 'muted small'));
      }
      gHeld.forEach(function (h) {
        var hRow = _fEl('div', null, 'friend-held-row');
        var ta = document.createElement('textarea');
        ta.className = 'field';
        ta.rows = 3;
        ta.value = h.text || '';
        var acts = _fEl('div', null, 'pd-btns');
        var confirmSlot = _fEl('div', null, 'pd-btns');
        confirmSlot.hidden = true;
        var sendDraftBtn = _fEl('button', 'Edit & Send', 'btn sm');
        sendDraftBtn.type = 'button';
        sendDraftBtn.addEventListener('click', function () {
          groupStatusLine.textContent = '';
          sendDraftBtn.disabled = true;
          fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/held/' + encodeURIComponent(h.id) + '/propose', {
            method: 'POST', headers: _fHeaders(), body: JSON.stringify({ text: ta.value })
          }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (prop) {
              sendDraftBtn.disabled = false;
              if (!r.ok) { groupStatusLine.textContent = prop.detail || 'Could not sign group draft.'; return; }
              confirmSlot.textContent = '';
              confirmSlot.hidden = false;
              var approveBtn = _fEl('button', 'Confirm Send', 'btn primary sm');
              approveBtn.type = 'button';
              approveBtn.addEventListener('click', function () {
                approveBtn.disabled = true;
                fetch('/api/approvals/confirm', {
                  method: 'POST',
                  headers: _fHeaders(),
                  body: JSON.stringify({
                    token_id: prop.token_id,
                    signature: prop.signature,
                    action_type: prop.action_type,
                    target: prop.target,
                    arguments: prop.arguments,
                    diff_acknowledged: true
                  })
                }).then(function (ar) {
                  if (!ar.ok) {
                    approveBtn.disabled = false;
                    groupStatusLine.textContent = 'Approval failed or expired.';
                    return;
                  }
                  loadGroupDetail(gid);
                }).catch(function () {
                  approveBtn.disabled = false;
                  groupStatusLine.textContent = 'Approval failed or expired.';
                });
              });
              confirmSlot.appendChild(_fEl('span', 'Review exact text above, then confirm:', 'muted small'));
              confirmSlot.appendChild(approveBtn);
            });
          }).catch(function () {
            sendDraftBtn.disabled = false;
            groupStatusLine.textContent = 'Could not sign group draft.';
          });
        });
        var dropBtn = _fEl('button', 'Drop', 'btn sm');
        dropBtn.type = 'button';
        dropBtn.addEventListener('click', function () {
          dropBtn.disabled = true;
          fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/held/' + encodeURIComponent(h.id) + '/drop', {
            method: 'POST', headers: _fHeaders(), body: '{}'
          }).then(function () { loadGroupDetail(gid); });
        });
        acts.appendChild(sendDraftBtn);
        acts.appendChild(dropBtn);
        hRow.appendChild(ta);
        hRow.appendChild(acts);
        hRow.appendChild(confirmSlot);
        heldSec.appendChild(hRow);
      });
      groupDetailWrap.appendChild(heldSec);

      var planSec = _fEl('div', null, 'friends-subsec');
      planSec.appendChild(_fEl('h4', 'Shared group plans'));
      var gPlans = d.plans || [];
      if (!gPlans.length) {
        planSec.appendChild(_fEl('p', 'No shared group plans yet.', 'muted small'));
      }
      gPlans.forEach(function (p) {
        var pRow = _fEl('div', null, 'friend-plan-row');
        pRow.appendChild(_fEl('span', p.title + ' \u2014 ' + (p.when_at || 'no time') + ' (' + p.status + ')'));
        if (p.status === 'proposed' && !p.local_confirmed) {
          var cpBtn = _fEl('button', 'Confirm plan', 'btn primary sm');
          cpBtn.type = 'button';
          cpBtn.addEventListener('click', function () {
            cpBtn.disabled = true;
            fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/plans/' + encodeURIComponent(p.id) + '/confirm', {
              method: 'POST', headers: _fHeaders(), body: '{}'
            }).then(function () { loadGroupDetail(gid); });
          });
          pRow.appendChild(cpBtn);
        }
        planSec.appendChild(pRow);
      });
      groupDetailWrap.appendChild(planSec);
    }).catch(function () {
      if (seq !== groupDetailSeq) return;
      groupDetailWrap.textContent = '';
      groupDetailWrap.appendChild(_fEl('p', 'Could not load group details.', 'muted'));
    });
  }

  function loadGroups() {
    groupListWrap.textContent = '';
    fetch('/api/friend-groups', { cache: 'no-store' }).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (d) {
      if (!d) return;
      var groups = d.groups || [];
      cachedGroups = groups;
      groupListWrap.textContent = '';
      if (!groups.length) {
        selectedGroupId = null;
        groupDetailWrap.hidden = true;
        groupDetailWrap.textContent = '';
        groupListWrap.appendChild(_fEl('p', 'No friend groups yet.', 'muted small'));
        return;
      }
      groups.forEach(function (g) {
        var b = _fEl('button', null, 'btn friend-pill');
        b.type = 'button';
        b.dataset.groupId = String(g.id);
        b.appendChild(_fEl('span', g.name));
        b.appendChild(_fEl('span', g.status + ', ' + (g.members ? g.members.length : 0) + ' members', _statusTagCls(g.status)));
        b.addEventListener('click', function () { loadGroupDetail(g.id); });
        groupListWrap.appendChild(b);
      });
      var hasSelected = groups.some(function (g) { return Number(g.id) === Number(selectedGroupId); });
      if (hasSelected) {
        updateGroupPillSelection();
        loadGroupDetail(selectedGroupId);
      } else {
        selectedGroupId = null;
        groupDetailWrap.hidden = true;
        groupDetailWrap.textContent = '';
      }
    });
  }

  function loadList() {
    fetch('/api/friends', { cache: 'no-store' }).then(function (r) {
      if (!r.ok) { statusLine.textContent = 'Friends is unavailable right now.'; return null; }
      return r.json();
    }).then(function (d) {
      if (!d) return;
      statusLine.textContent = '';
      var friends = d.friends || [];
      cachedFriends = friends;
      renderMemberCheckboxes();
      listWrap.textContent = '';
      if (!friends.length) {
        selectedFriendId = null;
        detailWrap.hidden = true;
        detailWrap.textContent = '';
        listWrap.appendChild(_fEl('p', 'No friends connected yet.', 'muted small'));
        return;
      }
      friends.forEach(function (f) {
        var b = _fEl('button', null, 'btn friend-pill');
        b.type = 'button';
        b.dataset.friendId = String(f.id);
        b.appendChild(_fEl('span', f.name));
        b.appendChild(_fEl('span', f.status, _statusTagCls(f.status)));
        b.addEventListener('click', function () { loadDetail(f.id); });
        listWrap.appendChild(b);
      });
      var hasSelected = friends.some(function (f) { return Number(f.id) === Number(selectedFriendId); });
      if (hasSelected) {
        updateFriendPillSelection();
        loadDetail(selectedFriendId);
      } else {
        loadDetail(friends[0].id);
      }
    }).catch(function () {
      statusLine.textContent = 'Friends is unavailable right now.';
    });
  }

  // ------------------------------------------------------------ AI Groups (Claude Duet, Meta Muse, stand-ins)
  var aiSection = _fEl('div', null, 'sec');
  aiSection.appendChild(_fEl('h2', 'AI Groups'));
  aiSection.appendChild(
    _fEl('p', 'Host a group chat on this PC with your Local AI and outside AIs (such as Claude Duet and Meta Muse) over MCP.', 'muted small')
  );
  var aiStatusLine = _fEl('div', '', 'pl-msg');
  aiStatusLine.setAttribute('role', 'status');
  aiStatusLine.setAttribute('aria-live', 'polite');

  var aiCreateRow = _fEl('div', null, 'friend-group-create-row');
  var aiGroupNameInput = document.createElement('input');
  aiGroupNameInput.type = 'text';
  aiGroupNameInput.className = 'field';
  aiGroupNameInput.placeholder = 'New AI group name';
  aiGroupNameInput.setAttribute('aria-label', 'New AI group name');
  var aiCreateBtn = _fEl('button', 'New AI group', 'btn primary');
  aiCreateBtn.type = 'button';
  aiCreateRow.appendChild(aiGroupNameInput);
  aiCreateRow.appendChild(aiCreateBtn);

  var aiHostRow = _fEl('div', null, 'friend-group-create-row');
  var aiHostInput = document.createElement('input');
  aiHostInput.type = 'text';
  aiHostInput.className = 'field';
  aiHostInput.placeholder = 'Tailscale host (e.g. my-pc.tailnet.ts.net)';
  aiHostInput.setAttribute('aria-label', 'Tailscale host name');
  var aiHostSaveBtn = _fEl('button', 'Save host', 'btn sm');
  aiHostSaveBtn.type = 'button';
  aiHostRow.appendChild(aiHostInput);
  aiHostRow.appendChild(aiHostSaveBtn);

  var aiSetupInfo = _fEl('div', null, 'muted small');
  var aiGroupListWrap = _fEl('div', null, 'friend-groups-list');
  var aiGroupDetailWrap = _fEl('div', null, 'friend-group-detail');
  aiGroupDetailWrap.hidden = true;

  var selectedAiGroupId = null;
  var aiGroupDetailSeq = 0;

  aiCreateBtn.addEventListener('click', function () {
    aiStatusLine.textContent = '';
    var nm = aiGroupNameInput.value.trim();
    if (!nm) { aiStatusLine.textContent = 'Enter a name for the AI group.'; return; }
    aiCreateBtn.disabled = true;
    fetch('/api/ai-groups', {
      method: 'POST', headers: _fHeaders(), body: JSON.stringify({ name: nm })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) {
        aiCreateBtn.disabled = false;
        if (!r.ok) { aiStatusLine.textContent = body.detail || 'Could not create AI group.'; return; }
        aiGroupNameInput.value = '';
        if (body.group && body.group.id) selectedAiGroupId = Number(body.group.id);
        loadAiGroups();
      });
    }).catch(function () {
      aiCreateBtn.disabled = false;
      aiStatusLine.textContent = 'Could not create AI group.';
    });
  });

  aiHostSaveBtn.addEventListener('click', function () {
    aiStatusLine.textContent = '';
    aiHostSaveBtn.disabled = true;
    fetch('/api/ai-groups/host', {
      method: 'POST', headers: _fHeaders(), body: JSON.stringify({ host: aiHostInput.value.trim() })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) {
        aiHostSaveBtn.disabled = false;
        if (!r.ok) { aiStatusLine.textContent = body.detail || 'Could not save host.'; return; }
        aiStatusLine.textContent = body.host ? ('Saved host: ' + body.host) : 'Cleared saved host.';
        loadAiGroups();
      });
    }).catch(function () {
      aiHostSaveBtn.disabled = false;
      aiStatusLine.textContent = 'Could not save host.';
    });
  });

  var aiTsCheckBtn = _fEl('button', 'Check Tailscale status', 'btn sm');
  aiTsCheckBtn.type = 'button';
  var aiTsPanel = _fEl('div', null, 'friend-held-row');
  aiTsPanel.hidden = true;
  aiTsCheckBtn.addEventListener('click', function () {
    aiTsCheckBtn.disabled = true;
    aiTsPanel.hidden = false;
    aiTsPanel.textContent = '';
    aiTsPanel.appendChild(_fEl('p', 'Checking Tailscale status (read-only)...', 'muted small'));
    fetch('/api/ai-groups/tailscale-status', { cache: 'no-store' }).then(function (r) {
      return r.json().catch(function () { return null; }).then(function (d) {
        aiTsCheckBtn.disabled = false;
        aiTsPanel.textContent = '';
        if (!r.ok || !d) {
          aiTsPanel.appendChild(_fEl('p', 'Could not check Tailscale status.', 'small'));
          return;
        }
        aiTsPanel.appendChild(_fEl('p', d.summary || '', 'small'));
        if (d.dns_name) {
          var hostUseRow = _fEl('div', null, 'pd-btns');
          hostUseRow.appendChild(_fEl('span', 'Detected host: ' + d.dns_name, 'muted small'));
          var useBtn = _fEl('button', 'Use host', 'btn sm');
          useBtn.type = 'button';
          useBtn.addEventListener('click', function () {
            aiHostInput.value = d.dns_name;
            aiStatusLine.textContent = 'Host filled — click Save host to store it.';
          });
          hostUseRow.appendChild(useBtn);
          aiTsPanel.appendChild(hostUseRow);
        }
        (d.steps || []).forEach(function (st) {
          var row = _fEl('div', null, 'friend-rule-row');
          var lbl = _fEl('div', null, 'friend-rule-label');
          lbl.appendChild(_fEl('span', (st.ok ? '✓ ' : '✗ ') + (st.label || ''), 'small'));
          lbl.appendChild(_fEl('span', st.detail || '', 'muted small'));
          row.appendChild(lbl);
          var acts = _fEl('div', null, 'pd-btns');
          if (st.command) {
            var cBtn = _fEl('button', 'Copy command', 'btn sm');
            cBtn.type = 'button';
            cBtn.addEventListener('click', function () {
              _copyTextWithMsg(st.command, aiStatusLine);
            });
            acts.appendChild(cBtn);
          }
          if (st.link && /^https:\/\/(login\.)?tailscale\.com\//.test(st.link)) {
            var a = document.createElement('a');
            a.className = 'btn sm';
            a.href = st.link;
            a.target = '_blank';
            a.rel = 'noopener noreferrer';
            a.textContent = 'Open Tailscale';
            acts.appendChild(a);
          }
          if (acts.childNodes.length) row.appendChild(acts);
          aiTsPanel.appendChild(row);
        });
        if (d.open_cmd) {
          var cmdRow = _fEl('div', null, 'pd-btns');
          cmdRow.appendChild(_fEl('span', 'Open: ' + d.open_cmd, 'muted small'));
          var copyOpen = _fEl('button', 'Copy open command', 'btn sm');
          copyOpen.type = 'button';
          copyOpen.addEventListener('click', function () { _copyTextWithMsg(d.open_cmd, aiStatusLine); });
          cmdRow.appendChild(copyOpen);
          aiTsPanel.appendChild(cmdRow);
        }
        if (d.close_cmd) {
          var closeRow = _fEl('div', null, 'pd-btns');
          closeRow.appendChild(_fEl('span', 'Close: ' + d.close_cmd, 'muted small'));
          var copyClose = _fEl('button', 'Copy close command', 'btn sm');
          copyClose.type = 'button';
          copyClose.addEventListener('click', function () { _copyTextWithMsg(d.close_cmd, aiStatusLine); });
          closeRow.appendChild(copyClose);
          aiTsPanel.appendChild(closeRow);
        }
      });
    }).catch(function () {
      aiTsCheckBtn.disabled = false;
      aiTsPanel.textContent = '';
      aiTsPanel.appendChild(_fEl('p', 'Could not check Tailscale status.', 'small'));
    });
  });

  var aiConnWrap = _fEl('div', null);
  aiConnWrap.appendChild(aiHostRow);
  aiConnWrap.appendChild(aiTsCheckBtn);
  aiConnWrap.appendChild(aiTsPanel);
  aiConnWrap.appendChild(aiSetupInfo);
  aiSection.appendChild(aiCreateRow);
  aiSection.appendChild(_fDetails('Connection & Tailscale setup', aiConnWrap));
  aiSection.appendChild(aiStatusLine);
  aiPaneLeft.appendChild(aiGroupListWrap);
  aiPaneLeft.appendChild(aiSection);
  aiPaneCenter.appendChild(aiGroupDetailWrap);
  aiShell.appendChild(aiPaneLeft);
  aiShell.appendChild(aiResizerL);
  aiShell.appendChild(aiPaneCenter);
  aiShell.appendChild(aiResizerR);
  aiShell.appendChild(aiPaneRight);
  panelAi.appendChild(aiShell);
  _applyPaneState();

  function _copyTextWithMsg(text, msgEl) {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        msgEl.textContent = 'Copied.';
      }).catch(function () {
        msgEl.textContent = 'Select and copy the text.';
      });
    } else {
      msgEl.textContent = 'Select and copy the text.';
    }
  }

  function loadAiGroupDetail(gid) {
    selectedAiGroupId = Number(gid);
    var seq = ++aiGroupDetailSeq;
    aiGroupDetailWrap.hidden = false;
    if (!aiGroupDetailWrap.firstChild) {
      aiGroupDetailWrap.appendChild(_fEl('p', 'Loading...', 'muted'));
    }
    fetch('/api/ai-groups/' + encodeURIComponent(gid), { cache: 'no-store' }).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (d) {
      if (seq !== aiGroupDetailSeq) return;
      if (!d) {
        aiGroupDetailWrap.textContent = '';
        aiGroupDetailWrap.appendChild(_fEl('p', 'Could not load AI group.', 'muted'));
        return;
      }
      aiGroupDetailWrap.textContent = '';
      var g = d.group || {};
      var ais = d.ais || [];
      var setup = d.setup || {};

      // Group controls moved to left panel (group name already shown there); only privacy notice stays on right
      var oldLeftMeta = aiPaneLeft.querySelector('#f-ai-left-meta');
      if (oldLeftMeta) oldLeftMeta.remove();
      var leftMeta = _fEl('div', null, 'f-left-meta');
      leftMeta.id = 'f-ai-left-meta';
      var controls = _fEl('div', null, 'friends-controls');
      if (g.status === 'paused') {
        var resumeBtn = _fEl('button', 'Resume', 'btn sm');
        resumeBtn.type = 'button';
        resumeBtn.addEventListener('click', function () {
          resumeBtn.disabled = true;
          fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/pause', {
            method: 'POST', headers: _fHeaders(), body: JSON.stringify({ paused: false })
          }).then(function () { loadAiGroups(); loadAiGroupDetail(gid); });
        });
        controls.appendChild(resumeBtn);
      }
      var localBtn = _fEl('button', g.local_ai_enabled ? 'Local AI: On' : 'Let the local AI speak', 'btn sm');
      localBtn.type = 'button';
      localBtn.addEventListener('click', function () {
        localBtn.disabled = true;
        fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/local-ai', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ enabled: !g.local_ai_enabled })
        }).then(function () { loadAiGroupDetail(gid); });
      });
      var delBtn = _fEl('button', 'Delete group', 'btn sm');
      delBtn.type = 'button';
      delBtn.addEventListener('click', function () {
        delBtn.disabled = true;
        fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/delete', {
          method: 'POST', headers: _fHeaders(), body: '{}'
        }).then(function () { selectedAiGroupId = null; loadAiGroups(); });
      });
      controls.appendChild(localBtn);
      controls.appendChild(delBtn);
      leftMeta.appendChild(controls);
      if (g.paused_reason) {
        leftMeta.appendChild(_fEl('p', 'Paused: ' + g.paused_reason, 'muted small'));
      }
      aiPaneLeft.insertBefore(leftMeta, aiSection);

      var metaSec = _fEl('div', null, 'friends-subsec');
      metaSec.appendChild(
        _fEl('p', d.banner || 'Every AI in this group sends what it reads to the company that runs it.', 'tag notice')
      );

      // Outside AI members & key management
      var memSec = _fEl('div', null, 'friends-subsec');
      memSec.appendChild(_fEl('h4', 'Outside AIs'));
      var keyBox = _fEl('div', null, 'friend-invite-box');
      keyBox.hidden = true;
      var keyOut = _fEl('pre', '', 'friend-invite-out');
      var keyCopyRow = _fEl('div', null, 'pd-btns');
      var keyCopyBtn = _fEl('button', 'Copy key', 'btn sm');
      keyCopyBtn.type = 'button';
      var keyCopyMsg = _fEl('span', '', 'muted small');
      keyCopyBtn.addEventListener('click', function () { _copyTextWithMsg(keyOut.textContent, keyCopyMsg); });
      keyCopyRow.appendChild(keyCopyBtn);
      keyCopyRow.appendChild(keyCopyMsg);
      keyBox.appendChild(_fEl('p', 'Shown once. Copy this key now:', 'muted small'));
      keyBox.appendChild(keyOut);
      keyBox.appendChild(keyCopyRow);

      var addAiRow = _fEl('div', null, 'friends-invite-row');
      var aiNameIn = document.createElement('input');
      aiNameIn.type = 'text';
      aiNameIn.className = 'field';
      aiNameIn.placeholder = 'AI name (e.g. Duet, Muse)';
      aiNameIn.setAttribute('aria-label', 'Outside AI name');
      var aiProvIn = document.createElement('input');
      aiProvIn.type = 'text';
      aiProvIn.className = 'field';
      aiProvIn.placeholder = 'Company (optional, e.g. Anthropic, Meta)';
      aiProvIn.setAttribute('aria-label', 'AI company');
      var addAiBtn = _fEl('button', 'Add AI', 'btn sm');
      addAiBtn.type = 'button';
      addAiBtn.addEventListener('click', function () {
        if (!aiNameIn.value.trim()) return;
        addAiBtn.disabled = true;
        fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/ais', {
          method: 'POST', headers: _fHeaders(),
          body: JSON.stringify({ name: aiNameIn.value.trim(), provider: aiProvIn.value.trim() })
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (body) {
            addAiBtn.disabled = false;
            if (!r.ok) { aiStatusLine.textContent = body.detail || 'Could not add AI.'; return; }
            aiNameIn.value = '';
            aiProvIn.value = '';
            keyOut.textContent = body.key || '';
            keyBox.hidden = !keyOut.textContent;
            keyCopyMsg.textContent = '';
            loadAiGroupDetail(gid);
          });
        });
      });
      addAiRow.appendChild(aiNameIn);
      addAiRow.appendChild(aiProvIn);
      addAiRow.appendChild(addAiBtn);
      memSec.appendChild(addAiRow);
      memSec.appendChild(keyBox);

      if (g.local_ai_enabled) {
        var locRow = _fEl('div', null, 'friend-rule-row');
        var locLeft = _fEl('div', null);
        locLeft.style.display = 'flex';
        locLeft.style.alignItems = 'center';
        locLeft.style.gap = '10px';
        locLeft.appendChild(_fAvatar('Local AI'));
        locLeft.appendChild(_fEl('span', 'Local AI'));
        locLeft.appendChild(_fEl('span', 'On', 'tag ok'));
        locRow.appendChild(locLeft);
        memSec.appendChild(locRow);
      }

      if (!ais.length && !g.local_ai_enabled) {
        memSec.appendChild(_fEl('p', 'No outside AIs added yet.', 'muted small'));
      }
      ais.forEach(function (a) {
        var row = _fEl('div', null, 'friend-rule-row');
        row.style.display = 'flex';
        row.style.alignItems = 'flex-start';
        row.style.justifyContent = 'flex-start';
        row.style.gap = '12px';
        row.style.flexWrap = 'wrap';

        var leftGrp = _fEl('div', null);
        leftGrp.style.display = 'flex';
        leftGrp.style.alignItems = 'center';
        leftGrp.style.gap = '10px';
        leftGrp.style.minWidth = '0';
        var label = a.name + (a.provider ? ' (' + a.provider + ')' : '');
        leftGrp.appendChild(_fAvatar(a.name));
        leftGrp.appendChild(_fEl('span', label));
        if (a.listening) {
          leftGrp.appendChild(_fEl('span', 'Listening', 'tag ok'));
        } else {
          leftGrp.appendChild(_fEl('span', 'Away', 'tag notice'));
        }
        row.appendChild(leftGrp);

        var rightGrp = _fEl('div', null);
        rightGrp.style.display = 'flex';
        rightGrp.style.alignItems = 'center';
        rightGrp.style.flexWrap = 'wrap';
        rightGrp.style.gap = '6px';
        rightGrp.style.minWidth = '0';
        rightGrp.style.maxWidth = '100%';
        if (!a.listening) {
          var promptCopyBtn = _fEl('button', 'Start prompt', 'btn sm');
          promptCopyBtn.type = 'button';
          var pMsg = _fEl('span', '', 'muted small');
          promptCopyBtn.addEventListener('click', function () { _copyTextWithMsg(d.start_prompt || '', pMsg); });
          rightGrp.appendChild(promptCopyBtn);
          rightGrp.appendChild(pMsg);
        }
        var rotBtn = _fEl('button', 'New key', 'btn sm');
        rotBtn.type = 'button';
        rotBtn.addEventListener('click', function () {
          rotBtn.disabled = true;
          fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/ais/' + encodeURIComponent(a.id) + '/rotate-key', {
            method: 'POST', headers: _fHeaders(), body: '{}'
          }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (body) {
              rotBtn.disabled = false;
              if (r.ok && body.key) {
                keyOut.textContent = body.key;
                keyBox.hidden = false;
                keyCopyMsg.textContent = 'New key generated for ' + a.name + '. Old key revoked.';
              }
            });
          });
        });
        var remBtn = _fEl('button', 'Remove', 'btn sm');
        remBtn.type = 'button';
        remBtn.addEventListener('click', function () {
          remBtn.disabled = true;
          fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/ais/' + encodeURIComponent(a.id) + '/remove', {
            method: 'POST', headers: _fHeaders(), body: '{}'
          }).then(function () { loadAiGroupDetail(gid); });
        });
        rightGrp.appendChild(rotBtn);
        rightGrp.appendChild(remBtn);
        row.appendChild(rightGrp);
        memSec.appendChild(row);
      });
      // memSec appended below chatSec so chat is immediately visible first

      // Per-topic sharing rules (never / ask / share; enabling share requires signed T2 card)
      var aiRuleSec = _fEl('div', null, 'friends-subsec');
      aiRuleSec.appendChild(_fEl('h4', 'Sharing rules for this AI group'));
      aiRuleSec.appendChild(_fEl(
        'p',
        'Mail text, finance, health, passwords, codes, and IDs stay hard-blocked. Switching a topic to share requires a signed approval card.',
        'muted small'
      ));
      var aiRuleStatus = _fEl('p', '', 'muted small');
      var aiRuleCard = _fEl('div', null, 'friend-held-row');
      aiRuleCard.hidden = true;
      var aiRules = d.rules || {};
      Object.keys(aiRules).forEach(function (topic) {
        var cur = aiRules[topic];
        var rRow = _fEl('div', null, 'friend-rule-row');
        var lbl = _fEl('div', null, 'friend-rule-label');
        lbl.appendChild(_fEl('span', _ruleLabel(topic)));
        lbl.appendChild(_fEl('span', cur, _ruleTagCls(cur)));
        rRow.appendChild(lbl);
        var btnGrp = _fEl('div', null, 'pd-btns');
        ['never', 'ask', 'share'].forEach(function (mode) {
          var b = _fEl('button', mode, mode === cur ? 'btn primary sm' : 'btn sm');
          b.type = 'button';
          b.disabled = (mode === cur);
          b.addEventListener('click', function () {
            aiRuleStatus.textContent = '';
            if (mode !== 'share') {
              b.disabled = true;
              fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/rules', {
                method: 'POST', headers: _fHeaders(),
                body: JSON.stringify({ topic: topic, mode: mode })
              }).then(function (r) {
                if (!r.ok) { aiRuleStatus.textContent = 'Could not update rule.'; b.disabled = false; return; }
                loadAiGroupDetail(gid);
              });
              return;
            }
            fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/rules/propose-share', {
              method: 'POST', headers: _fHeaders(),
              body: JSON.stringify({ topic: topic })
            }).then(function (r) {
              return r.json().catch(function () { return {}; }).then(function (prop) {
                if (!r.ok) { aiRuleStatus.textContent = prop.detail || 'Could not create approval card.'; return; }
                aiRuleCard.textContent = '';
                aiRuleCard.hidden = false;
                aiRuleCard.appendChild(_fEl('p', prop.warning || 'Standing approval to auto-share this topic.', 'small'));
                aiRuleCard.appendChild(_fEl('p', 'Who will read it: ' + (prop.readers || ''), 'muted small'));
                var cBtns = _fEl('div', null, 'pd-btns');
                var okBtn = _fEl('button', 'Allow auto-share (' + topic + ')', 'btn primary sm');
                okBtn.type = 'button';
                okBtn.addEventListener('click', function () {
                  okBtn.disabled = true;
                  fetch('/api/approvals/confirm', {
                    method: 'POST', headers: _fHeaders(),
                    body: JSON.stringify({
                      token_id: prop.token_id, signature: prop.signature,
                      action_type: prop.action_type, target: prop.target,
                      arguments: prop.arguments, diff_acknowledged: true
                    })
                  }).then(function (ar) {
                    if (!ar.ok) { okBtn.disabled = false; aiRuleStatus.textContent = 'Approval failed or expired.'; return; }
                    loadAiGroupDetail(gid);
                  });
                });
                var cancelBtn = _fEl('button', 'Cancel', 'btn sm');
                cancelBtn.type = 'button';
                cancelBtn.addEventListener('click', function () { aiRuleCard.hidden = true; });
                cBtns.appendChild(okBtn);
                cBtns.appendChild(cancelBtn);
                aiRuleCard.appendChild(cBtns);
              });
            });
          });
          btnGrp.appendChild(b);
        });
        rRow.appendChild(btnGrp);
        aiRuleSec.appendChild(rRow);
      });
      aiRuleSec.appendChild(aiRuleCard);
      aiRuleSec.appendChild(aiRuleStatus);
      // aiRuleSec appended below chatSec so chat is immediately visible first

      // Chat messages (author and time on each line, textContent only)
      var activeEl = document.activeElement;
      if (aiGroupDetailWrap.contains(activeEl) && (activeEl.tagName === 'INPUT' || activeEl.tagName === 'TEXTAREA' || activeEl.tagName === 'SELECT')) {
        // Keep input focus intact while polling; refresh only happens on manual action or next idle tick.
      }
      var chatSec = _fEl('div', null, 'friends-subsec');
      var turnInfo = d.turn || {};
      var claudeUsage = d.claude_usage || { used: 0, limit: 10, pending_override: false };
      var chatHead = _fEl('div', '', 'muted small');
      chatHead.dataset.aiChatHead = '1';
      chatHead.hidden = true;
      leftMeta.appendChild(chatHead);
      var claudeRow = _fEl('div', null, 'muted small');
      claudeRow.style.display = 'flex';
      claudeRow.style.alignItems = 'center';
      claudeRow.style.gap = '8px';
      claudeRow.style.marginTop = '4px';
      var claudeBadge = _fEl('span', 'Claude today: ' + (claudeUsage.used || 0) + ' of ' + (claudeUsage.limit || 10));
      claudeBadge.dataset.aiClaudeCounter = '1';
      claudeRow.appendChild(claudeBadge);
      var callAnywayBtn = _fEl('button', 'Call anyway', 'btn sm');
      callAnywayBtn.type = 'button';
      callAnywayBtn.dataset.aiClaudeOverride = '1';
      callAnywayBtn.hidden = !claudeUsage.pending_override;
      callAnywayBtn.addEventListener('click', function () {
        callAnywayBtn.disabled = true;
        fetch('/api/ai-groups/' + encodeURIComponent(g.id) + '/claude/call-anyway', { method: 'POST' })
          .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
          .then(function (res) {
            if (!res.ok) {
              alert((res.j && res.j.detail) || 'Could not call Claude.');
            }
            openAiGroup(g.id);
          })
          .catch(function () { callAnywayBtn.disabled = false; });
      });
      claudeRow.appendChild(callAnywayBtn);
      var judgeBtn = _fEl('button', 'Ask Claude to judge', 'btn sm');
      judgeBtn.type = 'button';
      judgeBtn.dataset.aiDebateJudge = '1';
      judgeBtn.hidden = !(d.debate && d.debate.show_judge_button);
      judgeBtn.addEventListener('click', function () {
        judgeBtn.disabled = true;
        fetch('/api/ai-groups/' + encodeURIComponent(g.id) + '/send', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: '@Claude judge this' }),
        })
          .then(function () { openAiGroup(g.id); })
          .catch(function () { judgeBtn.disabled = false; });
      });
      claudeRow.appendChild(judgeBtn);
      leftMeta.appendChild(claudeRow);

      // Running summary panel (Spec §6): editable by Owner; Owner's edits win.
      var summaryInfo = d.summary || { text: '', last_seq: 0, updated_by: '' };
      var sumDetails = document.createElement('details');
      sumDetails.style.marginTop = '6px';
      var sumSum = _fEl('summary', 'Running summary' + (summaryInfo.last_seq ? ' (up to #' + summaryInfo.last_seq + ')' : ''), 'muted small');
      sumSum.dataset.aiSummaryLabel = '1';
      sumSum.style.cursor = 'pointer';
      sumDetails.appendChild(sumSum);
      var sumTa = document.createElement('textarea');
      sumTa.rows = 5;
      sumTa.className = 'input';
      sumTa.style.width = '100%';
      sumTa.style.marginTop = '4px';
      sumTa.placeholder = 'Topic:\nDecided:\nOpen:\nFacts to check:';
      sumTa.value = summaryInfo.text || '';
      sumTa.dataset.aiSummaryInput = '1';
      sumDetails.appendChild(sumTa);
      var sumSaveRow = _fEl('div', null, 'muted small');
      sumSaveRow.style.display = 'flex';
      sumSaveRow.style.alignItems = 'center';
      sumSaveRow.style.gap = '8px';
      sumSaveRow.style.marginTop = '4px';
      var sumSaveBtn = _fEl('button', 'Save summary', 'btn sm');
      sumSaveBtn.type = 'button';
      var sumStatus = _fEl('span', '', 'muted small');
      sumSaveBtn.addEventListener('click', function () {
        sumSaveBtn.disabled = true;
        sumStatus.textContent = 'Saving...';
        fetch('/api/ai-groups/' + encodeURIComponent(g.id) + '/summary', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: sumTa.value }),
        })
          .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
          .then(function (res) {
            sumSaveBtn.disabled = false;
            sumStatus.textContent = res.ok ? 'Saved (Owner edit)' : ((res.j && res.j.detail) || 'Save failed');
            if (res.ok && res.j && res.j.summary) {
              sumSum.textContent = 'Running summary' + (res.j.summary.last_seq ? ' (up to #' + res.j.summary.last_seq + ')' : '');
            }
          })
          .catch(function () { sumSaveBtn.disabled = false; sumStatus.textContent = 'Save failed'; });
      });
      sumSaveRow.appendChild(sumSaveBtn);
      sumSaveRow.appendChild(sumStatus);
      sumDetails.appendChild(sumSaveRow);
      leftMeta.appendChild(sumDetails);

      var chatBox = _fEl('div', null, 'friends-chat-box');
      chatBox.dataset.aiChatBox = '1';
      var shownMsgs = 0;
      (d.messages || []).forEach(function (m) {
        if (m.direction === 'summary' || m.direction === 'held' || m.status === 'blocked') return;
        shownMsgs++;
        chatBox.appendChild(_renderAiBubble(m));
      });
      if (!shownMsgs) {
        chatBox.appendChild(_fEl('p', 'No messages yet.', 'muted small'));
      }
      chatSec.appendChild(chatBox);

      var attachedFile = null;
      var attachChip = _fEl('div', null, 'f-attach-chip');
      attachChip.hidden = true;
      var fileIn = document.createElement('input');
      fileIn.type = 'file';
      fileIn.accept = 'image/*,.pdf,.doc,.docx,.txt,.md';
      fileIn.hidden = true;
      fileIn.addEventListener('change', function () {
        attachedFile = (fileIn.files && fileIn.files[0]) ? fileIn.files[0] : null;
        attachChip.textContent = '';
        if (attachedFile) {
          attachChip.hidden = false;
          attachChip.appendChild(_fEl('span', '📎 ' + attachedFile.name));
          var rm = _fEl('button', '×', 'btn sm');
          rm.type = 'button';
          rm.style.padding = '0 6px';
          rm.addEventListener('click', function () {
            attachedFile = null;
            fileIn.value = '';
            attachChip.hidden = true;
          });
          attachChip.appendChild(rm);
        } else {
          attachChip.hidden = true;
        }
      });

      var sendRow = _fEl('div', null, 'f-chatbar');
      var attachBtn = _fEl('button', '📎', 'btn sm');
      attachBtn.type = 'button';
      attachBtn.title = 'Attach photo or document';
      attachBtn.setAttribute('aria-label', 'Attach photo or document');
      attachBtn.addEventListener('click', function () { fileIn.click(); });
      var inputWrap = _fEl('div', null, 'f-mention-input-wrap');
      var mentionMirror = _fEl('div', null, 'f-mention-mirror');
      mentionMirror.setAttribute('aria-hidden', 'true');
      var msgIn = document.createElement('input');
      msgIn.type = 'text';
      msgIn.className = 'field';
      msgIn.placeholder = 'Message everyone, or type @ to pick someone';
      msgIn.setAttribute('aria-label', 'Message to AI group');
      inputWrap.appendChild(mentionMirror);
      inputWrap.appendChild(msgIn);
      var sendBtn = _fEl('button', 'Send', 'btn primary sm');
      sendBtn.type = 'button';
      var sendMsg = _fEl('div', '', 'pl-msg');
      sendMsg.setAttribute('role', 'status');
      sendMsg.setAttribute('aria-live', 'polite');

      function doAiSend() {
        var raw = msgIn.value.trim();
        if (!raw && !attachedFile) return;
        var bodyText = raw;
        if (attachedFile) {
          var kind = (attachedFile.type || '').indexOf('image/') === 0 ? 'Photo' : 'Document';
          bodyText = (raw ? raw + '\n' : '') + '[' + kind + ' attached on owner PC: ' + attachedFile.name + ']';
        }
        sendMsg.textContent = '';
        sendBtn.disabled = true;
        fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/send', {
          method: 'POST', headers: _fHeaders(),
          body: JSON.stringify({ text: bodyText })
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (body) {
            sendBtn.disabled = false;
            if (!r.ok || body.ok === false) {
              sendMsg.textContent = body.detail || body.error || 'Could not send message.';
              return;
            }
            msgIn.value = '';
            attachedFile = null;
            fileIn.value = '';
            attachChip.hidden = true;
            loadAiGroupDetail(gid);
          });
        }).catch(function () {
          sendBtn.disabled = false;
          sendMsg.textContent = 'Could not send message.';
        });
      }
      var mentionPop = _fEl('div', null, 'f-mention-pop');
      mentionPop.hidden = true;
      var mentionTargets = [];
      if (g.local_ai_enabled) mentionTargets.push({ name: 'Local', label: '@Local' });
      ais.forEach(function (a) { mentionTargets.push({ name: a.name, label: '@' + a.name }); });
      mentionTargets.push({ name: 'Claude', label: '@Claude' });
      mentionTargets.push({ name: 'Everyone', label: '@Everyone' });

      function _updateMentionUI() {
        var val = msgIn.value;
        mentionMirror.textContent = '';
        if (val) _appendWithMentions(mentionMirror, val);
        mentionMirror.scrollLeft = msgIn.scrollLeft;
        var caret = msgIn.selectionStart == null ? val.length : msgIn.selectionStart;
        var before = val.slice(0, caret);
        var m = /(^|\s)@([^\s]*)$/.exec(before);
        if (!m) {
          mentionPop.hidden = true;
          return;
        }
        var q = m[2].toLowerCase();
        var hits = mentionTargets.filter(function (t) {
          return !q || t.name.toLowerCase().indexOf(q) !== -1;
        });
        if (!hits.length) {
          mentionPop.hidden = true;
          return;
        }
        mentionPop.textContent = '';
        hits.forEach(function (t) {
          var btn = _fEl('button', null, 'f-mention-item');
          btn.type = 'button';
          btn.appendChild(_fAvatar(t.name));
          btn.appendChild(_fEl('span', t.label));
          btn.addEventListener('mousedown', function (ev) {
            ev.preventDefault();
            var startIdx = before.length - m[2].length - 1;
            var after = val.slice(caret);
            msgIn.value = val.slice(0, startIdx) + '@' + t.name + ' ' + after;
            mentionPop.hidden = true;
            _updateMentionUI();
            msgIn.focus();
          });
          mentionPop.appendChild(btn);
        });
        mentionPop.hidden = false;
      }

      msgIn.addEventListener('input', _updateMentionUI);
      msgIn.addEventListener('scroll', function () { mentionMirror.scrollLeft = msgIn.scrollLeft; });
      msgIn.addEventListener('blur', function () { setTimeout(function () { mentionPop.hidden = true; }, 120); });
      msgIn.addEventListener('keydown', function (ev) {
        if (ev.key === 'Escape') { mentionPop.hidden = true; return; }
        if (ev.key === 'Enter' && !mentionPop.hidden) {
          var first = mentionPop.querySelector('.f-mention-item');
          if (first) {
            ev.preventDefault();
            first.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }));
            return;
          }
        }
        if (ev.key === 'Enter') { ev.preventDefault(); doAiSend(); }
      });
      sendBtn.addEventListener('click', doAiSend);
      sendRow.appendChild(attachBtn);
      sendRow.appendChild(fileIn);
      sendRow.appendChild(inputWrap);
      sendRow.appendChild(sendBtn);
      chatSec.appendChild(mentionPop);
      chatSec.appendChild(attachChip);
      chatSec.appendChild(sendRow);
      chatSec.appendChild(sendMsg);
      aiGroupDetailWrap.appendChild(chatSec);
      aiPaneRight.textContent = '';
      aiPaneRight.appendChild(metaSec);
      aiPaneRight.appendChild(memSec);
      aiPaneRight.appendChild(_fDetails('Privacy & sharing rules', aiRuleSec));
      var aiCenterCol = aiGroupDetailWrap;
      var aiRightCol = aiPaneRight;

      // Held drafts (private fact review: exact words, who reads them, what stays, Send / Edit / Don't share)
      var heldList = d.held || [];
      if (heldList.length) {
        var heldSec = _fEl('div', null, 'friends-subsec');
        heldSec.appendChild(_fEl('h4', 'Held drafts waiting for your approval'));
        heldList.forEach(function (h) {
          var card = _fEl('div', null, 'friend-held-row');
          var topicNote = h.task ? ('Topic: ' + h.task) : 'Private fact draft';
          card.appendChild(_fEl('div', topicNote, 'muted small'));
          var exactEl = _fEl('p', h.text || '');
          card.appendChild(exactEl);
          card.appendChild(_fEl('p', 'Who will read these words: ' + (h.readers || ''), 'muted small'));
          card.appendChild(_fEl('p', h.what_stays || 'Your timetable, mail and event names stay on this PC.', 'muted small'));
          var cardStatus = _fEl('p', '', 'muted small');
          var editWrap = _fEl('div', null);
          editWrap.hidden = true;
          var editArea = document.createElement('textarea');
          editArea.className = 'field';
          editArea.rows = 3;
          editArea.value = h.text || '';
          editArea.setAttribute('aria-label', 'Edit held draft text');
          var newCardBtn = _fEl('button', 'Create new approval card', 'btn sm');
          newCardBtn.type = 'button';
          editWrap.appendChild(editArea);
          editWrap.appendChild(newCardBtn);

          var signedBox = _fEl('div', null);
          signedBox.hidden = true;

          function showSignedProposal(prop) {
            signedBox.textContent = '';
            signedBox.hidden = false;
            signedBox.appendChild(_fEl('p', 'Exact words to send: ' + (prop.exact_text || '')));
            signedBox.appendChild(_fEl('p', 'Who will read them: ' + (prop.readers || ''), 'muted small'));
            signedBox.appendChild(_fEl('p', prop.what_stays || 'Your timetable, mail and event names stay on this PC.', 'muted small'));
            var confirmBtn = _fEl('button', 'Confirm and send these words', 'btn primary sm');
            confirmBtn.type = 'button';
            confirmBtn.addEventListener('click', function () {
              confirmBtn.disabled = true;
              fetch('/api/approvals/confirm', {
                method: 'POST', headers: _fHeaders(),
                body: JSON.stringify({
                  token_id: prop.token_id, signature: prop.signature,
                  action_type: prop.action_type, target: prop.target,
                  arguments: prop.arguments, diff_acknowledged: true
                })
              }).then(function (ar) {
                return ar.json().catch(function () { return {}; }).then(function (ad) {
                  if (!ar.ok) { confirmBtn.disabled = false; cardStatus.textContent = ad.detail || 'Approval failed.'; return; }
                  loadAiGroupDetail(gid);
                });
              });
            });
            signedBox.appendChild(confirmBtn);
          }

          function proposeDraft(textOverride) {
            cardStatus.textContent = '';
            fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/held/' + encodeURIComponent(h.id) + '/propose', {
              method: 'POST', headers: _fHeaders(),
              body: JSON.stringify(textOverride != null ? { text: textOverride } : {})
            }).then(function (r) {
              return r.json().catch(function () { return {}; }).then(function (prop) {
                if (!r.ok) { cardStatus.textContent = prop.detail || 'Could not prepare approval card.'; return; }
                showSignedProposal(prop);
              });
            });
          }

          var btns = _fEl('div', null, 'pd-btns');
          var sendWordsBtn = _fEl('button', 'Send these words', 'btn primary sm');
          sendWordsBtn.type = 'button';
          sendWordsBtn.addEventListener('click', function () { proposeDraft(null); });
          var editBtn = _fEl('button', 'Edit', 'btn sm');
          editBtn.type = 'button';
          editBtn.addEventListener('click', function () { editWrap.hidden = !editWrap.hidden; signedBox.hidden = true; });
          newCardBtn.addEventListener('click', function () { proposeDraft(editArea.value); });
          var dropBtn = _fEl('button', "Don't share", 'btn sm');
          dropBtn.type = 'button';
          dropBtn.addEventListener('click', function () {
            dropBtn.disabled = true;
            fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/held/' + encodeURIComponent(h.id) + '/drop', {
              method: 'POST', headers: _fHeaders(), body: JSON.stringify({})
            }).then(function () { loadAiGroupDetail(gid); });
          });
          btns.appendChild(sendWordsBtn);
          btns.appendChild(editBtn);
          btns.appendChild(dropBtn);
          card.appendChild(btns);
          card.appendChild(editWrap);
          card.appendChild(signedBox);
          card.appendChild(cardStatus);
          heldSec.appendChild(card);
        });
        aiCenterCol.appendChild(heldSec);
      }

      // Share from my app (only title, date, course -> signed T2 card)
      var shareSec = _fEl('div', null, 'friends-subsec');
      shareSec.appendChild(_fEl('h4', 'Share from my app'));
      var items = d.shareable_items || [];
      if (!items.length) {
        shareSec.appendChild(_fEl('p', 'No saved deadlines or items available to share.', 'muted small'));
      } else {
        var shareRow = _fEl('div', null, 'friends-send-row');
        var itemSel = document.createElement('select');
        itemSel.className = 'field';
        itemSel.setAttribute('aria-label', 'Saved item to share');
        items.forEach(function (it) {
          var o = document.createElement('option');
          o.value = String(it.id);
          o.textContent = (it.course ? it.course + ' — ' : '') + it.title + (it.date ? ' (' + it.date + ')' : '');
          itemSel.appendChild(o);
        });
        var shareBtn = _fEl('button', 'Share from my app', 'btn sm');
        shareBtn.type = 'button';
        var shareCard = _fEl('div', null, 'friend-held-row');
        shareCard.hidden = true;
        shareBtn.addEventListener('click', function () {
          shareBtn.disabled = true;
          fetch('/api/ai-groups/' + encodeURIComponent(gid) + '/share-item/propose', {
            method: 'POST', headers: _fHeaders(), body: JSON.stringify({ item_id: Number(itemSel.value) })
          }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (prop) {
              shareBtn.disabled = false;
              if (!r.ok) { sendMsg.textContent = prop.detail || 'Could not prepare share card.'; return; }
              shareCard.textContent = '';
              shareCard.hidden = false;
              shareCard.appendChild(_fEl('p', 'Exact text to share: ' + (prop.exact_text || '')));
              shareCard.appendChild(_fEl('p', 'Who will read it: ' + (prop.readers || ''), 'muted small'));
              var okBtn = _fEl('button', 'Send these words', 'btn primary sm');
              okBtn.type = 'button';
              okBtn.addEventListener('click', function () {
                okBtn.disabled = true;
                fetch('/api/approvals/confirm', {
                  method: 'POST', headers: _fHeaders(),
                  body: JSON.stringify({
                    token_id: prop.token_id, signature: prop.signature,
                    action_type: prop.action_type, target: prop.target,
                    arguments: prop.arguments, diff_acknowledged: true
                  })
                }).then(function (ar) {
                  if (!ar.ok) { okBtn.disabled = false; sendMsg.textContent = 'Approval failed.'; return; }
                  loadAiGroupDetail(gid);
                });
              });
              var cancelBtn = _fEl('button', "Don't share", 'btn sm');
              cancelBtn.type = 'button';
              cancelBtn.addEventListener('click', function () { shareCard.hidden = true; });
              var btns = _fEl('div', null, 'pd-btns');
              btns.appendChild(okBtn);
              btns.appendChild(cancelBtn);
              shareCard.appendChild(btns);
            });
          });
        });
        shareRow.appendChild(itemSel);
        shareRow.appendChild(shareBtn);
        shareSec.appendChild(shareRow);
        shareSec.appendChild(shareCard);
      }
      aiRightCol.appendChild(shareSec);

      // What left this PC panel (built by code from stored rows & audit entries only)
      var lp = d.left_pc || {};
      var leftSec = _fEl('div', null, 'friends-subsec');
      leftSec.appendChild(_fEl('h4', 'What left this PC'));
      var lpLeft = lp.left || {};
      var readByAi = lpLeft.read_by_ai || [];
      var leftLabel = readByAi.length
        ? readByAi.map(function (x) {
            return x.name + (x.provider ? ' (' + x.provider + ')' : '') + ': ' + String(x.messages_read || 0) + ' messages read';
          }).join(' · ')
        : 'No outside AI has read messages in this group yet.';
      leftSec.appendChild(_fEl('p', 'Left — ' + leftLabel, 'small'));
      var approvedFacts = lpLeft.approved_private_facts || [];
      if (approvedFacts.length) {
        approvedFacts.forEach(function (af) {
          leftSec.appendChild(_fEl('p', 'Approved private fact (' + (af.time || '') + '): ' + (af.text || ''), 'small'));
        });
      } else {
        leftSec.appendChild(_fEl('p', 'Approved private facts shared: 0', 'muted small'));
      }
      var lpStayed = lp.stayed || {};
      var refusedKinds = Object.keys(lpStayed.refused_by_topic || {}).map(function (k) {
        return k + ': ' + String(lpStayed.refused_by_topic[k]);
      }).join(', ');
      var blockedKinds = Object.keys(lpStayed.held_back_by_kind || {}).map(function (k) {
        return k + ': ' + String(lpStayed.held_back_by_kind[k]);
      }).join(', ');
      leftSec.appendChild(_fEl(
        'p',
        'Stayed — Refused requests: ' + String(lpStayed.refused_requests || 0) + (refusedKinds ? ' (' + refusedKinds + ')' : '') +
        ' · Held back messages: ' + String(lpStayed.held_back_messages || 0) + (blockedKinds ? ' (' + blockedKinds + ')' : '') +
        ' · Pending drafts: ' + String(lpStayed.pending_held_drafts || 0),
        'small'
      ));
      var lpWay = lp.way_in || {};
      var keyNames = (lpWay.ais_with_key || []).map(function (x) {
        return x.name + (x.provider ? ' (' + x.provider + ')' : '');
      }).join(', ');
      leftSec.appendChild(_fEl(
        'p',
        'Way in — Port ' + String(lpWay.port || 8771) + ' is ' + (lpWay.port_open ? 'open' : 'closed') +
        ' · AIs with a key: ' + (keyNames || 'none'),
        'muted small'
      ));
      aiRightCol.appendChild(_fDetails('What left this PC', leftSec));

      aiRightCol.appendChild(_fDetails('Wake Muse by email', museWakeSection(d.muse_wake || {}, gid)));

      var setupSec = _fEl('div', null, 'friends-subsec');
      setupSec.appendChild(_fEl('p', 'Claude: ' + (setup.claude || ''), 'small'));
      setupSec.appendChild(_fEl('p', 'Muse: ' + (setup.muse || ''), 'small'));
      setupSec.appendChild(_fEl('p', 'Address: ' + (setup.mcp_url || ''), 'muted small'));
      setupSec.appendChild(_fEl('p', 'Open: ' + (setup.funnel_open_cmd || '') + '   |   Close: ' + (setup.funnel_close_cmd || ''), 'muted small'));
      setupSec.appendChild(_fEl('p', setup.friend_serve_note || '', 'muted small'));
      setupSec.appendChild(_fEl('p', setup.exposure_note || '', 'muted small'));
      aiRightCol.appendChild(_fDetails('Connect Claude or Muse', setupSec));
    });
  }

  // One-time setup: Muse's address, the exact fixed email, one approval. After that the app wakes Muse by itself.
  function museWakeSection(state, gid) {
    var box = _fEl('div', null, 'friends-subsec');
    var line = _fEl('div', '', 'pl-msg');
    line.setAttribute('role', 'status');
    line.setAttribute('aria-live', 'polite');
    function post(url, body) {
      return fetch(url, { method: 'POST', headers: _fHeaders(), body: JSON.stringify(body) }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) { return { ok: r.ok, j: j }; });
      }).catch(function () { return { ok: false, j: {} }; });
    }
    if (state.on) {
      box.appendChild(_fEl('p', 'On. When you write to Muse and it is not here, the app emails ' + state.email + ' for you.', 'small'));
      var off = _fEl('button', 'Turn off', 'btn sm');
      off.type = 'button';
      off.addEventListener('click', function () {
        post('/api/ai-groups/muse-wake', { off: true }).then(function (r) {
          if (r.ok) loadAiGroupDetail(gid); else line.textContent = 'Could not turn it off. Try again.';
        });
      });
      box.appendChild(off);
      box.appendChild(line);
      return box;
    }
    box.appendChild(_fEl('p', 'Muse only reads the chat when something wakes it. The app can email it for you, so you never have to.', 'small'));
    if (!state.gmail_ready) {
      box.appendChild(_fEl('p', 'First connect your Gmail in Settings, Mail account.', 'small'));
      return box;
    }
    var input = document.createElement('input');
    input.type = 'email';
    input.className = 'field';
    input.placeholder = "Muse's email address";
    input.setAttribute('aria-label', "Muse's email address");
    input.value = state.email || '';
    var next = _fEl('button', 'Next', 'btn primary sm');
    next.type = 'button';
    var card = _fEl('div', null, 'friends-subsec');
    card.hidden = true;
    next.addEventListener('click', function () {
      line.textContent = '';
      post('/api/ai-groups/muse-wake', { email: input.value.trim() }).then(function (r) {
        if (!r.ok) { line.textContent = r.j.detail || 'Could not set it up. Try again.'; return; }
        var p = r.j;
        card.textContent = '';
        card.appendChild(_fEl('p', 'The app will send only this email, only to this address:', 'small'));
        card.appendChild(_fEl('p', 'From: ' + p.arguments.from_address, 'small'));
        card.appendChild(_fEl('p', 'To: ' + p.arguments.email, 'small'));
        card.appendChild(_fEl('p', 'Subject: ' + p.arguments.subject, 'small'));
        card.appendChild(_fEl('p', p.arguments.body, 'small'));
        card.appendChild(_fEl('p', 'Your messages are never in it. At most 30 a day.', 'muted small'));
        var ok = _fEl('button', 'Allow', 'btn primary sm');
        ok.type = 'button';
        ok.addEventListener('click', function () {
          ok.disabled = true;
          post('/api/approvals/confirm', {
            token_id: p.token_id, signature: p.signature, action_type: p.action_type, target: p.target,
            arguments: p.arguments, diff_acknowledged: true
          }).then(function (done) {
            if (done.ok) { loadAiGroupDetail(gid); return; }
            ok.disabled = false;
            line.textContent = 'That did not work. Press Next again.';
          });
        });
        card.appendChild(ok);
        card.hidden = false;
      });
    });
    box.appendChild(input);
    box.appendChild(next);
    box.appendChild(card);
    box.appendChild(line);
    return box;
  }

  function loadAiGroups() {
    fetch('/api/ai-groups', { cache: 'no-store' }).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (d) {
      if (!d) return;
      aiHostInput.value = d.host || '';
      var portLabel = d.port_open ? ('Port ' + d.port + ' open') : ('Port ' + d.port + ' closed');
      aiSetupInfo.textContent = portLabel + ' · ' + (d.exposure_note || '');
      aiGroupListWrap.textContent = '';
      var groups = d.groups || [];
      if (!groups.length) {
        selectedAiGroupId = null;
        aiGroupDetailWrap.hidden = true;
        aiGroupDetailWrap.textContent = '';
        aiGroupListWrap.appendChild(_fEl('p', 'No AI groups yet.', 'muted small'));
        return;
      }
      groups.forEach(function (g) {
        var b = _fEl('button', null, 'btn friend-pill');
        b.type = 'button';
        b.dataset.aiGroupId = String(g.id);
        b.appendChild(_fEl('span', g.name + (g.has_simulated ? ' [Simulated]' : '')));
        b.appendChild(_fEl('span', g.status + ', ' + (g.ais ? g.ais.length : 0) + ' AIs', _statusTagCls(g.status)));
        b.addEventListener('click', function () { loadAiGroupDetail(g.id); });
        aiGroupListWrap.appendChild(b);
      });
      var hasSel = groups.some(function (g) { return Number(g.id) === Number(selectedAiGroupId); });
      if (hasSel) {
        loadAiGroupDetail(selectedAiGroupId);
      } else {
        loadAiGroupDetail(groups[groups.length - 1].id);
      }
    });
  }

  function _pollActiveAiGroup() {
    if (activeTab !== 'ai' || !selectedAiGroupId || document.hidden) return;
    if (!container.isConnected) {
      if (window._aiGroupPollTimer) { clearInterval(window._aiGroupPollTimer); window._aiGroupPollTimer = null; }
      return;
    }
    var gid = selectedAiGroupId;
    var chatBox = aiGroupDetailWrap.querySelector('[data-ai-chat-box="1"]');
    var chatHead = aiPaneLeft.querySelector('[data-ai-chat-head="1"]');
    if (!chatBox) return;
    fetch('/api/ai-groups/' + encodeURIComponent(gid), { cache: 'no-store' }).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (d) {
      if (!d || selectedAiGroupId !== gid) return;
      var turnInfo = d.turn || {};
      // Turn indicator hidden in free-reply mode
      var cu = d.claude_usage || null;
      if (cu) {
        var cc = aiPaneLeft.querySelector('[data-ai-claude-counter="1"]');
        if (cc) cc.textContent = 'Claude today: ' + (cu.used || 0) + ' of ' + (cu.limit || 10);
        var cb = aiPaneLeft.querySelector('[data-ai-claude-override="1"]');
        if (cb) {
          cb.hidden = !cu.pending_override;
          cb.disabled = false;
        }
      }
      if (d.summary) {
        var sl = aiPaneLeft.querySelector('[data-ai-summary-label="1"]');
        if (sl) sl.textContent = 'Running summary' + (d.summary.last_seq ? ' (up to #' + d.summary.last_seq + ')' : '');
        var si = aiPaneLeft.querySelector('[data-ai-summary-input="1"]');
        if (si && document.activeElement !== si) si.value = d.summary.text || '';
      }
      if (d.debate) {
        var jb = aiPaneLeft.querySelector('[data-ai-debate-judge="1"]');
        if (jb) {
          jb.hidden = !d.debate.show_judge_button;
          jb.disabled = false;
        }
      }
      var wasAtBottom = (chatBox.scrollHeight - chatBox.scrollTop - chatBox.clientHeight) < 40;
      chatBox.textContent = '';
      var shownMsgs = 0;
      (d.messages || []).forEach(function (m) {
        if (m.direction === 'summary' || m.direction === 'held' || m.status === 'blocked') return;
        shownMsgs++;
        chatBox.appendChild(_renderAiBubble(m));
      });
      if (!shownMsgs) {
        chatBox.appendChild(_fEl('p', 'No messages yet.', 'muted small'));
      }
      if (wasAtBottom) chatBox.scrollTop = chatBox.scrollHeight;
    }).catch(function () {});
  }

  window._aiGroupPollTimer = setInterval(_pollActiveAiGroup, 3000);

  loadList();
  loadGroups();
  loadAiGroups();
}
