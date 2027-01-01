import {CSSProperties, ReactNode} from 'react';
import {AbsoluteFill, Easing, Img, staticFile} from 'remotion';
import {C, DISPLAY, H, MONO, W} from '../theme';
import {At, ease, mix, mono, rnd, sp, useClock, vis} from './core';

// ---------- words on screen ----------
export type Line = {at: number; to?: number; h: string; tech?: string; tag?: 'Real' | 'Simulated'; warn?: boolean};
/** The headline of a shot (what it means) and the technical line under it (what it is). One pair at a time. */
export const Headline = ({lines, x = 96, y = 92, w = 760, size = 62, align = 'left'}: {lines: Line[]; x?: number; y?: number; w?: number; size?: number; align?: 'left' | 'center'}) => {
  const {t, len} = useClock();
  return <>{lines.map((l, i) => {
    const end = l.to ?? lines[i + 1]?.at ?? len + 1;
    if (t < l.at || t > end) return null;
    const out = ease(t, end - 0.2, end, Easing.in(Easing.quad)), words = l.h.split(' ');
    return (
      <div key={i} style={{position: 'absolute', left: x, top: y, width: w, textAlign: align, opacity: 1 - out, transform: `translateY(${-out * 14}px)`}}>
        <div style={{fontFamily: DISPLAY, fontWeight: 680, fontSize: size, lineHeight: 1.06, letterSpacing: '-0.028em', color: C.light, textWrap: 'balance'} as CSSProperties}>
          {words.map((q, j) => { const s = sp(t, l.at + 0.03 + j * 0.035); return (
            <span key={j} style={{display: 'inline-block', overflow: 'hidden', verticalAlign: 'top', paddingBottom: '0.12em', marginBottom: '-0.12em'}}>
              <span style={{display: 'inline-block', transform: `translateY(${(1 - s) * 105}%)`}}>{q}{j < words.length - 1 ? '\u00a0' : ''}</span></span>); })}
        </div>
        {l.tech && <div style={{display: 'flex', gap: 14, alignItems: 'center', marginTop: 20, justifyContent: align === 'center' ? 'center' : 'flex-start', opacity: ease(t, l.at + 0.22, l.at + 0.5)}}>
          <div style={{...mono(24, l.warn ? C.amber : C.aqua), lineHeight: 1.45}}>{l.tech}</div>{l.tag && <Tag kind={l.tag} />}</div>}
      </div>);
  })}</>;
};

/** [Real] is solid, [Simulated] is an outline: nobody should have to guess which one a number is. */
export const Tag = ({kind, size = 20}: {kind: 'Real' | 'Simulated'; size?: number}) => (
  <span style={{fontFamily: MONO, fontWeight: 700, fontSize: size, whiteSpace: 'nowrap', padding: '0.18em 0.55em', borderRadius: 7, lineHeight: 1.3,
    background: kind === 'Real' ? C.aqua : 'transparent', color: kind === 'Real' ? C.navy : C.amber, border: `1.5px solid ${kind === 'Real' ? C.aqua : C.amber}`}}>{kind}</span>
);

export const Glass = ({children, style, edge = C.line, glow}: {children?: ReactNode; style?: CSSProperties; edge?: string; glow?: string}) => (
  <div style={{background: 'linear-gradient(160deg, rgba(38,74,128,.78), rgba(13,30,62,.9))', border: `1.5px solid ${edge}`, borderRadius: 20, boxSizing: 'border-box', color: C.light, fontFamily: DISPLAY,
    boxShadow: `0 30px 70px rgba(3,9,24,.5), inset 0 1px 0 rgba(255,255,255,.13)${glow ? `, 0 0 46px ${glow}` : ''}`, ...style}}>{children}</div>
);
export const Pill = ({children, color = C.aqua, solid, size = 24, style}: {children: ReactNode; color?: string; solid?: boolean; size?: number; style?: CSSProperties}) => (
  <div style={{...mono(size, solid ? C.navy : C.light), display: 'inline-flex', alignItems: 'center', gap: 12, whiteSpace: 'nowrap', padding: '0.55em 0.95em', borderRadius: 14,
    background: solid ? color : 'rgba(11,23,48,.88)', border: `1.5px solid ${color}`, boxShadow: '0 16px 40px rgba(3,9,24,.45)', ...style}}>{children}</div>
);
/** Fixed place on the screen (not in the 3D stage), popping in at `at`. */
export const Pop = ({at, to, x, y, r, b, children, from = 18}: {at: number; to?: number; x?: number; y?: number; r?: number; b?: number; children: ReactNode; from?: number}) => {
  const {t} = useClock(), s = sp(t, at, 'hudPop'), o = vis(t, at, to, 0.12);
  return o <= 0 ? null : <div style={{position: 'absolute', left: x, top: y, right: r, bottom: b, opacity: o, transform: `translateY(${(1 - s) * from}px) scale(${mix(0.9, 1, s)})`, transformOrigin: r !== undefined ? '100% 50%' : '0% 50%'}}>{children}</div>;
};
export const Dot = ({color = C.aqua, pulse = 0, size = 13}: {color?: string; pulse?: number; size?: number}) => (
  <span style={{width: size, height: size, borderRadius: 99, background: color, flex: 'none', boxShadow: `0 0 ${6 + 12 * (0.5 + 0.5 * Math.sin(pulse * 6))}px ${color}`}} />
);

