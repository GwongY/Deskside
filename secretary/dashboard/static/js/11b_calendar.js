/* ---------------------------------------------------------------- the calendar on the Schedule page
   Names and places can come from other people's calendars: textContent only. */
var CAL_SHOW = 7;

function calField(form, label, input) {
  var l = el('label', 'cal-field'); l.appendChild(el('span', 'muted', label)); l.appendChild(input); form.appendChild(l); return input;
}
function calInput(type, value) { var i = el('input', 'field'); i.type = type; i.value = value || ''; return i; }
/* The last day of an event that lasts several days, after its first day moved. */
function calLast(ev, day) {
  if (!ev || !ev.last_day) return null;
  var gap = Date.parse(ev.last_day) - Date.parse(ev.day);
  return new Date(Date.parse(day) + gap).toISOString().slice(0, 10);
}
function calSay(box, text) { box.textContent = text || ''; }

/* Add or change one event. `ev` is null for a new one; `on` is the day that was pressed. */
function calForm(ev, on, done) {
  var f = el('form', 'cal-form region'), msg = el('div', 'pl-msg');
  msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  f.appendChild(el('h3', null, ev ? 'Change this event' : 'Add an event'));
  var title = calField(f, 'What', calInput('text', ev && ev.title)); title.maxLength = 200;
  var day = calField(f, 'Day', calInput('date', on));
  var start = calField(f, 'From (leave empty for all day)', calInput('time', ev ? ev.start : ''));
  var end = calField(f, 'Until', calInput('time', ev ? ev.end : ''));
  var place = calField(f, 'Where', calInput('text', ev && ev.place)); place.placeholder = 'Optional';
  var repeat = el('select', 'field');
  [['', 'Does not repeat'], ['daily', 'Every day'], ['weekly', 'Every week'], ['monthly', 'Every month'], ['yearly', 'Every year']].forEach(function (o) {
    var op = el('option', null, o[1]); op.value = o[0]; repeat.appendChild(op);
  });
  repeat.value = ev ? ev.repeat : ''; calField(f, 'Repeats', repeat);
  var ring = calField(f, 'Remind me', remindSelect(ev ? ev.remind : -1)), picked = false;
  ring.onchange = function () { picked = true; };
  if (!ev) start.addEventListener('input', function () { if (!picked) ring.value = start.value ? '30' : '-1'; });
  var only = null;
  if (ev && ev.repeats) {
    only = el('select', 'field');
    [['day', 'Only this day'], ['all', 'Every time']].forEach(function (o) { var op = el('option', null, o[1]); op.value = o[0]; only.appendChild(op); });
    calField(f, 'Change', only);
    day.value = on;
    repeat.parentNode.hidden = true;
    only.onchange = function () { var all = only.value === 'all'; repeat.parentNode.hidden = !all; day.value = all ? ev.day : on; };
  }
  if (ev && ev.imported) f.appendChild(el('div', 'muted', 'This changes the copy in this app only. The calendar it came from stays as it is.'));
  var row = el('div', 'btns'), save = btn(ev ? 'Save' : 'Add', 'primary'), no = btn('Cancel');
  save.type = 'submit'; row.appendChild(save); no.onclick = function () { f.remove(); };
  function onlyOn() { return only && only.value === 'day' ? on : null; }
  function finish(p) {
    save.disabled = true;
    p.then(function (r) { if (r.httpOk === false) { calSay(msg, r.message); save.disabled = false; } else done(); })
      .catch(function () { calSay(msg, 'That did not work. Please try again.'); save.disabled = false; });
  }
  if (ev) {
    var del = btn('Remove'), sure = false;
    del.onclick = function () {
      if (!sure) { sure = true; del.textContent = onlyOn() ? 'Remove this day?' : 'Remove it?'; return; }
      var q = onlyOn() ? '?only_on=' + onlyOn() : '';
      finish(sendJSON('DELETE', '/api/calendar/events/' + ev.id + q));
    };
    row.appendChild(del);
  }
  row.appendChild(no); f.appendChild(row); f.appendChild(msg);
  f.onsubmit = function (e) {
    e.preventDefault();
    if (!title.value.trim()) { calSay(msg, 'Give the event a name.'); title.focus(); return; }
    if (!day.value) { calSay(msg, 'Choose a day.'); day.focus(); return; }
    var body = {title: title.value, day: day.value, start: start.value || null, end: start.value ? (end.value || null) : null, place: place.value,
                notes: ev ? ev.notes : '', repeat: onlyOn() ? '' : repeat.value, only_on: onlyOn(), remind: picked ? Number(ring.value) : null,
                last_day: calLast(ev, day.value)};
    finish(sendJSON(ev ? 'PUT' : 'POST', '/api/calendar/events' + (ev ? '/' + ev.id : ''), body));
  };
  setTimeout(function () { title.focus(); }, 0);
  return f;
}

