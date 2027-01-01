import {ReactNode} from 'react';
import {Easing} from 'remotion';
import {C, DISPLAY} from '../theme';
import {At, Backdrop, Props3D, Sfx, Shell, Stage, camAt, ease, mix, mono, rnd, sp, useClock, vis} from '../lib/core';
import {Dot, Glass, Headline, Icon, Mark, Pill, Pop, Roll, Screen, Veil} from '../lib/ui';
import {Cloud, Laser, Vortex, WireBox} from '../lib/props';

const Alert = ({icon, app, line, badge, bad, t}: {icon: string; app: string; line: ReactNode; badge?: string; bad?: boolean; t: number}) => (
  <Glass edge={bad ? C.crimson : C.line} glow={bad ? 'rgba(184,58,52,.55)' : undefined} style={{width: 470, padding: '24px 26px', display: 'flex', gap: 20, alignItems: 'center', background: bad ? 'linear-gradient(160deg,#7d2622,#3a1420)' : undefined}}>
    <div style={{width: 62, height: 62, borderRadius: 16, background: bad ? C.crimson : 'rgba(143,214,211,.16)', color: bad ? '#fff' : C.aqua, display: 'grid', placeItems: 'center', flex: 'none'}}><Icon n={icon} size={34} /></div>
    <div style={{minWidth: 0, flex: 1}}><div style={{fontSize: 23, color: bad ? '#ffd9d5' : C.dim, fontWeight: 560}}>{app}</div><div style={{fontSize: 27, fontWeight: 620, lineHeight: 1.18, marginTop: 3, letterSpacing: '-.01em'}}>{line}</div></div>
    {badge && <div style={{background: C.crimson, color: '#fff', fontWeight: 720, fontSize: 24, padding: '4px 13px', borderRadius: 99, alignSelf: 'flex-start', transform: `scale(${1 + 0.06 * Math.max(0, Math.sin(t * 9))})`, fontVariantNumeric: 'tabular-nums'}}>{badge}</div>}
  </Glass>
);
const STAGES: [string, string, string, string][] = [
  ['1', 'Reads', 'mail, sites, files', 'mail'], ['2', 'Cleans', 'strips hidden text', 'shield'], ['3', 'Understands', 'local AI', 'chat'], ['4', 'Checks', 'plain code', 'check'], ['5', 'Acts', 'after your yes', 'user'],
];
const NX = (i: number) => (i - 2) * 348;