// ---------- real screens ----------
export type Box = [number, number, number, number];
export const SW = 1440, SH = 810;
/** A capture of the real app. Everything drawn over it uses the app's own pixel positions (1440 x 810). */
export const Screen = ({src, children, w = SW, frame = true, dim = 0, style}: {src: string; children?: ReactNode; w?: number; frame?: boolean; dim?: number; style?: CSSProperties}) => (
  <div style={{position: 'relative', width: w, height: (w * SH) / SW, borderRadius: 20, overflow: 'hidden', boxShadow: frame ? '0 50px 120px rgba(2,8,22,.62), 0 0 0 1.5px rgba(143,214,211,.34)' : undefined, ...style}}>
    <Img src={staticFile(`captures/${src}`)} style={{width: '100%', height: '100%', display: 'block'}} />
    {dim > 0 && <div style={{position: 'absolute', inset: 0, background: `rgba(7,16,36,${dim})`}} />}
    <div style={{position: 'absolute', left: 0, top: 0, width: SW, height: SH, transformOrigin: '0 0', transform: w === SW ? undefined : `scale(${w / SW})`}}>{children}</div>
  </div>
);
/** Part of a screen, lifted out at its own size. */
export const Crop = ({src, box, s = 1, children, style}: {src: string; box: Box; s?: number; children?: ReactNode; style?: CSSProperties}) => (
  <div style={{position: 'relative', width: box[2] * s, height: box[3] * s, overflow: 'hidden', borderRadius: 14 * s, ...style}}>
    <Img src={staticFile(`captures/${src}`)} style={{position: 'absolute', width: SW * s, height: SH * s, left: -box[0] * s, top: -box[1] * s, maxWidth: 'none'}} />
    <div style={{position: 'absolute', left: -box[0] * s, top: -box[1] * s, width: SW, height: SH, transform: `scale(${s})`, transformOrigin: '0 0'}}>{children}</div>
  </div>
);
/** Frame drawn around something on a screen. */
export const Mark = ({box, at, to, color = C.teal, pad = 8, r = 12, fill = 0, label}: {box: Box; at: number; to?: number; color?: string; pad?: number; r?: number; fill?: number; label?: string}) => {
  const {t} = useClock(), s = sp(t, at, 'hudPop'), o = vis(t, at, to, 0.1), g = (1 - s) * 22 + pad;
  return o <= 0 ? null : <div style={{position: 'absolute', left: box[0] - g, top: box[1] - g, width: box[2] + 2 * g, height: box[3] + 2 * g, borderRadius: r, border: `3px solid ${color}`, boxSizing: 'border-box', opacity: o,
    background: fill ? `color-mix(in srgb, ${color} ${fill * 100}%, transparent)` : undefined, boxShadow: `0 0 0 1px rgba(255,255,255,.35), 0 6px 26px color-mix(in srgb, ${color} 45%, transparent)`}}>
    {label && <div style={{...mono(17, '#fff', 700), position: 'absolute', left: -3, top: -34, background: color, padding: '4px 10px', borderRadius: 7, whiteSpace: 'nowrap'}}>{label}</div>}</div>;
};
/** A highlighter pen that runs over a line of text. */
export const Sweep = ({box, at, dur = 0.7, color = C.amber}: {box: Box; at: number; dur?: number; color?: string}) => {
  const {t} = useClock();
  return <div style={{position: 'absolute', left: box[0] - 4, top: box[1] - 2, height: box[3] + 4, width: (box[2] + 8) * ease(t, at, at + dur), background: color, opacity: 0.42, mixBlendMode: 'multiply', borderRadius: 4}} />;
};