/* How to get the private link, for each calendar. */
var CAL_HELP = {
  'Google Calendar': ['On a computer, open calendar.google.com and press the gear, then Settings.', 'On the left, choose your calendar, then Integrate calendar.',
    'Copy "Secret address in iCal format" and paste it here.'],
  'Outlook': ['Open Outlook on the web, press the gear, then Calendar, then Shared calendars.', 'Under Publish a calendar, choose your calendar and Can view all details, then Publish.',
    'Copy the ICS link and paste it here. A work or school account may not allow this.'],
  'Apple Calendar': ['Apple only gives a link for a calendar that is public: anyone who has the link can see it.', 'In Calendar on iPhone or Mac, open the calendar\'s sharing settings and turn on Public Calendar.',
    'Copy the link and paste it here. To keep it private, bring in a file instead.']
};
function calConnect(done) {
  var f = el('form', 'cal-form region'), msg = el('div', 'pl-msg');
  msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  f.appendChild(el('h3', null, 'Connect a calendar'));
  f.appendChild(el('p', 'muted', 'I read it by myself every half hour while the app is on. I never change it.'));
  var pick = el('div', 'btns'), steps = el('ol', 'cal-steps');
  Object.keys(CAL_HELP).forEach(function (k, i) {
    var b = btn(k);
    b.onclick = function () {
      Array.prototype.forEach.call(pick.children, function (c) { c.setAttribute('aria-pressed', String(c === b)); });
      clear(steps); CAL_HELP[k].forEach(function (t) { steps.appendChild(el('li', null, t)); });
    };
    pick.appendChild(b); if (i === 0) b.onclick();
  });
  f.appendChild(pick); f.appendChild(steps);
  var link = calField(f, 'Private link', calInput('password')); link.autocomplete = 'off'; link.placeholder = 'Paste it here';
  f.appendChild(el('div', 'muted', 'The link works like a key: anyone who has it can read that calendar. I keep it locked on this PC and never show it again.'));
  var row = el('div', 'btns'), go = btn('Connect', 'primary'), no = btn('Cancel'); go.type = 'submit';
  no.onclick = function () { f.remove(); }; row.appendChild(go); row.appendChild(no); f.appendChild(row); f.appendChild(msg);
  f.onsubmit = function (e) {
    e.preventDefault(); go.disabled = true; calSay(msg, 'Reading the calendar…');
    sendJSON('POST', '/api/calendar/connect', {link: link.value}).then(function (r) {
      if (r.httpOk === false) { calSay(msg, r.message); go.disabled = false; } else done(r.message);
    }).catch(function () { calSay(msg, 'That did not work. Please try again.'); go.disabled = false; });
  };
  return f;
}

