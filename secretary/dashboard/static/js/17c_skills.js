// Skills section under Advanced settings (textContent only, guarded mutations, stays before 18_lock_and_start.js).
function loadSkills(host) {
  function _sHeaders() {
    return { 'Content-Type': 'application/json', 'X-Secretary-Request': '1' };
  }

  function _sEl(tag, text, cls) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = typeof tr === 'function' ? tr(String(text)) : String(text);
    return n;
  }

  var box = sec(host, 'Skills', null);
  var body = _sEl('div', '', '');
  box.appendChild(body);
  body.appendChild(_sEl('p', 'Reusable SKILL.md steps saved on this PC. A skill is advice only and cannot change permissions, tools, or sites.', 'muted'));
  var listWrap = _sEl('div', '', 'skills-list');
  var viewer = _sEl('pre', '', 'skill-viewer');
  viewer.style.display = 'none';
  var editorWrap = _sEl('div', '', 'skill-editor');
  editorWrap.style.display = 'none';
  var statusLine = _sEl('p', '', 'muted');
  body.appendChild(listWrap);
  body.appendChild(viewer);
  body.appendChild(editorWrap);
  body.appendChild(statusLine);

  function load() {
    listWrap.textContent = '';
    statusLine.textContent = '';
    fetch('/api/skills').then(function (res) {
      if (!res.ok) { statusLine.textContent = 'Skills are unavailable right now.'; return null; }
      return res.json();
    }).then(function (data) {
      if (!data) return;
      var skills = data.skills || [];
      if (!skills.length) {
        listWrap.appendChild(_sEl('p', 'No skills saved yet. Say "make a skill: ..." in Ask chat to create one.', 'muted'));
        return;
      }
      skills.forEach(function (sk) {
        var row = _sEl('div', '', 'skill-row');
        var info = _sEl('div', '');
        info.appendChild(_sEl('strong', sk.name + ' '));
        info.appendChild(_sEl('span', sk.description || '', 'muted'));
        var actions = _sEl('div', '', 'skill-actions');

        var toggle = document.createElement('input');
        toggle.type = 'checkbox';
        toggle.checked = !!sk.enabled;
        toggle.title = 'Enable or disable skill';
        toggle.addEventListener('change', function () {
          fetch('/api/skills/' + encodeURIComponent(sk.id) + '/toggle', {
            method: 'POST', headers: _sHeaders(), body: JSON.stringify({ enabled: toggle.checked })
          }).then(function (r) {
            if (!r.ok) { toggle.checked = !toggle.checked; statusLine.textContent = 'Could not update skill.'; }
          });
        });

        var viewBtn = _sEl('button', 'View', 'btn sm');
        viewBtn.type = 'button';
        viewBtn.addEventListener('click', function () {
          editorWrap.style.display = 'none';
          viewer.textContent = sk.full_text || '';
          viewer.style.display = viewer.style.display === 'none' ? 'block' : 'none';
        });

        var editBtn = _sEl('button', 'Edit', 'btn sm');
        editBtn.type = 'button';
        editBtn.addEventListener('click', function () {
          viewer.style.display = 'none';
          editorWrap.textContent = '';
          editorWrap.style.display = 'block';
          var ta = document.createElement('textarea');
          ta.className = 'field';
          ta.rows = 10;
          ta.style.width = '100%';
          ta.style.height = 'auto';
          ta.style.minHeight = '180px';
          ta.style.padding = '10px 14px';
          ta.style.resize = 'vertical';
          ta.value = sk.full_text || '';
          var saveBtn = _sEl('button', 'Review & Save skill', 'btn sm');
          saveBtn.type = 'button';
          var cancelBtn = _sEl('button', 'Cancel', 'btn sm');
          cancelBtn.type = 'button';
          cancelBtn.addEventListener('click', function () { editorWrap.style.display = 'none'; });
          saveBtn.addEventListener('click', function () {
            statusLine.textContent = '';
            fetch('/api/skills/' + encodeURIComponent(sk.id) + '/propose-edit', {
              method: 'POST', headers: _sHeaders(), body: JSON.stringify({ skill_text: ta.value })
            }).then(function (r) {
              return r.json().catch(function () { return {}; }).then(function (pb) {
                if (!r.ok) { statusLine.textContent = pb.detail || 'Could not prepare skill edit.'; return; }
                var confirmBtn = _sEl('button', 'Save skill', 'btn primary sm');
                confirmBtn.type = 'button';
                var previewBox = _sEl('pre', pb.arguments ? pb.arguments.skill_text : '', 'skill-viewer');
                editorWrap.textContent = '';
                editorWrap.appendChild(_sEl('p', 'Stays on this PC. Approve to save this SKILL.md:'));
                editorWrap.appendChild(previewBox);
                confirmBtn.addEventListener('click', function () {
                  confirmBtn.disabled = true;
                  fetch('/api/approvals/confirm', {
                    method: 'POST',
                    headers: _sHeaders(),
                    body: JSON.stringify({
                      token_id: pb.token_id,
                      signature: pb.signature,
                      action_type: pb.action_type,
                      target: pb.target,
                      arguments: pb.arguments,
                      diff_acknowledged: true
                    })
                  }).then(function (ar) {
                    if (!ar.ok) {
                      confirmBtn.disabled = false;
                      statusLine.textContent = 'Approval failed or expired.';
                      return;
                    }
                    editorWrap.style.display = 'none';
                    load();
                  }).catch(function () {
                    confirmBtn.disabled = false;
                    statusLine.textContent = 'Approval failed or expired.';
                  });
                });
                editorWrap.appendChild(confirmBtn);
                editorWrap.appendChild(cancelBtn);
              });
            });
          });
          editorWrap.appendChild(ta);
          editorWrap.appendChild(saveBtn);
          editorWrap.appendChild(cancelBtn);
        });

        var dlLink = _sEl('a', 'Download SKILL.md', 'btn sm');
        dlLink.href = '/api/skills/' + encodeURIComponent(sk.id) + '/download';
        dlLink.download = (sk.name || 'skill') + '-SKILL.md';

        var rmBtn = _sEl('button', 'Remove', 'btn sm');
        rmBtn.type = 'button';
        rmBtn.addEventListener('click', function () {
          fetch('/api/skills/' + encodeURIComponent(sk.id) + '/remove', {
            method: 'POST', headers: _sHeaders(), body: '{}'
          }).then(function (r) {
            if (!r.ok) { statusLine.textContent = 'Could not remove skill.'; return; }
            load();
          });
        });

        actions.appendChild(toggle);
        actions.appendChild(viewBtn);
        actions.appendChild(editBtn);
        actions.appendChild(dlLink);
        actions.appendChild(rmBtn);
        row.appendChild(info);
        row.appendChild(actions);
        listWrap.appendChild(row);
      });
    });
  }

  load();
}
