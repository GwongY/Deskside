// Finds every {marker} of the script in a recorded voice. No transcript or timestamps are needed: the pauses that are
// heard are matched to the punctuation that is written (dynamic programming), and words in between share the time by
// length. Works for any voice and any speed, so swapping the MP3 files is enough.
export type Word = {w: string; a: number; b: number};
export type SceneTiming = {duration: number; cues: Record<string, number>; words: Word[]; speechEnd: number};

type Tok = {w: string; weight: number; brk: number; markers: string[]};

const DIGIT: Record<string, number> = {'0': 4, '1': 3, '2': 3, '3': 4, '4': 4, '5': 4, '6': 3, '7': 5, '8': 4, '9': 4};
/** Roughly how long a word takes, in letters. Capitals and digits are read out one by one. */
const weight = (w: string) => {
  const core = w.replace(/[^\p{L}\p{N}.%-]/gu, '');
  let n = 0;
  for (const part of core.split(/[-.]/)) {
    if (!part) continue;
    if (/^\d+$/.test(part)) n += part.length <= 2 ? 5 : [...part].reduce((s, c) => s + DIGIT[c] * 1.5, 0);
    else if (/^[A-Z0-9]{2,}s?$/.test(part)) n += part.length * 2.7;
    else n += Math.max(part.length, 2);
  }
  if (core.includes('%')) n += 6;
  return n + 1.3;
};