function loadCalendar(host) {
  var s = host.appendChild(el('div')), bar = el('div', 'btns'), msg = el('div', 'pl-msg'), formBox = el('div'), body = el('div');
  msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
  [bar, msg, formBox, body].forEach(function (n) { s.appendChild(n); });
  var from = S.calFrom || null, chosen = S.calDay || null;  // kept while the app is open
  function open(form) { clear(formBox); formBox.appendChild(form); form.scrollIntoView({block: 'nearest'}); }
  function done(text) { clear(formBox); calSay(msg, typeof text === 'string' ? text : 'Saved.'); draw(); }
  function today() { return new Date().toLocaleDateString('en-CA', {timeZone: HKT}); }

  var add = btn('Add an event', 'primary'); add.onclick = function () { open(calForm(null, chosen || today(), done)); }; bar.appendChild(add);
  var con = btn('Connect a calendar'); con.onclick = function () { open(calConnect(done)); }; bar.appendChild(con);
  var file = el('input'); file.type = 'file'; file.accept = '.ics,text/calendar'; file.hidden = true;
  var imp = btn('Bring in a calendar file'); imp.onclick = function () { file.click(); };
  file.onchange = function () {
    var f = file.files && file.files[0]; if (!f) return;
    calSay(msg, 'Reading ' + f.name + '…');
    fetch('/api/calendar/import', {method: 'POST', headers: {'Content-Type': 'text/calendar', 'X-Filename': encodeURIComponent(f.name), 'X-Secretary-Request': '1'}, body: f})
      .then(function (r) { return r.json().then(function (b) { if (r.ok) done(b.message); else calSay(msg, b.detail || 'That file could not be read.'); }); })
      .catch(function () { calSay(msg, 'That file could not be read.'); });
    file.value = '';
  };
  bar.appendChild(imp); bar.appendChild(file);

  function edit(e) {
    getJSON('/api/calendar/events/' + e.id).then(function (ev) { open(calForm(ev, e.start.slice(0, 10), done)); })
      .catch(function () { calSay(msg, 'That event is no longer in the calendar.'); draw(); });
  }
  function line(e) {
    var own = e.kind === 'event' && e.id !== null, r = el(own ? 'button' : 'div', 'row cal-row');
    if (own) { r.type = 'button'; r.setAttribute('aria-label', 'Change ' + e.title); r.onclick = function () { edit(e); }; }
    var last = e.end.slice(0, 10) !== e.start.slice(0, 10) && !e.all_day ? ' (' + fmtDay(e.end) + ')' : '';
    r.appendChild(el('div', 'time', e.all_day ? 'All day' : e.item_id ? fmtTime(e.start) : fmtTime(e.start) + ' to ' + fmtTime(e.end) + last));
    if (!e.item_id) {
      r.appendChild(el('div', 'title', e.title + (e.place ? ', ' + e.place : '')));
      r.appendChild(el('div', 'meta', e.calendar + (e.repeats && e.kind === 'event' ? ', repeats' : '')));
      return r;
    }
    r.appendChild(sourceTitle((e.kind === 'deadline' ? 'Due: ' : '') + e.title, e.item_id));
    sourceBlock(e).forEach(function (n) { r.appendChild(n); });
    itemTools({item_id: e.item_id, title: e.title, start: e.start, time_known: e.all_day ? 0 : 1, note: e.note, also_in: e.also_in, remind: e.remind}).forEach(function (n) { r.appendChild(n); });
    return r;
  }
  /* Every day an event touches; it ends just before its end time. */
  function touches(e, key) {
    var first = e.start.slice(0, 10), last = new Date(Math.max(Date.parse(e.end) - 1, Date.parse(e.start))).toLocaleDateString('en-CA', {timeZone: HKT});
    return first <= key && key <= last;
  }
  function monday(key) { return dayKeyPlus(key, -((new Date(key + 'T12:00:00+08:00').getUTCDay() + 6) % 7)); }
  function noon(key) { return key + 'T12:00:00+08:00'; }
  function week(d) {
    var grid = el('div', 'cal-week'), list = el('div'), cells = {};
    function pick(key) {
      chosen = S.calDay = key;
      Object.keys(cells).forEach(function (k) { cells[k].setAttribute('aria-pressed', String(k === key)); });
      clear(list); list.appendChild(el('h2', 'cal-day', key === today() ? 'Today' : fmtDay(noon(key))));
      var on = d.events.filter(function (e) { return touches(e, key); });
      if (!on.length) empty(list, 'Nothing on this day.');
      on.forEach(function (e) { list.appendChild(line(e)); });
    }
    for (var i = 0; i < d.days; i++) (function (key) {
      var c = el('button', 'cal-cell' + (key === today() ? ' is-today' : '')), on = d.events.filter(function (e) { return touches(e, key); });
      c.type = 'button'; c.setAttribute('aria-label', fmtDay(noon(key)) + ', ' + (on.length ? plural(on.length, 'item', 'items') : 'nothing'));
      var head = el('span', 'cal-head');
      head.appendChild(el('span', null, new Date(noon(key)).toLocaleDateString('en-GB', {timeZone: HKT, weekday: 'short'})));
      head.appendChild(el('b', 'num', String(+key.slice(8)))); c.appendChild(head);
      on.slice(0, 4).forEach(function (e) {
        var chip = el('span', 'cal-chip' + (e.kind === 'deadline' ? ' due' : ''));
        if (!e.all_day) chip.appendChild(el('b', 'num', fmtTime(e.start)));
        chip.appendChild(el('span', null, e.title)); c.appendChild(chip);
      });
      if (on.length > 4) c.appendChild(el('span', 'cal-more', (on.length - 4) + ' more'));
      if (on.length) c.appendChild(el('span', 'cal-count num', String(on.length)));
      c.onclick = function () { pick(key); };
      cells[key] = c; grid.appendChild(c);
    })(dayKeyPlus(d.start, i));
    body.appendChild(grid); body.appendChild(list);
    pick(cells[chosen] ? chosen : cells[today()] ? today() : d.start);
  }
  function paint(d) {
    clear(body);
    var clashBox = body;
    if (d.clashes.length > 1) {  // several: one line that opens
      clashBox = el('details', 'cal-clashes'); clashBox.appendChild(el('summary', null, d.clashes.length + ' things are at the same time as something else')); body.appendChild(clashBox);
    }
    d.clashes.forEach(function (c) {
      var box = el('div', 'cal-clash');
      box.appendChild(el('span', 'tag notice', 'Same time'));
      box.appendChild(el('div', null, c.a.title + ' and ' + c.b.title + ' overlap on ' + fmtWhen(c.b.start) + '.'));
      if (c.free.length) {
        box.appendChild(el('div', 'muted', c.move + ' could move to ' + c.free.map(fmtWhen).join(' or ') + '.'));
        var fix = btn('Help me fix it'); fix.onclick = function () { openAsk('Fix the clash in my calendar'); }; box.appendChild(fix);
      }
      clashBox.appendChild(box);
    });
    var nav = el('div', 'btns cal-nav'), back = btn('Earlier'), now = btn('This week'), next = btn('Later');
    function go(n) { from = S.calFrom = dayKeyPlus(d.start, n); chosen = S.calDay = null; draw(); }
    back.onclick = function () { go(-CAL_SHOW); }; next.onclick = function () { go(CAL_SHOW); };
    now.onclick = function () { from = S.calFrom = null; chosen = S.calDay = null; draw(); };
    nav.appendChild(back); nav.appendChild(now); nav.appendChild(next);
    nav.appendChild(el('b', 'cal-span', fmtDay(noon(d.start)) + ' to ' + fmtDay(noon(dayKeyPlus(d.start, d.days - 1)))));
    body.appendChild(nav);
    week(d);
    drawNotForYou(body, d.not_for_you);
    if (d.calendars.length) {
      body.appendChild(el('h2', 'cal-day', 'Your calendars'));
      d.calendars.forEach(function (c) {
        var r = el('div', 'row cal-row'), rm = btn('Remove'), sure = false;
        r.appendChild(el('div', 'title', c.name));
        r.appendChild(el('div', 'meta', c.last_error || plural(c.events, 'event', 'events') + (c.kind === 'link' ? ', checked ' : ', brought in ') + fmtWhen(c.last_sync_at)));
        rm.setAttribute('aria-label', 'Remove ' + c.name);
        rm.onclick = function () {
          if (!sure) { sure = true; rm.textContent = 'Remove its events too?'; return; }
          sendJSON('DELETE', '/api/calendar/calendars/' + c.id).then(function () { done(c.name + ' was removed from this app.'); });
        };
        r.appendChild(rm); body.appendChild(r);
      });
    }
  }
  function draw() {
    return getJSON('/api/calendar/events?days=' + CAL_SHOW + '&start=' + (from || monday(today()))).then(paint).catch(function (e) { clear(body); loadError(body, e); });
  }
  draw();
  sendJSON('POST', '/api/calendar/sync').then(function (r) { if (r.read && !formBox.firstChild) draw(); }).catch(function () {});
}
