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
  container.appendChild(
    _fEl('p', 'Plan with connected friends using per-topic sharing rules enforced by code.', 'muted set-intro')
  );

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
  inviteSec.appendChild(listWrap);
  inviteSec.appendChild(detailWrap);
  container.appendChild(inviteSec);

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
      detailWrap.appendChild(rulesSec);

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
  container.appendChild(_fEl('hr', null, 'divider'));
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
  groupsSection.appendChild(groupListWrap);
  groupsSection.appendChild(groupDetailWrap);
  container.appendChild(groupsSection);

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
      if (!d.enabled) {
        statusLine.textContent = 'Friends is off by default (set FRIENDS_ENABLED=true to open the listener port).';
      } else {
        statusLine.textContent = '';
      }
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

  loadList();
  loadGroups();
}