const tokens = (text: string): {toks: Tok[]; tail: string[]} => {
  const toks: Tok[] = [];
  let pend: string[] = [];
  const src = text.replace(/—/g, ' — ').replace(/\{/g, ' {').replace(/\}/g, '} ').replace(/\n/g, ' ');
  for (const raw of src.split(/\s+(?![^[]*\])/).filter(Boolean)) {
    const mk = raw.match(/^\{(.+)\}$/);
    if (mk) { pend.push(mk[1]); continue; }
    const last = toks[toks.length - 1];
    if (/^\[pause/.test(raw)) { if (last) last.brk = 4; continue; }
    if (raw === '—') { if (last) last.brk = Math.max(last.brk, 2); continue; }
    if (!/[\p{L}\p{N}]/u.test(raw)) { if (last && /[.?!]/.test(raw)) last.brk = 3; continue; }
    toks.push({w: raw, weight: weight(raw), brk: /[.?!]["”]?$/.test(raw) ? 3 : /[:;]$/.test(raw) ? 2 : /,$/.test(raw) ? 1 : 0, markers: pend});
    pend = [];
  }
  return {toks, tail: pend};
};

type Gap = {a: number; b: number};
const pauses = (pcm: Float32Array, rate: number): {gaps: Gap[]; start: number; end: number} => {
  const hop = Math.round(rate * 0.01), n = Math.floor(pcm.length / hop), e = new Float32Array(n);
  for (let i = 0; i < n; i++) { let s = 0; for (let k = i * hop; k < (i + 1) * hop; k++) s += pcm[k] * pcm[k]; e[i] = Math.sqrt(s / hop); }
  const sorted = [...e].sort((x, y) => x - y), loud = sorted[Math.floor(n * 0.9)] || 1e-4, floor = sorted[Math.floor(n * 0.03)] || 0;
  const th = Math.max(loud * 0.06, floor * 2.2, 1e-5);
  const on = Array.from(e, (v) => v > th);
  let s = on.indexOf(true), t = on.lastIndexOf(true);
  if (s < 0) { s = 0; t = n - 1; }
  const gaps: Gap[] = [];
  for (let i = s; i <= t; i++) if (!on[i]) { let j = i; while (j <= t && !on[j]) j++; if (j - i >= 7) gaps.push({a: i * 0.01, b: j * 0.01}); i = j; }
  return {gaps, start: s * 0.01, end: (t + 1) * 0.01};
};

export const align = (text: string, pcm: Float32Array | null, rate: number, duration: number): SceneTiming => {
  const {toks, tail} = tokens(text);
  const W = [0]; toks.forEach((t) => W.push(W[W.length - 1] + t.weight));
  const v = pcm && pcm.length ? pauses(pcm, rate) : {gaps: [] as Gap[], start: 0.05, end: Math.max(duration - 0.2, 0.1)};
  const {gaps, start, end} = v;
  // break b sits after token brks[b]; -1 is the start, toks.length-1 the end
  const brks = toks.map((t, i) => (t.brk && i < toks.length - 1 ? i : -2)).filter((i) => i >= 0);
  const B = brks.length, G = gaps.length;
  const silent = gaps.reduce((s, g) => s + g.b - g.a, 0);
  const perUnit = (end - start - silent) / (W[W.length - 1] || 1);
  const cumSil = [0]; gaps.forEach((g) => cumSil.push(cumSil[cumSil.length - 1] + g.b - g.a));
  const miss = (b: number) => [0, 0.5, 1.1, 5, 9][toks[brks[b]].brk];           // a written break nobody heard
  const extra = (g: number) => Math.min(6, Math.max(0, (gaps[g].b - gaps[g].a - 0.06) * 14)); // a pause nobody wrote
  const preM = [0]; for (let b = 0; b < B; b++) preM.push(preM[b] + miss(b));
  const preE = [0]; for (let g = 0; g < G; g++) preE.push(preE[g] + extra(g));
  // node (b,g) = break b is pause g; node 0 = start
  const cost: number[][] = Array.from({length: B + 2}, () => Array(G + 2).fill(Infinity));
  const from: [number, number][][] = Array.from({length: B + 2}, () => Array(G + 2).fill([0, 0]));
  cost[0][0] = 0;
  const wAt = (i: number) => (i === 0 ? 0 : i === B + 1 ? W[W.length - 1] : W[brks[i - 1] + 1]);
  const segCost = (i0: number, g0: number, i1: number, g1: number) => {
    const a = g0 === 0 ? start : gaps[g0 - 1].b, z = g1 === G + 1 ? end : gaps[g1 - 1].a;
    const act = z - a - (cumSil[Math.max(g1 - 1, 0)] - cumSil[g0]);
    const pred = (wAt(i1) - wAt(i0)) * perUnit;
    if (act <= 0) return Infinity;
    return ((act - pred) ** 2) / (0.03 * pred + 0.006) + (preM[i1 - 1] - preM[i0]) + (preE[g1 - 1] - preE[g0]);
  };
  for (let i = 1; i <= B + 1; i++) for (let g = 1; g <= G + 1; g++) {
    if ((i === B + 1) !== (g === G + 1)) continue;
    for (let i0 = Math.max(0, i - 14); i0 < i; i0++) for (let g0 = Math.max(0, g - 22); g0 < g; g0++) {
      if (cost[i0][g0] === Infinity || (i0 === 0) !== (g0 === 0)) continue;
      const len = i <= B ? gaps[g - 1].b - gaps[g - 1].a : 1, kind = i <= B ? toks[brks[i - 1]].brk : 3;
      const fit = kind >= 3 ? Math.max(0, 0.3 - len) * 8 : 0;
      const c = cost[i0][g0] + segCost(i0, g0, i, g) + fit;
      if (c < cost[i][g]) { cost[i][g] = c; from[i][g] = [i0, g0]; }
    }
  }
  const path: [number, number][] = [];
  let p: [number, number] = [B + 1, G + 1];
  if (cost[B + 1][G + 1] === Infinity) path.push([0, 0], p);
  else { while (p[0] !== 0) { path.unshift(p); p = from[p[0]][p[1]]; } path.unshift([0, 0]); }
  const words: Word[] = [];
  for (let k = 1; k < path.length; k++) {
    const [i0, g0] = path[k - 1], [i1, g1] = path[k];
    const ta = i0 === 0 ? 0 : brks[i0 - 1] + 1, tb = i1 === B + 1 ? toks.length : brks[i1 - 1] + 1;
    const a = g0 === 0 ? start : gaps[g0 - 1].b, z = g1 === G + 1 ? end : gaps[g1 - 1].a;
    const inner = gaps.slice(g0, Math.max(g1 - 1, 0));
    const speech = z - a - inner.reduce((s, g) => s + g.b - g.a, 0), w0 = W[ta], w1 = W[tb];
    const at = (w: number) => { let x = a + ((w - w0) / (w1 - w0 || 1)) * speech; for (const g of inner) if (x > g.a + 1e-3) x += g.b - g.a; return x; };
    for (let j = ta; j < tb; j++) words.push({w: toks[j].w, a: at(W[j]), b: at(W[j + 1])});
  }
  const cues: Record<string, number> = {};
  toks.forEach((t, i) => t.markers.forEach((m) => { cues[m] = words[i].a; }));
  tail.forEach((m) => { cues[m] = end; });
  return {duration, cues, words, speechEnd: end};
};
