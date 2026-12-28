/* ---------------------------------------------------------------- fill a PDF form: upload, one approval card, download */
var attachBtn = $('chat-attach'), fileInput = $('chat-file'), askPane = $('pane-ask');
function uploadForm(file) {
  if (!file) return;
  if (S.view !== 'ask') location.hash = '#ask';
  if (file.type !== 'application/pdf' && !/\.pdf$/i.test(file.name || '')) { add(el('div', 'msg-err', 'Only PDF forms can be filled in.')); return; }
  add(el('div', 'msg-user seq', 'Fill in this form: ' + file.name));  // the file name is untrusted: textContent only
  var thinking = add(typingEl());
  S.chatBusy = true; updateEnergy();
  file.arrayBuffer().then(function (buf) {
    return fetch('/api/forms', {method: 'POST', headers: {'Content-Type': 'application/pdf', 'X-Filename': encodeURIComponent(file.name)}, body: buf});
  }).then(function (r) {
    return r.json().catch(function () { return {}; }).then(function (b) { return {ok: r.ok, body: b}; });
  }).then(function (res) {
    thinking.remove();
    if (!res.ok) { add(el('div', 'msg-err', (res.body && res.body.detail) || 'That form could not be read.')); return; }
    var b = res.body;
    add(el('div', 'msg-bot seq', b.message || ''));
    if (b.card) add(approvalCard(b.card));
    updateWarm();
  }).catch(function (e) {
    if (thinking.parentNode) thinking.remove();
    add(el('div', 'msg-err', 'Could not reach the local workspace: ' + e.message));
  }).then(function () { S.chatBusy = false; updateEnergy(); });
}
attachBtn.addEventListener('click', function () { fileInput.click(); });
fileInput.addEventListener('change', function () { var f = fileInput.files && fileInput.files[0]; fileInput.value = ''; uploadForm(f); });
['dragenter', 'dragover'].forEach(function (t) {
  askPane.addEventListener(t, function (e) { if (e.dataTransfer && e.dataTransfer.types && Array.prototype.indexOf.call(e.dataTransfer.types, 'Files') >= 0) { e.preventDefault(); askPane.classList.add('drop-on'); } });
});
['dragleave', 'drop'].forEach(function (t) {
  askPane.addEventListener(t, function () { askPane.classList.remove('drop-on'); });
});
askPane.addEventListener('drop', function (e) {
  if (!e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
  e.preventDefault(); uploadForm(e.dataTransfer.files[0]);
});

