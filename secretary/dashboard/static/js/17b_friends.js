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

  container.textContent = '';
  container.appendChild(_fEl('h2', 'Friends'));
  container.appendChild(_fEl('p', 'Plan with connected friends using per-topic sharing rules enforced by code.', 'muted'));
  var statusLine = _fEl('p', '', 'muted');
  var listWrap = _fEl('div', '', 'friends-list');
  var detailWrap = _fEl('div', '', 'friends-detail');

  var inviteRow = _fEl('div', '', 'friends-invite-row');
  var nameInput = document.createElement('input');
  nameInput.type = 'text';
  nameInput.placeholder = 'Friend name';
  var inviteBtn = _fEl('button', 'Create invite', 'btn-small');
  inviteBtn.type = 'button';
  var inviteOut = _fEl('pre', '', 'friend-invite-out');
  inviteOut.style.display = 'none';

  inviteBtn.addEventListener('click', function () {
    statusLine.textContent = '';
    fetch('/api/friends/invite', {
      method: 'POST',
      headers: _fHeaders(),
      body: JSON.stringify({ name: nameInput.value || 'Friend' })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) {
        if (!r.ok) { statusLine.textContent = body.detail || 'Could not create invite.'; return; }
        inviteOut.textContent = body.invite || '';
        inviteOut.style.display = 'block';
        loadList();
      });
    });
  });

  inviteRow.appendChild(nameInput);
  inviteRow.appendChild(inviteBtn);
  container.appendChild(inviteRow);
  container.appendChild(inviteOut);
  container.appendChild(statusLine);
  container.appendChild(listWrap);
  container.appendChild(detailWrap);

  function loadDetail(fid) {
    detailWrap.textContent = '';
    fetch('/api/friends/' + encodeURIComponent(fid)).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (d) {
      if (!d) return;
      var f = d.friend || {};
      detailWrap.appendChild(_fEl('h3', f.name + ' (' + f.status + ')'));

      var controls = _fEl('div', '', 'friends-controls');
      if (f.status === 'waiting') {
        var confirmBtn = _fEl('button', 'Confirm connection', 'btn-small');
        confirmBtn.type = 'button';
        confirmBtn.addEventListener('click', function () {
          fetch('/api/friends/' + encodeURIComponent(fid) + '/confirm', {
            method: 'POST', headers: _fHeaders(), body: '{}'
          }).then(function () { loadList(); loadDetail(fid); });
        });
        controls.appendChild(confirmBtn);
      }
      var pauseBtn = _fEl('button', f.status === 'paused' ? 'Resume' : 'Pause', 'btn-small');
      pauseBtn.type = 'button';
      pauseBtn.addEventListener('click', function () {
        fetch('/api/friends/' + encodeURIComponent(fid) + '/pause', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ paused: f.status !== 'paused' })
        }).then(function () { loadList(); loadDetail(fid); });
      });
      var discBtn = _fEl('button', 'Disconnect', 'btn-small');
      discBtn.type = 'button';
      discBtn.addEventListener('click', function () {
        fetch('/api/friends/' + encodeURIComponent(fid) + '/disconnect', {
          method: 'POST', headers: _fHeaders(), body: '{}'
        }).then(function () { loadList(); loadDetail(fid); });
      });
      controls.appendChild(pauseBtn);
      controls.appendChild(discBtn);
      detailWrap.appendChild(controls);

      detailWrap.appendChild(_fEl('h4', 'Shared chat'));
      var chatBox = _fEl('div', '', 'friends-chat-box');
      var summaries = [];
      (d.messages || []).forEach(function (m) {
        if (m.direction === 'summary') { summaries.push(m); return; }
        if (m.direction === 'held') return;
        var who = m.direction === 'in'
          ? (m.author === 'ai' ? f.name + "'s AI" : f.name)
          : (m.author === 'ai' ? 'My AI' : 'Me');
        chatBox.appendChild(_fEl('p', who + ': ' + (m.text || '')));
      });
      detailWrap.appendChild(chatBox);

      var sendRow = _fEl('div', '', 'friends-send-row');
      var msgInput = document.createElement('input');
      msgInput.type = 'text';
      msgInput.placeholder = 'Write a message...';
      var sendBtn = _fEl('button', 'Send', 'btn-small');
      sendBtn.type = 'button';
      sendBtn.addEventListener('click', function () {
        if (!msgInput.value.trim()) return;
        fetch('/api/friends/' + encodeURIComponent(fid) + '/send', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ text: msgInput.value })
        }).then(function () { msgInput.value = ''; loadDetail(fid); });
      });
      sendRow.appendChild(msgInput);
      sendRow.appendChild(sendBtn);
      detailWrap.appendChild(sendRow);

      if (summaries.length) {
        detailWrap.appendChild(_fEl('h4', 'Private summaries'));
        summaries.forEach(function (sm) {
          detailWrap.appendChild(_fEl('p', sm.text || '', 'muted small'));
        });
      }

      detailWrap.appendChild(_fEl('h4', 'Sharing rules'));
      var rules = d.rules || {};
      Object.keys(rules).forEach(function (topic) {
        var dec = rules[topic];
        var row = _fEl('div', '', 'friend-rule-row');
        row.appendChild(_fEl('span', topic + ': ' + dec + ' '));
        if (topic !== 'other') {
          ['share', 'ask', 'never'].forEach(function (choice) {
            var b = _fEl('button', choice, 'btn-small');
            b.type = 'button';
            b.addEventListener('click', function () {
              fetch('/api/friends/' + encodeURIComponent(fid) + '/rule', {
                method: 'POST', headers: _fHeaders(), body: JSON.stringify({ topic: topic, decision: choice })
              }).then(function () { loadDetail(fid); });
            });
            row.appendChild(b);
          });
        }
        detailWrap.appendChild(row);
      });

      detailWrap.appendChild(_fEl('h4', 'Held drafts'));
      (d.held || []).forEach(function (h) {
        var hRow = _fEl('div', '', 'friend-held-row');
        var ta = document.createElement('textarea');
        ta.rows = 3;
        ta.style.width = '100%';
        ta.value = h.text || '';
        var sendDraftBtn = _fEl('button', 'Edit & Send', 'btn-small');
        sendDraftBtn.type = 'button';
        sendDraftBtn.addEventListener('click', function () {
          fetch('/api/friends/' + encodeURIComponent(fid) + '/held/' + encodeURIComponent(h.id) + '/propose', {
            method: 'POST', headers: _fHeaders(), body: JSON.stringify({ text: ta.value })
          }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (prop) {
              if (!r.ok) { statusLine.textContent = prop.detail || 'Could not sign draft.'; return; }
              var approveBtn = _fEl('button', 'Confirm Send', 'btn-small');
              approveBtn.type = 'button';
              approveBtn.addEventListener('click', function () {
                fetch('/api/ag-ui/approve', {
                  method: 'POST',
                  headers: _fHeaders(),
                  body: JSON.stringify({
                    token_id: prop.token_id,
                    signature: prop.signature,
                    acknowledge_diff: true
                  })
                }).then(function (ar) {
                  if (!ar.ok) { statusLine.textContent = 'Approval failed or expired.'; return; }
                  loadDetail(fid);
                });
              });
              hRow.appendChild(_fEl('p', 'Review exact text above, then confirm:', 'muted small'));
              hRow.appendChild(approveBtn);
            });
          });
        });
        var dropBtn = _fEl('button', 'Drop', 'btn-small');
        dropBtn.type = 'button';
        dropBtn.addEventListener('click', function () {
          fetch('/api/friends/' + encodeURIComponent(fid) + '/held/' + encodeURIComponent(h.id) + '/drop', {
            method: 'POST', headers: _fHeaders(), body: '{}'
          }).then(function () { loadDetail(fid); });
        });
        hRow.appendChild(ta);
        hRow.appendChild(sendDraftBtn);
        hRow.appendChild(dropBtn);
        detailWrap.appendChild(hRow);
      });

      detailWrap.appendChild(_fEl('h4', 'Shared plan'));
      (d.plans || []).forEach(function (p) {
        var pRow = _fEl('div', '', 'friend-plan-row');
        pRow.appendChild(_fEl('span', p.title + ' — ' + (p.when_at || 'no time') + ' (' + p.status + ') '));
        if (p.status === 'proposed' && !p.local_confirmed) {
          var cpBtn = _fEl('button', 'Confirm plan', 'btn-small');
          cpBtn.type = 'button';
          cpBtn.addEventListener('click', function () {
            fetch('/api/friends/' + encodeURIComponent(fid) + '/plans/' + encodeURIComponent(p.id) + '/confirm', {
              method: 'POST', headers: _fHeaders(), body: '{}'
            }).then(function () { loadDetail(fid); });
          });
          pRow.appendChild(cpBtn);
        }
        detailWrap.appendChild(pRow);
      });
    });
  }

  var groupsSection = _fEl('div', '', 'friend-groups-section');
  groupsSection.appendChild(_fEl('h2', 'Friend Groups'));
  groupsSection.appendChild(
    _fEl('p', 'Create groups from already-connected friends. Each topic follows the strictest member rule (never > ask > share).', 'muted')
  );
  var groupStatusLine = _fEl('p', '', 'muted');
  var groupCreateRow = _fEl('div', '', 'friend-group-create-row');
  var groupNameInput = document.createElement('input');
  groupNameInput.type = 'text';
  groupNameInput.placeholder = 'Group name';
  var groupMembersBox = _fEl('div', '', 'friend-group-member-picks');
  var groupCreateBtn = _fEl('button', 'Create group', 'btn-small');
  groupCreateBtn.type = 'button';
  var groupListWrap = _fEl('div', '', 'friend-groups-list');
  var groupDetailWrap = _fEl('div', '', 'friend-group-detail');

  var cachedFriends = [];

  function renderMemberCheckboxes() {
    groupMembersBox.textContent = '';
    if (!cachedFriends.length) {
      groupMembersBox.appendChild(_fEl('span', 'Connect friends first to add them to a group.', 'muted'));
      return;
    }
    cachedFriends.forEach(function (f) {
      var lbl = document.createElement('label');
      lbl.style.marginRight = '12px';
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.value = String(f.id);
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(' ' + f.name + ' (' + f.status + ')'));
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
    fetch('/api/friend-groups', {
      method: 'POST',
      headers: _fHeaders(),
      body: JSON.stringify({ name: groupNameInput.value.trim(), member_ids: chosen })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) {
        if (!r.ok) { groupStatusLine.textContent = body.detail || 'Could not create group.'; return; }
        groupNameInput.value = '';
        loadGroups();
        if (body.group && body.group.id) loadGroupDetail(body.group.id);
      });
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
    groupDetailWrap.textContent = '';
    fetch('/api/friend-groups/' + encodeURIComponent(gid)).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (d) {
      if (!d) return;
      var g = d.group || {};
      groupDetailWrap.appendChild(_fEl('h3', g.name + ' (' + g.status + ')'));
      if (g.paused_reason) {
        groupDetailWrap.appendChild(_fEl('p', 'Paused: ' + g.paused_reason, 'muted'));
      }

      var controls = _fEl('div', '', 'friends-controls');
      var pauseBtn = _fEl('button', g.status === 'paused' ? 'Resume group' : 'Pause group', 'btn-small');
      pauseBtn.type = 'button';
      pauseBtn.addEventListener('click', function () {
        fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/pause', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ paused: g.status !== 'paused' })
        }).then(function () { loadGroups(); loadGroupDetail(gid); });
      });
      var meetBtn = _fEl('button', 'Propose meeting time', 'btn-small');
      meetBtn.type = 'button';
      meetBtn.addEventListener('click', function () {
        fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/propose-meeting', {
          method: 'POST', headers: _fHeaders(), body: '{}'
        }).then(function () { loadGroupDetail(gid); });
      });
      controls.appendChild(pauseBtn);
      controls.appendChild(meetBtn);
      groupDetailWrap.appendChild(controls);

      groupDetailWrap.appendChild(_fEl('h4', 'Members'));
      var memNames = (d.members || []).map(function (m) { return m.name + ' (' + m.status + ')'; });
      groupDetailWrap.appendChild(_fEl('p', memNames.length ? memNames.join(', ') : 'No members', 'muted'));

      groupDetailWrap.appendChild(_fEl('h4', 'Effective group rules (strictest member wins)'));
      var grules = d.rules || {};
      Object.keys(grules).forEach(function (topic) {
        groupDetailWrap.appendChild(_fEl('p', topic + ': ' + grules[topic], 'muted'));
      });

      groupDetailWrap.appendChild(_fEl('h4', 'Group chat'));
      var chatBox = _fEl('div', '', 'friends-chat-box');
      var summaries = [];
      (d.messages || []).forEach(function (m) {
        if (m.direction === 'summary') { summaries.push(m); return; }
        if (m.direction === 'held') return;
        var who = m.direction === 'in'
          ? ((m.sender_name || 'Member') + (m.author === 'ai' ? "'s AI" : ''))
          : (m.author === 'ai' ? 'My AI' : 'Me');
        chatBox.appendChild(_fEl('p', who + ': ' + (m.text || '')));
      });
      groupDetailWrap.appendChild(chatBox);

      var sendRow = _fEl('div', '', 'friends-send-row');
      var msgInput = document.createElement('input');
      msgInput.type = 'text';
      msgInput.placeholder = 'Write a group message...';
      var sendBtn = _fEl('button', 'Send to group', 'btn-small');
      sendBtn.type = 'button';
      sendBtn.addEventListener('click', function () {
        if (!msgInput.value.trim()) return;
        fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/send', {
          method: 'POST', headers: _fHeaders(), body: JSON.stringify({ text: msgInput.value })
        }).then(function () { msgInput.value = ''; loadGroupDetail(gid); });
      });
      sendRow.appendChild(msgInput);
      sendRow.appendChild(sendBtn);
      groupDetailWrap.appendChild(sendRow);

      if (summaries.length) {
        groupDetailWrap.appendChild(_fEl('h4', 'Private group summaries'));
        summaries.forEach(function (sm) {
          groupDetailWrap.appendChild(_fEl('p', sm.text || '', 'muted small'));
        });
      }

      groupDetailWrap.appendChild(_fEl('h4', 'Held group drafts'));
      (d.held || []).forEach(function (h) {
        var hRow = _fEl('div', '', 'friend-held-row');
        var ta = document.createElement('textarea');
        ta.rows = 3;
        ta.style.width = '100%';
        ta.value = h.text || '';
        var sendDraftBtn = _fEl('button', 'Edit & Send', 'btn-small');
        sendDraftBtn.type = 'button';
        sendDraftBtn.addEventListener('click', function () {
          fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/held/' + encodeURIComponent(h.id) + '/propose', {
            method: 'POST', headers: _fHeaders(), body: JSON.stringify({ text: ta.value })
          }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (prop) {
              if (!r.ok) { groupStatusLine.textContent = prop.detail || 'Could not sign group draft.'; return; }
              var approveBtn = _fEl('button', 'Confirm Send', 'btn-small');
              approveBtn.type = 'button';
              approveBtn.addEventListener('click', function () {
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
                  if (!ar.ok) { groupStatusLine.textContent = 'Approval failed or expired.'; return; }
                  loadGroupDetail(gid);
                });
              });
              hRow.appendChild(_fEl('p', 'Review exact text above, then confirm:', 'muted small'));
              hRow.appendChild(approveBtn);
            });
          });
        });
        var dropBtn = _fEl('button', 'Drop', 'btn-small');
        dropBtn.type = 'button';
        dropBtn.addEventListener('click', function () {
          fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/held/' + encodeURIComponent(h.id) + '/drop', {
            method: 'POST', headers: _fHeaders(), body: '{}'
          }).then(function () { loadGroupDetail(gid); });
        });
        hRow.appendChild(ta);
        hRow.appendChild(sendDraftBtn);
        hRow.appendChild(dropBtn);
        groupDetailWrap.appendChild(hRow);
      });

      groupDetailWrap.appendChild(_fEl('h4', 'Shared group plans'));
      (d.plans || []).forEach(function (p) {
        var pRow = _fEl('div', '', 'friend-plan-row');
        pRow.appendChild(_fEl('span', p.title + ' — ' + (p.when_at || 'no time') + ' (' + p.status + ') '));
        if (p.status === 'proposed' && !p.local_confirmed) {
          var cpBtn = _fEl('button', 'Confirm plan', 'btn-small');
          cpBtn.type = 'button';
          cpBtn.addEventListener('click', function () {
            fetch('/api/friend-groups/' + encodeURIComponent(gid) + '/plans/' + encodeURIComponent(p.id) + '/confirm', {
              method: 'POST', headers: _fHeaders(), body: '{}'
            }).then(function () { loadGroupDetail(gid); });
          });
          pRow.appendChild(cpBtn);
        }
        groupDetailWrap.appendChild(pRow);
      });
    });
  }

  function loadGroups() {
    groupListWrap.textContent = '';
    fetch('/api/friend-groups').then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (d) {
      if (!d) return;
      var groups = d.groups || [];
      if (!groups.length) {
        groupListWrap.appendChild(_fEl('p', 'No friend groups yet.', 'muted'));
        return;
      }
      groups.forEach(function (g) {
        var b = _fEl('button', g.name + ' (' + g.status + ', ' + (g.members ? g.members.length : 0) + ' members)', 'btn-small');
        b.type = 'button';
        b.addEventListener('click', function () { loadGroupDetail(g.id); });
        groupListWrap.appendChild(b);
      });
    });
  }

  function loadList() {
    listWrap.textContent = '';
    fetch('/api/friends').then(function (r) {
      if (!r.ok) { statusLine.textContent = 'Friends is unavailable right now.'; return null; }
      return r.json();
    }).then(function (d) {
      if (!d) return;
      if (!d.enabled) {
        statusLine.textContent = 'Friends is off by default (set FRIENDS_ENABLED=true to open the listener port).';
      }
      var friends = d.friends || [];
      cachedFriends = friends;
      renderMemberCheckboxes();
      if (!friends.length) {
        listWrap.appendChild(_fEl('p', 'No friends connected yet.', 'muted'));
        return;
      }
      friends.forEach(function (f) {
        var b = _fEl('button', f.name + ' (' + f.status + ')', 'btn-small');
        b.type = 'button';
        b.addEventListener('click', function () { loadDetail(f.id); });
        listWrap.appendChild(b);
      });
    });
  }

  loadList();
  loadGroups();
}