export const Scene1 = () => {
  const {t, c, len} = useClock();
  const hit = sp(t, c['2'] - 0.05, 'hudPop');
  const cards: {at: number; x: number; y: number; z: number; rz: number; ry: number; el: ReactNode}[] = [
    {at: c['1'] - 0.12, x: -60, y: -300, z: -40, rz: -2, ry: 7, el: <Alert t={t} icon="mail" app="Outlook" line="Quiz moved, please read" badge="99+" />},
    {at: c['1'] + 1.15, x: 480, y: -210, z: 40, rz: 1.5, ry: -8, el: <Alert t={t} icon="cap" app="Canvas" line="Assignment 2 due 23:59" />},
    {at: c['1b'] - 0.05, x: 60, y: -90, z: 90, rz: 1, ry: 4, el: <Alert t={t + 0.3} icon="chat" app="WhatsApp group" line="“meeting 10:30 ok?”" badge={String(Math.round(mix(1, 28, ease(t, c['1b'], c['1b'] + 1.6, Easing.linear))))} />},
    {at: c['1c'] - 0.05, x: 560, y: 40, z: 110, rz: -1.5, ry: -10, el: <Alert t={t} icon="bill" app="Electricity" line="HK$438 due Thursday" />},
    {at: c['1c'] + 0.45, x: -500, y: -190, z: -90, rz: 2.5, ry: 12, el: <Alert t={t} icon="cap" app="Moodle" line="3 new notices" />},
    {at: c['1d'] - 0.02, x: mix(150, 330, hit), y: mix(120, -60, hit), z: mix(200, 430, hit), rz: -1, ry: -4 + 4 * hit, el: <Alert t={t} bad icon="file" app="“Your refund is ready”" line="receipt.pdf.bat" />},
  ];
  const cut = c['4b'] - 0.02, v = c['3'], five = c['5'], six = c['6'], sev = c['7'], eight = c['8'];
  const suck = (i: number) => ease(t, v + 0.25 + i * 0.1, v + 1.35 + i * 0.1, Easing.in(Easing.cubic));
  const quake = t > cut && t < cut + 0.35 ? (1 - (t - cut) / 0.35) * 9 : 0, qx = (rnd(Math.floor(t * 60)) - 0.5) * 2 * quake, qy = (rnd(Math.floor(t * 60) + 7) - 0.5) * 2 * quake;
  const cam = camAt(t, [
    {at: 0, x: 0, y: 0, z: 0.84, rz: -1.2, rx: 0, ry: 0}, {at: 0.05, z: 0.95, rz: 1}, {at: c['1d'] - 0.3, z: 1.1, rz: -0.8, x: 40, y: 30},
    {at: v, z: 0.94, rz: 0, rx: -7, x: 0, y: -60}, {at: cut, rx: 0, y: -40, p: 'impactLock'}, {at: five - 0.1, z: 1, y: 0},
    {at: six, ry: -4, x: 30}, {at: c['6b'] - 0.25, z: 1.42, x: -60, y: 190, ry: 2}, {at: sev - 0.45, z: 1, x: 20, y: 0, ry: -1}, {at: sev - 0.1, z: 0.98, ry: 0, x: 0}, {at: eight, z: 1.3, x: NX(2.5) - 20, y: 125}, {at: c['8b'], x: NX(2.5) + 20},
  ]);
  const dive = ease(t, c['9'] + 0.15, len, Easing.in(Easing.cubic));
  const world = {...cam, x: cam.x + qx + dive * (NX(2) - cam.x), y: cam.y + qy + dive * (105 - cam.y), z: cam.z * (1 + dive * 7)};
  const cloudO = ease(t, v, v + 0.5) * (1 - ease(t, cut + 0.5, cut + 1)), shatter = ease(t, cut + 0.06, cut + 1, Easing.out(Easing.cubic));
  const home = sp(t, five - 0.05), up = sp(t, sev - 0.15, 'cameraGlide'), cube = ease(t, five + 0.25, five + 1.25);
  const vram = ease(t, six + 0.9, six + 2.3);
  return (
    <Shell>
      <Backdrop cam={world} dark={1 - 0.45 * vis(t, v, five)} tint={C.crimson} tintK={0.28 * vis(t, c['1d'], v, 0.3, 0.6) + 0.5 * (t > cut ? 1 - ease(t, cut, cut + 0.9) : 0)} />

      {t < cut + 1.2 && t > v - 0.1 && (
        <Props3D cam={world}>
          <Cloud t={t} x={330} y={205} s={1.15} o={cloudO} shatter={shatter} />
          {t < cut && <Vortex k={ease(t, v, v + 2.4, Easing.linear)} from={cards.map((q) => [q.x, -q.y])} to={[330, 185, 0]} />}
        </Props3D>
      )}
      <Stage cam={world}>
        {t < cut && cards.map((q, i) => {
          const s = sp(t, q.at, 'hudPop'), k = suck(i), jit = i === 5 ? 3 : 0;
          return <At key={i} x={mix(q.x + (1 - s) * 90, 330, k) + jit * (rnd(Math.floor(t * 30)) - 0.5)} y={mix(q.y, -190, k * k) + jit * (rnd(Math.floor(t * 30) + 3) - 0.5)} z={q.z + (1 - s) * 900} rz={q.rz + (1 - s) * 7 + k * 40 * (i % 2 ? 1 : -1)} ry={q.ry} s={1 - k} o={Math.min(1, s * 2) * (1 - k * 0.5) * (i < 5 ? 1 - 0.55 * hit * (1 - ease(t, v, v + 0.3)) : 1)}>{q.el}</At>;
        })}
        {t > v && t < cut + 0.5 && ['OpenAI', 'Anthropic', 'Gemini'].map((n, i) => (
          <At key={n} x={330 + (i - 1) * 215} y={-196 + Math.abs(i - 1) * 26} z={130} o={vis(t, v + 0.5 + i * 0.12, cut + 0.12, 0.2, 0.1)}><div style={{...mono(25, C.light, 700), background: 'rgba(11,23,48,.86)', border: '1.5px solid rgba(220,233,245,.6)', borderRadius: 10, padding: '8px 16px'}}>{n} API</div></At>))}
      </Stage>
      {t > cut - 0.05 && t < cut + 1.3 && <Props3D cam={{...world, rx: 0, ry: 0, rz: 0}} style={{mixBlendMode: 'screen'}}><Laser y={170} k={ease(t, cut - 0.03, cut + 0.15, Easing.linear)} o={1 - ease(t, cut + 0.4, cut + 1.2)} /></Props3D>}

      <Stage cam={world}>
        {t > five - 0.1 && <At x={mix(345, 200, up)} y={mix(mix(620, 20, home), -260, up)} z={mix(0, -300, up)} rx={mix(mix(34, 2, home), 16, up)} ry={mix(-7, 0, up)} s={0.72} o={1 - ease(t, sev - 0.15, sev + 0.35)}>
          <Screen src="home_en.png"><Mark box={[28, 758, 140, 32]} at={c['6b'] - 0.1} to={sev - 0.2} color={C.amber} /></Screen>
        </At>}
      </Stage>
      {t > five && t < sev + 0.6 && <Props3D cam={world}><WireBox x={345} y={-20} w={1120} h={660} d={300} ry={-0.12} k={cube} o={0.95 * (1 - ease(t, sev - 0.2, sev + 0.4))} /></Props3D>}
      <Stage cam={world}>
        {t > five && <At x={110} y={-352} z={158} ry={-7} o={vis(t, five + 0.9, sev - 0.15)}><div style={{...mono(26, C.navy, 700), background: C.aqua, padding: '9px 18px', borderRadius: 9}}>127.0.0.1 · trust zone</div></At>}
        {t > sev - 0.2 && [0, 1, 2, 3].map((i) => { const k = ease(t, c['7' + 'bcde'[i]] - 0.3, c['7' + 'bcde'[i]]), gap = NX(1) - NX(0) - 306; return k <= 0 ? null : <At key={`w${i}`} x={NX(i + 0.5)} y={105} z={-10} w={gap + 40} h={5} o={1 - ease(t, eight - 0.1, eight + 0.25)}><div style={{height: 5, borderRadius: 9, background: C.aqua, boxShadow: `0 0 16px ${C.aqua}`, transform: `scaleX(${k})`, transformOrigin: '0 50%'}} /></At>; })}
        {t > sev - 0.2 && STAGES.map(([n, name, sub, ic], i) => {
          const at = c['7' + 'abcde'[i]] - 0.06, s = sp(t, at, 'hudPop'), hot = i === 2, code = i === 3, far = eight - 0.1, away = (i === 2 || i === 3) ? 1 : 1 - 0.75 * ease(t, far, far + 0.5), sep = ease(t, eight, eight + 0.6) * (i === 2 ? -26 : i === 3 ? 26 : i < 2 ? -40 : 40);
          const done = code && t > c['8b'] + 1.3;
          return <At key={n} x={NX(i) + sep} y={105 + (1 - s) * 70} z={hot || code ? 40 * s : 0} s={mix(0.8, 1, s)} o={Math.max(0.3 * ease(t, sev + 0.1 + i * 0.12, sev + 0.5 + i * 0.12), Math.min(1, s * 1.6)) * away}>
            <Glass edge={hot ? C.aqua : code ? '#9DB7E6' : C.line} glow={hot ? 'rgba(14,116,128,.9)' : undefined} style={{width: 306, padding: '26px 26px 24px', background: hot ? 'linear-gradient(160deg,#128a97,#0b4f5a)' : code ? 'linear-gradient(160deg,#21427a,#0d1f42)' : undefined}}>
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center', color: hot || code ? '#fff' : C.aqua}}><span style={mono(26, 'currentColor', 700)}>{n}</span>{done ? <Icon n="check" size={36} w={3} color={C.aqua} draw={ease(t, c['8b'] + 1.3, c['8b'] + 1.6)} /> : <Icon n={ic} size={34} />}</div>
              <div style={{fontSize: 41, fontWeight: 680, letterSpacing: '-.025em', marginTop: 20}}>{name}</div>
              <div style={{fontSize: 24, color: hot || code ? 'rgba(255,255,255,.86)' : C.dim, marginTop: 2}}>{sub}</div>
            </Glass></At>;
        })}
        {t > eight && <At x={NX(2) - 26} y={318} o={vis(t, eight + 0.9, c['9'] + 0.3)} rx={0}><div style={{width: 330, fontFamily: DISPLAY, fontSize: 25, lineHeight: 1.35, color: C.light}}><div style={{color: C.dim}}>“hand in by Monday 23:59”</div><div style={{fontWeight: 650, marginTop: 6}}>This is a deadline.</div></div></At>}
        {t > eight && <At x={NX(3) + 46} y={330} o={vis(t, c['8b'] + 0.5, c['9'] + 0.3)}><div style={{width: 330, ...mono(22, C.light), lineHeight: 1.75}}>{['date is in the text', 'date is not past', 'quote matches'].map((q, i) => <div key={q} style={{display: 'flex', gap: 12, alignItems: 'center', opacity: ease(t, c['8b'] + 0.6 + i * 0.35, c['8b'] + 0.8 + i * 0.35)}}><Icon n="check" size={22} w={3} color={C.aqua} />{q}</div>)}</div></At>}
        {t > eight - 0.2 && <At x={NX(2.5)} y={160} z={60} o={vis(t, eight, c['9'] + 0.5)}><div style={{width: 5, height: 470 * ease(t, eight, eight + 0.5), borderRadius: 9, background: `linear-gradient(transparent,${C.aqua} 20%,#fff 50%,${C.aqua} 80%,transparent)`, boxShadow: `0 0 ${24 + 14 * Math.sin(t * 6)}px ${C.aqua}`}} /></At>}
        {t > c['8b'] && t < c['8b'] + 1.5 && <At x={mix(NX(2) + 60, NX(3) + 20, ease(t, c['8b'] + 0.2, c['8b'] + 1.25))} y={60} z={110} o={vis(t, c['8b'] + 0.1, c['8b'] + 1.4, 0.15, 0.15)}><div style={{...mono(24, C.navy, 700), background: '#fff', borderRadius: 9, padding: '8px 14px', boxShadow: '0 12px 30px rgba(0,0,0,.4)'}}>“due Mon 23:59”</div></At>}
      </Stage>

      {t < v && <div style={{position: 'absolute', left: 88, bottom: 128, fontFamily: DISPLAY, fontWeight: 740, letterSpacing: '-.045em', lineHeight: 0.92, color: C.light, fontSize: 168}}>
        {([['5 apps.', c['1'] + 0.05, c['1c'] - 0.05], ['100 alerts.', c['1c'] - 0.05, c['2'] + 0.02], ['One bad click.', c['2'] + 0.02, v]] as [string, number, number][]).map(([w, a, b], i) => t >= a && t < b ? (
          <div key={w} style={{transform: `scale(${mix(1.18, 1, sp(t, a, 'impactLock'))})`, transformOrigin: '0 100%', opacity: Math.min(1, sp(t, a) * 2), color: i === 2 ? C.red : C.light, textShadow: '0 12px 50px rgba(4,11,27,.8)'}}>{w}</div>) : null)}
      </div>}
      <Headline w={500} lines={[
        {at: v + 0.1, to: c['4'] - 0.05, h: 'Cloud AI wants everything.'}, {at: c['4'], to: five - 0.25, h: 'We went the other way.'},
        {at: five + 0.1, to: six - 0.1, h: 'Meet Deskside.', tech: 'A desktop AI agent that lives on your own PC'}, {at: six, to: c['6b'] - 0.1, h: 'Your own GPU. Your say-so.', tech: 'No cloud AI behind it'}, {at: c['6b'], to: sev - 0.35, h: 'Made-up people. Real app.', tech: 'Everything in this film uses the simulated demo data'}]} />
      {t > cut && t < five && <div style={{position: 'absolute', left: 96, top: 420, width: 1200, opacity: vis(t, cut + 0.12, five - 0.25)}}>
        <div style={{display: 'inline-block', background: C.crimson, color: '#fff', fontFamily: DISPLAY, fontWeight: 740, fontSize: 92, letterSpacing: '-.03em', padding: '4px 30px 12px', borderRadius: 16, transform: `scale(${mix(1.3, 1, sp(t, cut + 0.1, 'impactLock'))})`, transformOrigin: '0 50%', boxShadow: '0 30px 80px rgba(184,58,52,.5)'}}>BLOCKED</div>
        <div style={{...mono(25, C.light), marginTop: 26, lineHeight: 1.6, background: 'rgba(6,14,32,.9)', border: '1.5px solid rgba(240,114,106,.5)', borderRadius: 14, padding: '18px 24px', width: 'fit-content'}}>
          <div><span style={{color: C.aqua}}>AST check in CI</span>  no cloud-LLM imports in secretary/</div>
          <div><span style={{color: C.red}}>PrivacyError</span>  refusing to send private data to non-local model</div></div>
      </div>}

      <Pop at={six + 0.35} to={c['6b'] - 0.1} x={96} y={350}>
        <Glass style={{width: 440, padding: '26px 30px'}}>
          <div style={{display: 'flex', alignItems: 'center', gap: 14, ...mono(24, C.aqua, 700)}}><Dot pulse={t} />LOCAL GPU</div>
          <div style={{fontSize: 40, fontWeight: 680, letterSpacing: '-.025em', marginTop: 12}}>Nanbeige 4.3 · 3B</div>
          <div style={{height: 14, borderRadius: 9, background: 'rgba(143,214,211,.18)', marginTop: 20, overflow: 'hidden'}}><div style={{height: '100%', width: `${vram * (4.1 / 8) * 100}%`, background: C.aqua, borderRadius: 9}} /></div>
          <div style={{display: 'flex', justifyContent: 'space-between', marginTop: 12, ...mono(23, C.light)}}><span><Roll v={4.1} dec={1} at={six + 0.9} dur={1.4} /> GB VRAM</span><span style={{color: C.dim}}>8 GB card</span></div>
        </Glass></Pop>
      <Pop at={six + 2.5} to={c['6b'] - 0.1} x={96} y={622}><Pill color={C.aqua} solid size={25}><Icon n="shield" size={28} w={2.3} />Non-local AI address? Refused</Pill></Pop>
      <Headline w={1728} align="center" y={110} size={70} lines={[{at: sev - 0.1, to: eight - 0.15, h: 'Five clear stages'}, {at: eight, to: c['9'] + 0.25, h: 'AI judges meaning. Plain code checks facts and rules.'}]} />
      <Veil o={ease(t, len - 0.3, len)} color={C.aqua} />

      {cards.map((q, i) => <Sfx key={i} n={i === 5 ? 'alert' : i < 3 ? 'tick' : 'ping'} at={q.at} v={i === 5 ? 0.4 : 0.5} />)}
      <Sfx n="riser" at={c['1c']} v={0.28} /><Sfx n="impact" at={c['2'] + 0.02} v={0.35} /><Sfx n="vacuum" at={v + 0.1} v={0.4} /><Sfx n="laser" at={cut - 0.03} v={0.5} />
      <Sfx n="bloom" at={five - 0.05} v={0.45} /><Sfx n="shimmer" at={six + 0.35} v={0.35} /><Sfx n="pop" at={six + 2.5} v={0.35} />
      {'abcde'.split('').map((k, i) => <Sfx key={k} n="marimba" at={c['7' + k] - 0.06} v={0.32} rate={1 + i * 0.12} />)}
      <Sfx n="lock" at={c['8b'] + 1.3} v={0.4} /><Sfx n="whoosh" at={c['9'] + 0.2} v={0.5} />
    </Shell>
  );
};
