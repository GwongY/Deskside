/* ---------------------------------------------------------------- Lecture tips panel (read-only API, textContent only) */
function loadLectureTips(host) {
  var s = sec(host, 'Lecture recordings & exam tips', 'Read-only', 'quiet');
  var listBox = el('div'), tipsBox = el('div');
  tipsBox.style.marginTop = '10px';
  s.appendChild(listBox);
  s.appendChild(tipsBox);

  function showTips(recId) {
    clear(tipsBox);
    tipsBox.appendChild(el('div', 'muted small', 'Loading tips...'));
    getJSON('/api/lectures/' + encodeURIComponent(recId) + '/tips').then(function (d) {
      clear(tipsBox);
      var rec = d.recording || {};
      var head = el('div', 'sec-head');
      head.appendChild(el('h3', null, withCourse(rec.course, rec.title || 'Recording')));
      head.appendChild(el('span', 'tag quiet', cap(String(rec.tips_status || rec.status || 'pending'))));
      tipsBox.appendChild(head);
      if (rec.coverage_note) {
        tipsBox.appendChild(el('div', 'muted small', rec.coverage_note));
      }
      var tips = d.tips || [];
      if (!tips.length) {
        empty(tipsBox, 'No verified exam tips saved for this recording yet.');
        return;
      }
      var rows = tips.map(function (t) {
        var note = t.offer_deadline ? 'Date tip (not auto-saved)' : '';
        return {
          stamp: t.stamp || '-',
          kind: cap(String(t.kind || 'emphasis').replace(/_/g, ' ')),
          summary: t.summary || '',
          quote: t.quote || '',
          note: note
        };
      });
      table([
        ['Time', 'stamp'],
        ['Kind', 'kind'],
        ['Summary', 'summary'],
        ['Quote', 'quote'],
        ['Deadline', 'note']
      ], rows, tipsBox);
    }).catch(function (e) { clear(tipsBox); loadError(tipsBox, e); });
  }

  getJSON('/api/lectures').then(function (d) {
    var recs = d.recordings || [];
    if (!recs.length) {
      empty(listBox, 'No lecture recordings saved yet. Ask in chat to follow a course (for example, "get transcripts for <course>").');
      return;
    }
    var rows = recs.map(function (r) {
      return {
        id: r.id,
        course: r.course || '',
        title: r.title || '',
        recorded_at: r.recorded_at || '',
        status: cap(String(r.status || '').replace(/_/g, ' ')),
        tip_count: r.tip_count || 0,
        coverage_note: r.coverage_note || ''
      };
    });
    table([
      ['Course', 'course'],
      ['Title', 'title'],
      ['Date', 'recorded_at'],
      ['Status', 'status'],
      ['Tips', 'tip_count'],
      ['Coverage', 'coverage_note']
    ], rows, listBox);
    var btns = el('div', 'plan-btns');
    recs.slice(0, 12).forEach(function (r) {
      var label = 'View tips: ' + withCourse(r.course, String(r.title || ('#' + r.id)).slice(0, 40));
      var b = btn(label);
      b.onclick = function () { showTips(r.id); };
      btns.appendChild(b);
    });
    listBox.appendChild(btns);
  }).catch(function (e) { loadError(listBox, e); });
}