// ---------- pointer ----------
export type Stop = {at: number; x: number; y: number; click?: boolean};
/** A drawn mouse pointer: moves between stops on a slight curve and shows a ring when it clicks. */
export const Cursor = ({stops, color = C.teal, size = 34}: {stops: Stop[]; color?: string; size?: number}) => {
  const {t} = useClock();
  if (t < stops[0].at) return null;
  let {x, y} = stops[0];
  for (let i = 1; i < stops.length; i++) {
    const a = stops[i - 1], b = stops[i], d = Math.min(0.62, b.at - a.at), k = ease(t, b.at - d, b.at, Easing.bezier(0.45, 0, 0.15, 1));
    if (t >= b.at - d) { const bow = Math.sin(k * Math.PI) * Math.hypot(b.x - a.x, b.y - a.y) * 0.07; x = mix(a.x, b.x, k) - bow; y = mix(a.y, b.y, k) + bow; }
  }
  const clicks = stops.filter((s) => s.click), press = clicks.reduce((m, s) => Math.max(m, 1 - Math.abs(t - s.at - 0.05) / 0.1), 0);
  return <>
    {clicks.map((s, i) => { const k = ease(t, s.at, s.at + 0.6, Easing.out(Easing.cubic)); return k > 0 && k < 1 ? <div key={i} style={{position: 'absolute', left: s.x - 46 * k, top: s.y - 46 * k, width: 92 * k, height: 92 * k, borderRadius: 99, border: `${4 * (1 - k) + 1}px solid ${color}`, boxSizing: 'border-box', opacity: 1 - k}} /> : null; })}
    <svg width={size} height={size * 1.3} viewBox="0 0 24 31" style={{position: 'absolute', left: x, top: y, opacity: ease(t, stops[0].at, stops[0].at + 0.15), transform: `scale(${1 - 0.16 * Math.max(0, press)})`, transformOrigin: '0 0', filter: 'drop-shadow(0 5px 8px rgba(0,0,0,.45))'}}>
      <path d="M1.5 1.5 L1.5 23.5 L7.2 18.4 L11 27.6 L14.8 26 L11.1 17 L18.8 16.8 Z" fill="#fff" stroke="#0B1730" strokeWidth="1.7" strokeLinejoin="round" /></svg>
  </>;
};

// ---------- typed text, numbers ----------
export const typed = (s: string, k: number) => { const a = [...s]; return a.slice(0, Math.round(a.length * k)).join(''); };
export const Caret = ({on = true}: {on?: boolean}) => { const {t} = useClock(); return <span style={{display: 'inline-block', width: 3, height: '1.05em', verticalAlign: '-0.16em', marginLeft: 2, background: 'currentColor', opacity: on && Math.floor(t * 2.2) % 2 === 0 ? 1 : 0}} />; };
/** Number that rolls to its value. Tabular figures keep it from jittering. */
export const Roll = ({v, at, dur = 0.7, dec = 0, suffix = '', from = 0}: {v: number; at: number; dur?: number; dec?: number; suffix?: string; from?: number}) => {
  const {t} = useClock();
  return <span style={{fontVariantNumeric: 'tabular-nums'}}>{mix(from, v, ease(t, at, at + dur, Easing.out(Easing.cubic))).toFixed(dec)}{suffix}</span>;
};

