(function () {
'use strict';
/* One fetch wrapper (docs/HARDENING_BATCH2_SPEC.md D1): every same-origin POST/PUT/PATCH/DELETE carries
   X-Secretary-Request: 1, which a page on another origin cannot send without a CORS preflight that the
   server never answers. The server refuses a mutating call without it. */
(function () {
  var nativeFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    var url = typeof input === 'string' ? input : (input && input.url) || '';
    var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    var local = url.charAt(0) === '/' || url.indexOf(location.origin + '/') === 0;
    if (local && method !== 'GET' && method !== 'HEAD') {
      init = Object.assign({}, init || {});
      var h = new Headers(init.headers || (input && input.headers) || {});
      h.set('X-Secretary-Request', '1');
      init.headers = h;
    }
    return nativeFetch(input, init);
  };
})();
var root = document.documentElement;
var reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
var HKT = 'Asia/Hong_Kong';
var SVGNS = 'http:' + '//www.w3.org/2000/svg';

/* ---------------------------------------------------------------- helpers: data only ever enters the DOM through textContent */
function el(tag, cls, text) {
  var n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = typeof tr === 'function' ? tr(String(text)) : String(text);
  return n;
}
function $(id) { return document.getElementById(id); }
function $$(sel, inside) { return Array.prototype.slice.call((inside || document).querySelectorAll(sel)); }
function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
var onVaultLocked = null;
function getJSON(path) {
  return fetch(path, {cache: 'no-store'}).then(function (r) {
    if (r.status === 423 && onVaultLocked) onVaultLocked();
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  });
}
function cap(s) { s = String(s || ''); return s.charAt(0).toUpperCase() + s.slice(1).replace(/_/g, ' '); }
function withCourse(c, t) { t = String(t || ''); return c && t.indexOf(c) !== 0 ? c + ' ' + t : t; }
/* Who the owner is (/api/about-you). No answer counts as student. showStudyTools can override for working students. */
function isStudent() {
  if (typeof S.showStudyTools === 'boolean') return S.showStudyTools;
  return !S.userKind || S.userKind === 'student';
}
function word(student, other) { return isStudent() ? student : other; }
function plural(n, one, many) { return n + ' ' + (n === 1 ? one : many); }

var ICONS = {
  'shield-check': [['p', 'M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z'], ['p', 'm9 12 2 2 4-4']],
  'shield-alert': [['p', 'M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z'], ['p', 'M12 8v4'], ['p', 'M12 16h.01']],
  'clock': [['c', 12, 12, 10], ['pl', '12 6 12 12 16 14']],
  'ban': [['c', 12, 12, 10], ['p', 'm4.9 4.9 14.2 14.2']],
  'check': [['p', 'M20 6 9 17l-5-5']],
  'mic': [['p', 'M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z'], ['p', 'M19 10v2a7 7 0 0 1-14 0v-2'], ['p', 'M12 19v3']],
  'phone': [['p', 'M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.127.96.361 1.903.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.907.339 1.85.573 2.81.7A2 2 0 0 1 22 16.92z']],
  'arrow-up': [['p', 'm5 12 7-7 7 7'], ['p', 'M12 19V5']],
  'send': [['p', 'm22 2-7 20-4-9-9-4Z'], ['p', 'M22 2 11 13']],
  'x': [['p', 'M18 6 6 18'], ['p', 'm6 6 12 12']],
  'maximize-2': [['pl', '15 3 21 3 21 9'], ['pl', '9 21 3 21 3 15'], ['l', 21, 3, 14, 10], ['l', 3, 21, 10, 14]],
  'flask-conical': [['p', 'M14 2v6a2 2 0 0 0 .245.96l5.51 10.08A2 2 0 0 1 18 22H6a2 2 0 0 1-1.755-2.96l5.51-10.08A2 2 0 0 0 10 8V2'], ['p', 'M6.453 15h11.094'], ['p', 'M8.5 2h7']],
  'copy': [['r', 8, 8, 14, 14, 2], ['p', 'M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2']],
  'paperclip': [['p', 'm21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48']],
  'file-text': [['p', 'M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z'], ['p', 'M14 2v4a2 2 0 0 0 2 2h4'], ['p', 'M10 13H8'], ['p', 'M16 17H8']],
  'home': [['p', 'M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8'], ['p', 'M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z']],
  'message': [['p', 'M7.9 20A9 9 0 1 0 4 16.1L2 22Z']],
  'lock': [['r', 3, 11, 18, 11, 2], ['p', 'M7 11V7a5 5 0 0 1 10 0v4']],
  'users': [['p', 'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2'], ['c', 9, 7, 4], ['p', 'M22 21v-2a4 4 0 0 0-3-3.87'], ['p', 'M16 3.13a4 4 0 0 1 0 7.75']],
  'settings': [['p', 'M20 7h-9'], ['p', 'M14 17H5'], ['c', 17, 17, 3], ['c', 7, 7, 3]],
  'calendar': [['p', 'M8 2v4'], ['p', 'M16 2v4'], ['r', 3, 4, 18, 18, 2], ['p', 'M3 10h18']],
  'mail': [['r', 2, 4, 20, 16, 2], ['p', 'm22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7']],
  'folder': [['p', 'M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z']],
  'plug': [['p', 'M12 22v-5'], ['p', 'M9 8V2'], ['p', 'M15 8V2'], ['p', 'M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z']],
  'globe': [['c', 12, 12, 10], ['p', 'M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20'], ['p', 'M2 12h20']],
  'plus': [['p', 'M5 12h14'], ['p', 'M12 5v14']]
};
function icon(name) {
  var s = document.createElementNS(SVGNS, 'svg');
  s.setAttribute('class', 'i'); s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('aria-hidden', 'true');
  (ICONS[name] || []).forEach(function (d) {
    var n;
    if (d[0] === 'p') { n = document.createElementNS(SVGNS, 'path'); n.setAttribute('d', d[1]); }
    else if (d[0] === 'c') { n = document.createElementNS(SVGNS, 'circle'); n.setAttribute('cx', d[1]); n.setAttribute('cy', d[2]); n.setAttribute('r', d[3]); }
    else if (d[0] === 'pl') { n = document.createElementNS(SVGNS, 'polyline'); n.setAttribute('points', d[1]); }
    else if (d[0] === 'l') { n = document.createElementNS(SVGNS, 'line'); n.setAttribute('x1', d[1]); n.setAttribute('y1', d[2]); n.setAttribute('x2', d[3]); n.setAttribute('y2', d[4]); }
    else { n = document.createElementNS(SVGNS, 'rect'); n.setAttribute('x', d[1]); n.setAttribute('y', d[2]); n.setAttribute('width', d[3]); n.setAttribute('height', d[4]); n.setAttribute('rx', d[5]); }
    s.appendChild(n);
  });
  return s;
}
function brandIcon(key) {
  function mk(tag, attrs) {
    var n = document.createElementNS(SVGNS, tag);
    Object.keys(attrs).forEach(function (k) { n.setAttribute(k, String(attrs[k])); });
    return n;
  }
  var s = mk('svg', {width: 20, height: 20, viewBox: '0 0 24 24', 'aria-hidden': 'true'});
  s.style.flexShrink = '0';
  if (key === 'gmail') {
    s.appendChild(mk('path', {d: 'M3 7.5V17a2 2 0 0 0 2 2h1.5V10.8L12 14.9l5.5-4.1V19H19a2 2 0 0 0 2-2V7.5l-9 6.75z', fill: '#4285F4'}));
    s.appendChild(mk('path', {d: 'M3 7.5a2 2 0 0 1 3.2-1.6L12 10.25l5.8-4.35A2 2 0 0 1 21 7.5v.8l-9 6.75-9-6.75z', fill: '#EA4335'}));
    s.appendChild(mk('path', {d: 'M3 7.5v9.5a2 2 0 0 0 2 2h1.5v-8.2z', fill: '#34A853'}));
    s.appendChild(mk('path', {d: 'M21 7.5v9.5a2 2 0 0 1-2 2h-1.5v-8.2z', fill: '#FBBC05'}));
    return s;
  }
  if (key === 'microsoft' || key === 'outlook') {
    s.appendChild(mk('rect', {x: 2, y: 2, width: 9.5, height: 9.5, rx: 1, fill: '#F25022'}));
    s.appendChild(mk('rect', {x: 12.5, y: 2, width: 9.5, height: 9.5, rx: 1, fill: '#7FBA00'}));
    s.appendChild(mk('rect', {x: 2, y: 12.5, width: 9.5, height: 9.5, rx: 1, fill: '#00A4EF'}));
    s.appendChild(mk('rect', {x: 12.5, y: 12.5, width: 9.5, height: 9.5, rx: 1, fill: '#FFB900'}));
    return s;
  }
  if (key === 'gcal') {
    s.appendChild(mk('rect', {x: 3, y: 3, width: 18, height: 18, rx: 3, fill: '#FFFFFF'}));
    s.appendChild(mk('path', {d: 'M3 6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v2H3z', fill: '#4285F4'}));
    s.appendChild(mk('path', {d: 'M3 18a3 3 0 0 0 3 3h10l5-5V8h-3v8h-4v2H6v-2H3z', fill: '#34A853'}));
    s.appendChild(mk('path', {d: 'M16 21l5-5h-5z', fill: '#EA4335'}));
    s.appendChild(mk('path', {d: 'M3 8h3v10H3z', fill: '#FBBC05'}));
    var t = mk('text', {x: 12, y: 16.5, 'text-anchor': 'middle', 'font-size': 9, 'font-weight': 700, fill: '#1A73E8'});
    t.textContent = '31';
    s.appendChild(t);
    return s;
  }
  if (key === 'notion') {
    s.appendChild(mk('rect', {x: 2.5, y: 2.5, width: 19, height: 19, rx: 3, fill: '#FFFFFF', stroke: '#191919', 'stroke-width': 1.2}));
    var nt = mk('text', {x: 12, y: 16.8, 'text-anchor': 'middle', 'font-size': 13, 'font-weight': 800, fill: '#191919'});
    nt.textContent = 'N';
    s.appendChild(nt);
    return s;
  }
  if (key === 'canvas') {
    s.appendChild(mk('circle', {cx: 12, cy: 12, r: 9.5, fill: '#E13F2B'}));
    [[12, 5], [16.9, 7.1], [19, 12], [16.9, 16.9], [12, 19], [7.1, 16.9], [5, 12], [7.1, 7.1]].forEach(function (pt) {
      s.appendChild(mk('circle', {cx: pt[0], cy: pt[1], r: 1.5, fill: '#FFFFFF'}));
    });
    return s;
  }
  if (key === 'blackboard') {
    s.appendChild(mk('rect', {x: 2.5, y: 2.5, width: 19, height: 19, rx: 4, fill: '#262626', stroke: '#F5B800', 'stroke-width': 1.4}));
    var bt = mk('text', {x: 12, y: 16, 'text-anchor': 'middle', 'font-size': 10.5, 'font-weight': 800, fill: '#F5B800'});
    bt.textContent = 'Bb';
    s.appendChild(bt);
    return s;
  }
  if (key === 'folder') {
    s.appendChild(mk('path', {d: 'M2.5 6.5A2 2 0 0 1 4.5 4.5h4.2l2 2h8.8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2z', fill: '#F59E0B'}));
    s.appendChild(mk('path', {d: 'M2.5 9h19v8.5a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2z', fill: '#FBBF24'}));
    return s;
  }
  return icon(key || 'plug');
}
$$('[data-icon]').forEach(function (n) {
  var i = icon(n.getAttribute('data-icon'));
  if (n.className === 'shield-slot') i.setAttribute('class', 'i shield');
  n.parentNode.replaceChild(i, n);
});

function fmtTime(iso, secs) {
  var d = new Date(iso); if (isNaN(d)) return '';
  var o = {timeZone: HKT, hour: '2-digit', minute: '2-digit', hourCycle: 'h23'};
  if (secs) o.second = '2-digit';
  return d.toLocaleTimeString('en-GB', o);
}
function fmtDay(iso) {
  var d = new Date(iso); if (isNaN(d)) return String(iso || '');
  var loc = (typeof uiLang !== 'undefined' && uiLang === 'zh-HK') ? 'zh-HK' : 'en-GB';
  return d.toLocaleDateString(loc, {timeZone: HKT, weekday: 'short', day: 'numeric', month: 'short'});
}
function fmtWhen(iso) {
  if (!iso) return typeof tr === 'function' ? tr('no date') : 'no date';
  var d = new Date(iso); if (isNaN(d)) return String(iso);
  return fmtDay(iso) + ', ' + fmtTime(iso);
}

/* ---------------------------------------------------------------- settings: the look */
function storeGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
function storeSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode: keep going */ } }
function storeDrop(k) { try { localStorage.removeItem(k); } catch (e) { /* private mode */ } }
var themeMQ = matchMedia('(prefers-color-scheme: light)');
/* A colour of the owner's own, made a little lighter or darker until the smallest text on it is easy to read. */
function hexRgb(h) { return [1, 3, 5].map(function (i) { return parseInt(h.slice(i, i + 2), 16); }); }
function brightness(c) {
  var v = c.map(function (x) { x /= 255; return x <= .04045 ? x / 12.92 : Math.pow((x + .055) / 1.055, 2.4); });
  return .2126 * v[0] + .7152 * v[1] + .0722 * v[2];
}
function ownColour(hex) {
  var c = hexRgb(hex), light = brightness(c) > .18, to = light ? 255 : 0, words = brightness(hexRgb(light ? '#475569' : '#a9b4c8')), out = c;
  for (var k = 0; k <= 1; k += .05) {
    out = c.map(function (x) { return Math.round(x + (to - x) * k); });
    var b = brightness(out), ratio = (Math.max(b, words) + .05) / (Math.min(b, words) + .05);
    if (ratio >= 5) break;
  }
  return {theme: light ? 'light' : 'dark', rgb: out};
}
/* The look lives on the server (the chat can change it); the copy here only avoids a flash at the start. */
var look = {theme: 'system', water: true}, theme = 'dark', tint = null, motionOn = true;
function readLook(l) {
  if (!l || !/^(system|dark|white|#[0-9a-f]{6})$/.test(l.theme)) return false;
  look = {theme: l.theme, water: l.water !== false}; motionOn = look.water; tint = null;
  if (look.theme.charAt(0) === '#') { var own = ownColour(look.theme); theme = own.theme; tint = own.rgb; }
  else theme = look.theme === 'white' || (look.theme === 'system' && themeMQ.matches) ? 'light' : 'dark';
  root.dataset.theme = theme; root.dataset.own = tint ? 'yes' : 'no';
  if (tint) root.style.setProperty('--bg', 'rgb(' + tint.join(',') + ')'); else root.style.removeProperty('--bg');
  return true;
}
function setLook(l) {  // everything is drawn by now: the water, the graph and the buttons follow
  if (l && l.theme === look.theme && (l.water !== false) === look.water && l !== look) return;
  if (!readLook(l)) return;
  storeSet('cs.look', JSON.stringify(look)); if (look.theme.charAt(0) === '#') storeSet('cs.colour', look.theme);
  Water.setTheme(theme, tint); Water.setEnabled(look.water); Graph.setTheme(); Water.redraw();
  $$('#theme-seg button').forEach(function (b) { b.setAttribute('aria-pressed', String(b.dataset.value === (tint ? 'own' : look.theme))); });
  $$('#water-seg button').forEach(function (b) { b.setAttribute('aria-pressed', String((b.dataset.value === 'on') === look.water)); });
}
try { if (!readLook(JSON.parse(storeGet('cs.look') || 'null'))) readLook(look); } catch (e) { readLook(look); }
/* Normal or Wide middle column. The setting lives on the server (chat can change it); the copy here only avoids a jump at start. */
function setPageWidth(w) {
  if (root.dataset.width === w) return;
  root.dataset.width = w; storeSet('cs.width', w);
  $$('#width-seg button').forEach(function (b) { b.setAttribute('aria-pressed', String(b.dataset.value === w)); });
}
setPageWidth(storeGet('cs.width') === 'normal' ? 'normal' : 'wide');

