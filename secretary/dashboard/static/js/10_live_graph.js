/* ---------------------------------------------------------------- live graph (canvas 2D, additive light) */
var Graph = (function () {
  var cv = $('gc'), ctx = cv.getContext('2d');
  var N = {
    inbox: {x: 20, y: 32, w: 160, h: 56, label: 'Inbox'}, calendar: {x: 20, y: 132, w: 160, h: 56, label: 'Calendar'},
    finance: {x: 20, y: 232, w: 160, h: 56, label: 'Finance Vault', sub: 'read-only'}, dev: {x: 20, y: 332, w: 160, h: 56, label: 'Dev Cortex'},
    notes: {x: 20, y: 432, w: 160, h: 56, label: 'Notes'},
    ingest: {x: 235, y: 222, w: 110, h: 56, label: 'Ingest'}, triage: {x: 365, y: 222, w: 110, h: 56, label: 'Triage'},
    extract: {x: 495, y: 222, w: 110, h: 56, label: 'Extract'}, verify: {x: 625, y: 222, w: 110, h: 56, label: 'Verify'},
    scout_propose: {x: 755, y: 222, w: 110, h: 56, label: 'Scout'}, commit: {x: 885, y: 222, w: 110, h: 56, label: 'Commit'},
    quarantine: {x: 595, y: 432, w: 170, h: 64, label: 'Quarantine', sub: '', q: true}
  };
  var keys = Object.keys(N), ST = STAGES;
  var heat = {}, alarm = {}, tint = {};
  keys.forEach(function (k) { heat[k] = 0; alarm[k] = 0; });
  function lerp(a, b, t) { return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]; }
  var E = {};
  ['inbox', 'calendar', 'finance', 'dev', 'notes'].forEach(function (s) {
    var n = N[s], cy = n.y + n.h / 2;
    E[s + '>ingest'] = {b: 'ingest', p: [[n.x + n.w / 2, cy], [n.x + n.w + 50, cy], [200, 250], [290, 250]], heat: 0};
  });
  for (var i = 0; i < 5; i++) {
    var a = N[ST[i]], b = N[ST[i + 1]], p0 = [a.x + a.w / 2, 250], p3 = [b.x + b.w / 2, 250];
    E[ST[i] + '>' + ST[i + 1]] = {b: ST[i + 1], p: [p0, lerp(p0, p3, 1 / 3), lerp(p0, p3, 2 / 3), p3], heat: 0};
  }
  function bz(p, t) { var u = 1 - t; return [u * u * u * p[0][0] + 3 * u * u * t * p[1][0] + 3 * u * t * t * p[2][0] + t * t * t * p[3][0], u * u * u * p[0][1] + 3 * u * u * t * p[1][1] + 3 * u * t * t * p[2][1] + t * t * t * p[3][1]]; }
  function measure(e) { var L = 0, prev = e.p[0]; for (var k = 1; k <= 24; k++) { var q = bz(e.p, k / 24); L += Math.hypot(q[0] - prev[0], q[1] - prev[1]); prev = q; } e.len = L; }
  function qEdge(stage) {   // from the stage that caught it down to Quarantine
    var key = stage + '>quarantine';
    if (!E[key]) {
      var n = N[stage], sx = n.x + n.w / 2;
      E[key] = {b: 'quarantine', alarm: true, heat: 0, p: [[sx, 250], [sx, 330], [680, 380], [680, 464]]};
      measure(E[key]);
    }
    return key;
  }
  Object.keys(E).forEach(function (k) { measure(E[k]); });
  qEdge('verify');
  var COL, TXT, TXT2, SPR, light = theme === 'light';
  function sprite(rgb) {
    var c = document.createElement('canvas'); c.width = c.height = 64; var x = c.getContext('2d');
    var g = x.createRadialGradient(32, 32, 0, 32, 32, 32);
    g.addColorStop(0, light ? 'rgba(' + rgb + ',1)' : 'rgba(255,255,255,1)'); g.addColorStop(.2, 'rgba(' + rgb + ',.95)'); g.addColorStop(.55, 'rgba(' + rgb + ',.25)'); g.addColorStop(1, 'rgba(' + rgb + ',0)');
    x.fillStyle = g; x.fillRect(0, 0, 64, 64); return c;
  }
  function setTheme() {
    light = theme === 'light';
    COL = light ? {blue: '37,99,235', teal: '13,148,136', red: '220,38,38', gray: '100,116,139'} : {blue: '110,170,255', teal: '45,212,191', red: '255,110,110', gray: '148,163,184'};
    var css = getComputedStyle(root); TXT = css.getPropertyValue('--text').trim(); TXT2 = css.getPropertyValue('--text2').trim();
    SPR = {}; Object.keys(COL).forEach(function (k) { SPR[k] = sprite(COL[k]); });
    kick();
  }
  var parts = [], rings = [], running = false, looping = false, last = 0, Sc = 1, ox = 0, oy = 0, dpr = 1;
  function size() {
    var r = cv.getBoundingClientRect(); if (!r.width) return;
    dpr = Math.min(devicePixelRatio || 1, 2);
    cv.width = Math.round(r.width * dpr); cv.height = Math.round(r.height * dpr);
    Sc = Math.min(r.width / 1030, r.height / 540); ox = (r.width - 1000 * Sc) / 2; oy = (r.height - 528 * Sc) / 2;
  }
  function particle(route, color, speed, onNode) {
    parts.push({route: route, i: 0, t: 0, delay: 0, speed: speed || 250, color: color, trail: [], done: false, fade: 1, onNode: onNode});
  }
  function prevStage(stage) { var i = ST.indexOf(stage); return i <= 0 ? 'inbox' : ST[i - 1]; }
  function event(e, suppressMotion) {   // one real pipeline event: a stage lit, a particle along the edge into it
    var n = e.node; if (!N[n] || !running) return;
    if (e.status === 'running' && ST.indexOf(n) >= 0) {
      heat[n] = 1; delete tint[n];
      if (!reduce && !suppressMotion) particle([prevStage(n) + '>' + n], 'blue', 260);
    } else if (e.status === 'ok') heat[n] = 1;
    else if (e.status === 'dead_letter') alarm[n] = 1;
    else if (e.status === 'quarantined') {
      alarm[n] = 1;
      if (ST.indexOf(n) >= 0 && !reduce && !suppressMotion) particle([qEdge(n)], 'red', 200);
      if (suppressMotion === false || reduce) rings.push({x: N[n].x + N[n].w / 2, y: N[n].y + N[n].h / 2, age: 0});
    }
    kick();
  }
  function attack(stage) {   // the test mail travels to the stage that caught it, then drops into Quarantine
    var idx = ST.indexOf(stage); if (idx < 0) { idx = ST.indexOf('verify'); stage = 'verify'; }
    var route = ['inbox>ingest'];
    for (var k = 0; k < idx; k++) route.push(ST[k] + '>' + ST[k + 1]);
    route.push(qEdge(stage));
    var cx = N[stage].x + N[stage].w / 2, cy = N[stage].y + N[stage].h / 2;
    function ring() { rings.push({x: cx, y: cy, age: 0}, {x: cx, y: cy, age: -.2}, {x: cx, y: cy, age: -.4}); }
    if (reduce) { alarm[stage] = 1; alarm.quarantine = 1; ring(); caught(stage); kick(); return; }
    particle(route, 'red', 340, function (n) {
      if (n === stage) { ring(); caught(stage); this.speed = 190; }
      if (n === 'quarantine') rings.push({x: 680, y: 464, age: 0, small: true});
    });
    kick();
  }
  function update(dt) {
    parts.forEach(function (p) {
      if (p.done) { p.fade -= dt * 2.2; return; }
      var e = E[p.route[p.i]];
      p.t += p.speed * dt / e.len; e.heat = Math.min(1, e.heat + dt * 4);
      if (p.t >= 1) {
        heat[e.b] = 1; tint[e.b] = p.color === 'red' ? COL.red : null;
        if (p.color === 'red' && (e.b === 'quarantine')) alarm[e.b] = 1;
        if (p.onNode) p.onNode(e.b);
        if (p.i + 1 >= p.route.length) { p.done = true; p.t = 1; } else { p.i++; p.t -= 1; }
      }
      p.trail.unshift(bz(E[p.route[p.i]].p, Math.min(p.t, 1))); if (p.trail.length > 20) p.trail.pop();
    });
    parts = parts.filter(function (p) { return p.fade > 0; });
    keys.forEach(function (k) { heat[k] = Math.max(0, heat[k] - dt * .9); alarm[k] = Math.max(0, alarm[k] - dt * .22); });
    Object.keys(E).forEach(function (k) { E[k].heat = Math.max(0, E[k].heat - dt * .8); });
    rings.forEach(function (r) { r.age += dt; }); rings = rings.filter(function (r) { return r.age < 1.6; });
  }
  function busy() {
    return parts.length > 0 || rings.length > 0 || keys.some(function (k) { return heat[k] > .01 || alarm[k] > .01; }) ||
           Object.keys(E).some(function (k) { return E[k].heat > .01; });
  }
  function draw(now) {
    ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, cv.width, cv.height);
    ctx.setTransform(Sc * dpr, 0, 0, Sc * dpr, ox * dpr, oy * dpr);
    var qalarm = Math.max(alarm.quarantine, Object.keys(alarm).reduce(function (m, k) { return ST.indexOf(k) >= 0 ? Math.max(m, alarm[k]) : m; }, 0));
    Object.keys(E).forEach(function (k) {
      var e = E[k];
      if (e.alarm && !(e.heat > .01 || qalarm > .01 || k === 'verify>quarantine')) return;
      ctx.beginPath(); ctx.moveTo(e.p[0][0], e.p[0][1]); ctx.bezierCurveTo(e.p[1][0], e.p[1][1], e.p[2][0], e.p[2][1], e.p[3][0], e.p[3][1]);
      if (e.alarm) {
        ctx.setLineDash([6, 6]); ctx.lineDashOffset = reduce ? 0 : -now * .03;
        ctx.strokeStyle = 'rgba(' + COL.red + ',' + (.5 + .5 * Math.max(qalarm, e.heat)) + ')'; ctx.lineWidth = 2; ctx.stroke(); ctx.setLineDash([]);
      } else {
        ctx.strokeStyle = light ? 'rgba(71,85,105,.28)' : 'rgba(169,180,200,.22)'; ctx.lineWidth = 1.5; ctx.stroke();
        ctx.setLineDash([2, 12]); ctx.lineDashOffset = reduce ? 0 : -now * .025;   // the line is open and listening
        ctx.strokeStyle = 'rgba(' + COL.blue + ',' + (light ? .35 : .28) + ')'; ctx.lineWidth = 2.5; ctx.lineCap = 'round'; ctx.stroke(); ctx.setLineDash([]);
        if (e.heat > .01) { ctx.strokeStyle = 'rgba(' + COL.blue + ',' + (e.heat * .7) + ')'; ctx.lineWidth = 3; ctx.stroke(); }
      }
    });
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    keys.forEach(function (k) {
      var n = N[k], g = Math.max(heat[k], alarm[k]), red = n.q || alarm[k] > .02;
      var col = red ? COL.red : (tint[k] && heat[k] > .02) ? tint[k] : ST.indexOf(k) >= 0 ? COL.teal : COL.blue;
      ctx.save();
      if (g > .02) { ctx.shadowColor = 'rgba(' + col + ',' + (.85 * g) + ')'; ctx.shadowBlur = 30 * g; }
      ctx.beginPath(); ctx.roundRect(n.x, n.y, n.w, n.h, 14);
      ctx.fillStyle = n.q ? (light ? 'rgba(254,226,226,.92)' : 'rgba(64,18,26,.80)') : (light ? 'rgba(255,255,255,.90)' : 'rgba(13,20,38,.88)');
      ctx.fill(); ctx.restore();
      ctx.beginPath(); ctx.roundRect(n.x + .5, n.y + .5, n.w - 1, n.h - 1, 14);
      ctx.lineWidth = red || g > .02 ? 1.5 + g * 1.5 : 1;
      ctx.strokeStyle = red ? 'rgba(' + COL.red + ',' + (n.q ? .9 : .5 + .5 * alarm[k]) + ')' : g > .02 ? 'rgba(' + col + ',' + (.3 + .7 * g) + ')' : (light ? 'rgba(15,23,42,.14)' : 'rgba(255,255,255,.14)');
      ctx.stroke();
      var cx = n.x + n.w / 2, cy = n.y + n.h / 2;
      ctx.fillStyle = red && (n.q || alarm[k] > .3) ? 'rgb(' + COL.red + ')' : TXT;
      ctx.font = '600 17px "Noto Sans HK", system-ui, sans-serif';
      var sub = k === 'quarantine' ? (S.quarantined === null ? '' : S.quarantined + ' held as data') : n.sub;
      if (sub) { ctx.fillText(n.label, cx, cy - 10); ctx.font = '400 16px "Noto Sans HK", system-ui, sans-serif'; ctx.fillStyle = TXT2; ctx.fillText(sub, cx, cy + 12); }
      else ctx.fillText(n.label, cx, cy + 1);
    });
    rings.forEach(function (r) {
      if (r.age < 0) return; var k = r.age / 1.6;
      ctx.beginPath(); ctx.arc(r.x, r.y, (r.small ? 22 : 34) + k * (r.small ? 90 : 230), 0, Math.PI * 2);
      ctx.strokeStyle = 'rgba(' + COL.red + ',' + ((1 - k) * .75) + ')'; ctx.lineWidth = 2.5 * (1 - k) + .5; ctx.stroke();
    });
    ctx.globalCompositeOperation = light ? 'source-over' : 'lighter';
    parts.forEach(function (p) {
      if (!p.trail.length) return;
      var s = SPR[p.color], al = p.done ? Math.max(0, p.fade) : 1, big = p.color === 'red' ? 46 : 30;
      for (var i = p.trail.length - 1; i >= 0; i--) {
        var q = p.trail[i], k = 1 - i / p.trail.length, sz = big * (.3 + .7 * k);
        ctx.globalAlpha = al * k * (i ? .45 : 1); ctx.drawImage(s, q[0] - sz / 2, q[1] - sz / 2, sz, sz);
      }
    });
    ctx.globalAlpha = 1; ctx.globalCompositeOperation = 'source-over';
  }
  function loop(now) {
    if (!running) { looping = false; return; }
    var dt = Math.min(.05, (now - last) / 1000); last = now;
    if (!document.hidden) { update(dt); draw(now); }
    if (reduce && !busy()) { looping = false; return; }
    requestAnimationFrame(loop);
  }
  function kick() {
    if (!running) return;
    if (!looping) { looping = true; last = performance.now(); requestAnimationFrame(loop); }
  }
  addEventListener('resize', function () { if (running) { size(); kick(); } });
  setTheme();
  return {
    start: function () { size(); running = true; draw(performance.now()); kick(); },
    stop: function () { running = false; },
    event: event, attack: attack, setTheme: setTheme,
    screenPos: function (stage) {
      var n = N[stage]; if (!n || !running) return null;
      var r = cv.getBoundingClientRect();
      return {x: r.left + ox + (n.x + n.w / 2) * Sc, y: r.top + oy + (n.y + n.h / 2) * Sc};
    }
  };
})();

