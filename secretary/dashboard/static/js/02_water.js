/* ---------------------------------------------------------------- water (WebGL2) */
// The flow's phase is added up frame by frame (time x speed), never computed as total time x speed: with the
// product, a change of speed (energy 0 -> 1 when chat is busy) moved the water by 1.6 x every second since the
// page opened, so after a few minutes the water raced and shook for a second after each tab switch. A frame
// gap is capped at 50 ms, so after a hidden tab or a pause the water carries on from where it stopped.
var WATER_MAX_STEP_MS = 50;
function waterPhaseStep(phase, lastT, now, energy) {
  var dt = lastT === null ? 0 : Math.min(Math.max(now - lastT, 0), WATER_MAX_STEP_MS);
  return phase + dt / 1000 * (1 + 1.6 * energy);
}
var Water = (function () {
  var cv = $('water');
  var api = {energy: 0, energyT: 0, warmX: .8, warm: 0, warmT: 0, alarm: [.5, .5, -1e9, 0], rips: [], ok: false,
             ripple: function () {}, alarmAt: function () {}, setEnabled: function () {}, redraw: function () {}, setTheme: function () {}};
  var gl = cv.getContext('webgl2', {antialias: false, alpha: false, powerPreference: 'high-performance'});
  if (!gl) { root.classList.add('no-webgl'); return api; }
  var VS = '#version 300 es\nin vec2 a; void main(){ gl_Position = vec4(a, 0., 1.); }';
  var FS = [
'#version 300 es',
'precision highp float;',
'uniform vec2 uRes; uniform float uTime; uniform float uPhase; uniform float uLight; uniform float uEnergy; uniform vec4 uTint;',
'uniform vec3 uWarm; uniform vec4 uAlarm; uniform vec4 uRip[4];',
'uniform vec4 uPanels[6];',
'out vec4 o;',
'float panelMask(){',
'  vec2 f = vec2(gl_FragCoord.x, uRes.y - gl_FragCoord.y);',
'  float m = 0.;',
'  for (int i = 0; i < 6; i++){',
'    vec4 r = uPanels[i]; if (r.z <= 0.) continue;',
'    vec2 q = abs(f - (r.xy + r.zw*.5)) - (r.zw*.5 - 14.);',
'    float d = length(max(q, 0.)) + min(max(q.x, q.y), 0.) - 14.;',
'    m = max(m, 1. - smoothstep(-1., 1., d));',
'  }',
'  return m;',
'}',
'float h11(float n){ return fract(sin(n*127.1)*43758.5453); }',
'float h21(vec2 p){ p = fract(p*vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x*p.y); }',
'float vn(vec2 p){ vec2 i = floor(p), f = fract(p); vec2 u = f*f*(3. - 2.*f);',
'  return mix(mix(h21(i), h21(i + vec2(1, 0)), u.x), mix(h21(i + vec2(0, 1)), h21(i + vec2(1, 1)), u.x), u.y); }',
'float fbm(vec2 p){ float v = 0., a = .5; for (int i = 0; i < 4; i++){ v += a*vn(p); p = p*2.03 + vec2(1.7, 9.2); a *= .5; } return v; }',
'vec2 push(vec2 p, vec2 c, float amt){ vec2 d = p - c; float l = length(d); return l > 1e-4 ? d/l*amt : vec2(0.); }',
'void main(){',
'  vec2 uv = gl_FragCoord.xy/uRes;',
'  float asp = uRes.x/uRes.y;',
'  vec2 p = vec2(uv.x*asp, uv.y);',
'  float t = uPhase;',
'  float fr = panelMask();',
'  for (int i = 0; i < 4; i++){',
'    vec4 r = uRip[i]; if (r.w <= 0.) continue;',
'    vec2 c = vec2(r.x*asp, r.y); float l = length(p - c);',
'    float w = sin(l*80. - r.z*10.)*exp(-r.z*1.2)*exp(-l*6.)*r.w;',
'    p += push(p, c, w*.006*(1. - .7*fr));',
'  }',
'  vec2 ac = vec2(uAlarm.x*asp, uAlarm.y);',
'  float al = length(p - ac), front = uAlarm.z*.62;',
'  float aw = exp(-pow((al - front)*7., 2.))*uAlarm.w*exp(-uAlarm.z*.5);',
'  p += push(p, ac, sin((al - front)*46.)*aw*.016);',
'  float sw = fbm(vec2(p.x*1.1 + t*.015, p.y*2.6 - t*.04));',
'  float yy = max(p.y, .02);',
'  float s = vn(vec2(p.x*7. + sin(p.y*35. + t*1.2)*.4, p.y*70./(.3 + yy) - t*1.));',
'  float streak = mix(smoothstep(.5, .9, s), .32, fr*.85);',
'  vec3 lamps = vec3(0.);',
'  for (int i = 0; i < 13; i++){',
'    float fi = float(i);',
'    float x0 = (h11(fi + 1.)*1.08 - .04)*asp + sin(t*.025 + fi*1.7)*.05;',
'    float w = (.010 + h11(fi + 7.)*.040)*(1. + 2.2*fr);',
'    float wob = (sin(p.y*48. - t*1.6 + fi*3.1)*.010 + (vn(vec2(p.y*26., t*.35 + fi*5.)) - .5)*.024)*(1. - .8*fr);',
'    float dx = (p.x + wob - x0)/w;',
'    float fade = smoothstep(-.15, 1.05, p.y)*(.45 + .55*h11(fi + 3.));',
'    float k = h11(fi + 11.);',
'    vec3 c = k < .35 ? vec3(.23, .51, .96) : k < .62 ? vec3(.16, .80, .72) : k < .86 ? vec3(.49, .80, .99) : vec3(.85, .91, 1.);',
'    lamps += c*exp(-dx*dx)*fade/(1. + 1.2*fr);',
'  }',
'  { float wob = sin(p.y*46. - t*1.4)*.012; float dx = (p.x + wob - uWarm.x*asp)/(.055*(1. + 1.5*fr));',
'    lamps += vec3(.97, .70, .22)*exp(-dx*dx)*uWarm.y*smoothstep(-.15, 1.05, p.y)*(.8 + .2*sin(uTime*1.7)); }',
'  { float dx = (p.x - ac.x)/.07;',
'    lamps += vec3(1., .32, .32)*exp(-dx*dx)*uAlarm.w*exp(-uAlarm.z*.45)*smoothstep(-.15, 1.05, p.y); }',
'  float glint = .18 + 1.05*streak;',
'  vec3 refl = lamps*glint;',
'  float y = uv.y;',
'  vec3 cd = mix(vec3(.010, .020, .048), vec3(.030, .062, .135), pow(y, 1.5));',
'  cd += vec3(.02, .05, .13)*smoothstep(.35, .9, sw);',
'  cd += vec3(.07, .15, .34)*exp(-pow((1. - y)*4.5, 2.))*(.75 + .25*sw);',
'  cd += refl*.95;',
'  cd += vec3(1., .4, .4)*aw*.5;',
'  vec3 cl = mix(vec3(.835, .875, .93), vec3(.93, .95, .98), y);',
'  cl -= vec3(.035, .025, .0)*smoothstep(.35, .9, sw);',
'  cl = mix(cl, cl*.78 + refl*.34, clamp(length(lamps)*glint*.75, 0., 1.));',
'  cl += vec3(1.)*streak*.05;',
'  cl += vec3(.9, .2, .2)*aw*.35;',
'  vec3 c = mix(cd, cl, uLight);',
'  if (uTint.w > .5) {  // the owner\'s own colour: the same water, painted in it',
'    float l0 = dot(c, vec3(.299, .587, .114));',
'    c = uLight > .5 ? uTint.rgb*clamp(l0/.9, .8, 1.05) : uTint.rgb*(.8 + 1.2*l0) + vec3(.22*l0);',
'  }',
'  vec2 q = (uv - .5)*vec2(1.1, 1.4);',
'  c *= 1. - mix(.45, .12, uLight)*dot(q, q);',
'  float lu = dot(c, vec3(.299, .587, .114)); c = mix(vec3(lu), c, 1. + .45*fr);',
'  c += (h21(gl_FragCoord.xy + fract(uTime)*91.) - .5)*.018*(1. - fr);',
'  o = vec4(c, 1.);',
'}'].join('\n');
  function sh(type, src) {
    var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  }
  var pr;
  try {
    pr = gl.createProgram(); gl.attachShader(pr, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(pr, sh(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(pr);
    if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(pr));
  } catch (e) { console.warn('Water shader unavailable, using the still gradient:', e.message); root.classList.add('no-webgl'); return api; }
  gl.useProgram(pr);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  var loc = gl.getAttribLocation(pr, 'a'); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  function U(n) { return gl.getUniformLocation(pr, n); }
  var u = {res: U('uRes'), time: U('uTime'), phase: U('uPhase'), light: U('uLight'), tint: U('uTint'), energy: U('uEnergy'), warm: U('uWarm'), alarm: U('uAlarm'), rip: U('uRip[0]'), panels: U('uPanels[0]')};
  var pan = new Float32Array(24), rip = new Float32Array(16);
  var W = 0, H = 0, enabled = true, looping = false, light = theme === 'light', own = tint;
  var T0 = performance.now(), phase = 40, phaseT = null;
  // Frost sits under the glass, so CSS-pixel resolution is enough (a quarter of the work on a 2x screen).
  function resize() { W = Math.round(innerWidth); H = Math.round(innerHeight); cv.width = W; cv.height = H; gl.viewport(0, 0, W, H); }
  resize();
  function frame(now) {
    api.energy += (api.energyT - api.energy) * .05;
    api.warm += (api.warmT - api.warm) * .03;
    gl.uniform2f(u.res, W, H);
    gl.uniform1f(u.time, (now - T0) / 1000 + 40);
    phase = waterPhaseStep(phase, phaseT, now, api.energy); phaseT = now;
    gl.uniform1f(u.phase, phase);
    gl.uniform1f(u.light, light ? 1 : 0);
    gl.uniform4f(u.tint, own ? own[0] / 255 : 0, own ? own[1] / 255 : 0, own ? own[2] / 255 : 0, own ? 1 : 0);
    gl.uniform1f(u.energy, api.energy);
    gl.uniform3f(u.warm, api.warmX, api.warm, 0);
    var a = api.alarm; gl.uniform4f(u.alarm, a[0], a[1], (now - a[2]) / 1000, a[3]);
    api.rips = api.rips.filter(function (r) { return now - r.t < 4000; }).slice(-4);
    rip.fill(0); api.rips.forEach(function (r, i) { rip.set([r.x, r.y, (now - r.t) / 1000, r.s], i * 4); });
    gl.uniform4fv(u.rip, rip);
    pan.fill(0);
    if (root.classList.contains('frost')) {
      var k = 0, gs = document.querySelectorAll('.glass');
      for (var i = 0; i < gs.length && k < 6; i++) {
        var r = gs[i].getBoundingClientRect();
        if (r.width < 1 || r.height < 1 || r.top >= innerHeight || r.bottom <= 0) continue;
        pan.set([r.left, r.top, r.width, r.height], 4 * k++);
      }
    }
    gl.uniform4fv(u.panels, pan);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
  // at most 60 frames a second, none while the window is hidden; slower hardware steps down to 30 fps, then a still frame
  var lastDraw = 0, gap = 1000 / 60 - 1, mode = 60, slowMs = 0, slowSince = 0;
  function loop(now) {
    if (!enabled || reduce) { looping = false; return; }
    if (!document.hidden && now - lastDraw >= gap) {
      var dt = now - lastDraw; lastDraw = now;
      if (dt < 250 && document.hasFocus()) {
        var limit = mode === 60 ? 22 : 46;
        if (dt > limit) { if (!slowSince) slowSince = now; if (now - slowSince > 2000) {
          slowSince = 0;
          if (mode === 60) { mode = 30; gap = 1000 / 30 - 1; } else { frame(now); looping = false; return; }
        } } else slowSince = 0;
      }
      frame(now);
    }
    requestAnimationFrame(loop);
  }
  function start() { if (!looping && enabled && !reduce) { looping = true; requestAnimationFrame(loop); } }
  addEventListener('resize', function () { resize(); if (enabled && (reduce || !looping)) frame(performance.now()); });
  api.ok = true;
  // When the loop is not running (still frame, reduce-motion) the frost would stay where the panels were:
  // redraw whenever a panel moves or changes size (data loaded, view switched, page scrolled).
  var ro = new ResizeObserver(function () { api.redraw(); });
  function watchPanels() { document.querySelectorAll('.glass').forEach(function (g) { ro.observe(g); }); }
  watchPanels(); new MutationObserver(watchPanels).observe(document.body, {childList: true, subtree: true});
  addEventListener('scroll', function () { api.redraw(); }, true);
  addEventListener('hashchange', function () { api.redraw(); });
  var redrawQueued = false;
  api.redraw = function () {
    if (!enabled || (looping && !reduce) || redrawQueued) return;
    redrawQueued = true;
    requestAnimationFrame(function () { redrawQueued = false; frame(performance.now()); });
  };
  api.ripple = function (x, y, s) { if (!reduce && enabled) api.rips.push({x: x, y: y, s: s, t: performance.now()}); };
  api.alarmAt = function (x, y) { api.alarm = [x, y, performance.now(), 1]; if (reduce) api.redraw(); };
  api.setTheme = function (t, rgb) { light = t === 'light'; own = rgb || null; api.redraw(); };
  api.setEnabled = function (on) {
    enabled = on;
    root.classList.toggle('water-off', !on);
    root.classList.toggle('frost', on);
    if (on) { frame(performance.now()); start(); }
  };
  api.setEnabled(motionOn);
  return api;
})();

/* ---------------------------------------------------------------- liquid lens (SVG refraction of the backdrop, Chromium only) */
var lensOK = CSS.supports('backdrop-filter', 'url(#x)') || CSS.supports('-webkit-backdrop-filter', 'url(#x)');
function lensMap(w, h, r, bez) {
  var c = document.createElement('canvas'); c.width = w; c.height = h;
  var x = c.getContext('2d'), img = x.createImageData(w, h), d = img.data, hw = w / 2, hh = h / 2;
  function sdf(px, py) {
    var qx = Math.abs(px - hw) - (hw - r), qy = Math.abs(py - hh) - (hh - r);
    return Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) + Math.min(Math.max(qx, qy), 0) - r;
  }
  for (var j = 0; j < h; j++) for (var i = 0; i < w; i++) {
    var px = i + .5, py = j + .5, depth = -sdf(px, py), dx = 0, dy = 0;
    if (depth > 0 && depth < bez) {
      var gx = sdf(px + 1, py) - sdf(px - 1, py), gy = sdf(px, py + 1) - sdf(px, py - 1), gl = Math.hypot(gx, gy) || 1;
      var a = Math.pow(1 - depth / bez, 2); dx = -gx / gl * a; dy = -gy / gl * a;
    }
    var k = (j * w + i) * 4; d[k] = 128 + dx * 127; d[k + 1] = 128 + dy * 127; d[k + 2] = 128; d[k + 3] = 255;
  }
  x.putImageData(img, 0, 0); return c.toDataURL();
}
function applyLens(lens, id, w, h) {
  if (!lensOK || !w) return;
  var f = document.getElementById(id);
  if (!f) {
    f = document.createElementNS(SVGNS, 'filter'); f.id = id;
    f.setAttribute('color-interpolation-filters', 'sRGB'); f.setAttribute('filterUnits', 'userSpaceOnUse'); f.setAttribute('primitiveUnits', 'userSpaceOnUse');
    var im0 = document.createElementNS(SVGNS, 'feImage'); im0.setAttribute('result', 'map'); im0.setAttribute('preserveAspectRatio', 'none');
    var dm = document.createElementNS(SVGNS, 'feDisplacementMap');
    dm.setAttribute('in', 'SourceGraphic'); dm.setAttribute('in2', 'map'); dm.setAttribute('scale', '28');
    dm.setAttribute('xChannelSelector', 'R'); dm.setAttribute('yChannelSelector', 'G');
    f.appendChild(im0); f.appendChild(dm); $('lens-defs').appendChild(f);
  }
  if (f.getAttribute('data-w') === String(w) && f.getAttribute('data-h') === String(h)) return;
  f.setAttribute('data-w', w); f.setAttribute('data-h', h);
  ['x', 'y'].forEach(function (k) { f.setAttribute(k, 0); });
  f.setAttribute('width', w); f.setAttribute('height', h);
  var im = f.querySelector('feImage');
  im.setAttribute('x', 0); im.setAttribute('y', 0); im.setAttribute('width', w); im.setAttribute('height', h);
  im.setAttribute('href', lensMap(w, h, 14, 14));
  lens.style.backdropFilter = lens.style.webkitBackdropFilter = 'url(#' + id + ') saturate(170%) brightness(1.06)';
}
function placeLens(seg, btn, id) {
  if (!btn) return;
  var lens = seg.querySelector('.lens'), w = btn.offsetWidth, h = btn.offsetHeight;
  if (!w) return;
  lens.style.width = w + 'px'; lens.style.transform = 'translateX(' + btn.offsetLeft + 'px)';
  applyLens(lens, id, w, h);
}
// arrow keys move inside a segmented control
function segKeys(seg, buttons, current, go) {
  seg.addEventListener('keydown', function (e) {
    var k = e.key; if (k === 'ArrowDown') k = 'ArrowRight'; else if (k === 'ArrowUp') k = 'ArrowLeft';
    if (k !== 'ArrowRight' && k !== 'ArrowLeft' && k !== 'Home' && k !== 'End') return;
    var bs = buttons(), i = bs.indexOf(document.activeElement); if (i < 0) i = bs.indexOf(current());
    var n = k === 'Home' ? 0 : k === 'End' ? bs.length - 1 : (i + (k === 'ArrowRight' ? 1 : -1) + bs.length) % bs.length;
    e.preventDefault(); go(bs[n]); bs[n].focus();
  });
}

/* ---------------------------------------------------------------- water ripples under the pointer */
var lastRip = 0, lx = -999, ly = -999;
addEventListener('pointermove', function (e) {
  var now = performance.now();
  if (now - lastRip > 140 && Math.hypot(e.clientX - lx, e.clientY - ly) > 60) {
    lastRip = now; lx = e.clientX; ly = e.clientY; Water.ripple(e.clientX / innerWidth, 1 - e.clientY / innerHeight, .55);
  }
}, {passive: true});
addEventListener('pointerdown', function (e) { Water.ripple(e.clientX / innerWidth, 1 - e.clientY / innerHeight, 1); });