// ---------- small drawings ----------
const P: Record<string, string> = {
  check: 'M4 12.5l5 5L20 6.5', x: 'M6 6l12 12M18 6L6 18', lock: 'M6 11h12v9H6zM8.5 11V7.5a3.5 3.5 0 017 0V11', file: 'M6 3h8l4 4v14H6zM14 3v4h4', mail: 'M3 6h18v12H3zM3 7l9 7 9-7',
  chat: 'M4 5h16v11H9l-5 4z', cal: 'M4 6h16v14H4zM4 10h16M8 3v4M16 3v4', bill: 'M6 3h12v18l-3-2-3 2-3-2-3 2zM9 8h6M9 12h6', warn: 'M12 3l10 18H2zM12 10v5M12 18v.5', shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
  user: 'M12 12a4 4 0 100-8 4 4 0 000 8zM4 21c1-4.5 4-6.5 8-6.5s7 2 8 6.5', cap: 'M2 9l10-5 10 5-10 5zM6 11v5c3 3 9 3 12 0v-5M22 9v6', work: 'M3 8h18v12H3zM8 8V5h8v3M3 13h18', home: 'M3 11l9-8 9 8v10h-6v-6H9v6H3z', leaf: 'M5 19C5 9 11 4 20 4c0 10-5 15-13 15M5 21c1-5 4-8 9-10',
  book: 'M4 5c3-1 6-1 8 1 2-2 5-2 8-1v14c-3-1-6-1-8 1-2-2-5-2-8-1zM12 6v14', heart: 'M12 20C5 15 3 11.5 3 8.5A4.5 4.5 0 0112 7a4.5 4.5 0 019 1.5c0 3-2 6.5-9 11.5z', copy: 'M8 8h12v12H8zM16 8V4H4v12h4', globe: 'M12 3a9 9 0 100 18 9 9 0 000-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18', mic: 'M12 3a3 3 0 00-3 3v6a3 3 0 006 0V6a3 3 0 00-3-3zM5 11c0 5 3 7 7 7s7-2 7-7M12 18v3',
};
export const Icon = ({n, size = 28, color = 'currentColor', w = 1.9, draw = 1}: {n: keyof typeof P | string; size?: number; color?: string; w?: number; draw?: number}) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={w} strokeLinecap="round" strokeLinejoin="round" style={{flex: 'none', display: 'block'}}>
    <path d={P[n]} pathLength={1} strokeDasharray={draw < 1 ? `${draw} 1` : undefined} /></svg>
);
/** Padlock whose shackle closes as k goes from 0 to 1. */
export const Padlock = ({k, size = 120, color = C.light}: {k: number; size?: number; color?: string}) => (
  <svg width={size} height={size * 1.15} viewBox="0 0 100 115"><g style={{transformOrigin: '73px 52px', transform: `translateY(${(1 - k) * -9}px) rotate(${(1 - k) * 35}deg)`}}><path d="M27 54V34a23 23 0 0146 0v20" fill="none" stroke={color} strokeWidth="11" strokeLinecap="round" /></g>
    <rect x="12" y="50" width="76" height="60" rx="13" fill={color} /><circle cx="50" cy="75" r="8" fill={C.navy} /><rect x="46.5" y="78" width="7" height="17" rx="3.5" fill={C.navy} /></svg>
);
export const Keycap = ({label, press = 0, size = 118, wide = 1}: {label: string; press?: number; size?: number; wide?: number}) => (
  <div style={{width: size * wide, height: size, borderRadius: size * 0.2, background: '#0a1631', position: 'relative', boxShadow: `0 ${18 - 10 * press}px ${34 - 14 * press}px rgba(0,0,0,.5)`}}>
    <div style={{position: 'absolute', left: size * 0.07, right: size * 0.07, top: size * (0.02 + 0.07 * press), bottom: size * (0.2 - 0.07 * press), borderRadius: size * 0.16, background: 'linear-gradient(#f9fbfd,#cfdbe6)', color: C.ink, display: 'grid', placeItems: 'center', fontFamily: DISPLAY, fontWeight: 650, fontSize: size * 0.3, boxShadow: 'inset 0 -6px 10px rgba(16,32,61,.16), inset 0 2px 0 #fff'}}>{label}</div>
  </div>
);
/** Ordinary window frame, for the parts that could not be filmed on this machine. */
export const Win = ({title, w, h, children, active, style, body}: {title: string; w: number; h: number; children?: ReactNode; active?: boolean; style?: CSSProperties; body?: CSSProperties}) => (
  <div style={{width: w, height: h, borderRadius: 14, overflow: 'hidden', background: '#fff', color: C.ink, fontFamily: DISPLAY, boxShadow: `0 40px 100px rgba(2,8,22,.6), 0 0 0 ${active ? 3 : 1.5}px ${active ? C.aqua : 'rgba(255,255,255,.25)'}`, display: 'flex', flexDirection: 'column', ...style}}>
    <div style={{height: 46, flex: 'none', background: active ? '#dfe9f2' : '#eef1f4', display: 'flex', alignItems: 'center', padding: '0 18px', fontSize: 20, color: active ? C.ink : '#66758b', borderBottom: '1px solid #d4dde6'}}>{title}
      <span style={{marginLeft: 'auto', display: 'flex', gap: 22, opacity: 0.55}}><svg width="62" height="14" viewBox="0 0 62 14" fill="none" stroke="currentColor" strokeWidth="1.6"><path d="M0 7h12M26 1.5h11v11H26zM50 1.5l11 11M61 1.5l-11 11" /></svg></span></div>
    <div style={{flex: 1, position: 'relative', ...body}}>{children}</div>
  </div>
);
/** A dashed or solid line that draws itself, with packets moving along it. */
export const Wire = ({d, at, dur = 0.5, color = C.aqua, width = 3, dash, packets = 0, speed = 0.7, box, glow = true, o = 1}: {d: string; at: number; dur?: number; color?: string; width?: number; dash?: string; packets?: number; speed?: number; box: [number, number]; glow?: boolean; o?: number}) => {
  const {t} = useClock(), k = ease(t, at, at + dur);
  return k <= 0 ? null : (
    <svg width={box[0]} height={box[1]} viewBox={`0 0 ${box[0]} ${box[1]}`} style={{position: 'absolute', left: 0, top: 0, overflow: 'visible', opacity: o}}>
      {glow && <path d={d} pathLength={1} fill="none" stroke={color} strokeWidth={width * 4} opacity={0.16} strokeDasharray={`${k} 1`} strokeLinecap="round" />}
      <path d={d} pathLength={dash ? undefined : 1} fill="none" stroke={color} strokeWidth={width} strokeDasharray={dash ?? `${k} 1`} strokeLinecap="round" opacity={dash ? k : 1} />
      {k >= 1 && Array.from({length: packets}, (_, i) => { const q = ((t - at - dur) * speed + i / packets) % 1; return <circle key={i} r={width * 2.1} fill="#fff" style={{offsetPath: `path("${d}")`, offsetDistance: `${q * 100}%`, filter: `drop-shadow(0 0 8px ${color})`} as CSSProperties} />; })}
    </svg>);
};
/** Waveform bars. Deterministic: shaped by the words that are being said. */
export const Bars = ({n = 28, level, h = 60, color = C.aqua, gap = 6, bw = 7}: {n?: number; level: number; h?: number; color?: string; gap?: number; bw?: number}) => {
  const {t} = useClock();
  return <div style={{display: 'flex', gap, alignItems: 'center', height: h}}>{Array.from({length: n}, (_, i) => {
    const env = Math.exp(-(((i - n / 2) / (n * 0.34)) ** 2)), a = 0.5 + 0.5 * Math.sin(t * (7 + rnd(i) * 9) + i * 1.7), b = 0.5 + 0.5 * Math.sin(t * 15.3 + i * 0.9 + rnd(i + 50) * 6);
    return <div key={i} style={{width: bw, borderRadius: bw, background: color, height: Math.max(bw, h * env * level * (0.25 + 0.75 * a * b) + bw)}} />;
  })}</div>;
};
export const Veil = ({o, color = '#040b1b'}: {o: number; color?: string}) => (o <= 0 ? null : <AbsoluteFill style={{background: color, opacity: o}} />);

// ---------- labels that stay true ----------
export const SpedUp = ({x, y, r, b, rate}: {x?: number; y?: number; r?: number; b?: number; rate: number}) => rate <= 1.001 ? null : (
  <div style={{...mono(20, C.navy, 700), position: 'absolute', left: x, top: y, right: r, bottom: b, background: C.amber, padding: '7px 14px', borderRadius: 8, whiteSpace: 'nowrap'}}>Sped up {rate.toFixed(rate < 10 ? 1 : 0)}x</div>
);
/** For pictures of things that run on Windows only and were drawn, not filmed. */
export const Recreated = ({at = 0, to, text = 'Animated recreation'}: {at?: number; to?: number; text?: string}) => {
  const {t} = useClock();
  return <div style={{...mono(19, C.dim), position: 'absolute', right: 96, bottom: 84, opacity: vis(t, at, to)}}>{text}</div>;
};
export const Abs = AbsoluteFill;
export {At};
export const CX = W / 2, CY = H / 2;
