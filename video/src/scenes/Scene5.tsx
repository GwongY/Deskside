import {ReactNode} from 'react';
import {Easing} from 'remotion';
import {C, DISPLAY} from '../theme';
import {At, Backdrop, Props3D, Sfx, Shell, Stage, camAt, ease, mix, mono, sp, useClock, vis} from '../lib/core';
import {Bars, Box, Crop, Dot, Glass, Headline, Icon, Padlock, Pill, Pop, Recreated, Roll, Tag, Win, Wire, typed} from '../lib/ui';
import {Arc3D, HexShield, Ring} from '../lib/props';

const Node = ({name, sub, icon, hot, w = 300}: {name: string; sub: string; icon: string; hot?: boolean; w?: number}) => (
  <Glass edge={hot ? C.aqua : C.line} glow={hot ? 'rgba(14,116,128,.75)' : undefined} style={{width: w, padding: '20px 24px', display: 'flex', gap: 18, alignItems: 'center', background: hot ? 'linear-gradient(160deg,#128a97,#0b4f5a)' : 'linear-gradient(160deg,#24477c,#102349)'}}>
    <div style={{width: 54, height: 54, borderRadius: 15, background: 'rgba(255,255,255,.14)', display: 'grid', placeItems: 'center', flex: 'none'}}><Icon n={icon} size={30} /></div>
    <div><div style={{fontSize: 30, fontWeight: 670, letterSpacing: '-.02em', whiteSpace: 'nowrap'}}>{name}</div><div style={{fontSize: 22, color: hot ? 'rgba(255,255,255,.85)' : C.dim, whiteSpace: 'nowrap'}}>{sub}</div></div></Glass>
);
const Bubble = ({children, me}: {children: ReactNode; me?: boolean}) => <div style={{fontFamily: DISPLAY, fontSize: 32, fontWeight: 600, padding: '18px 26px', borderRadius: me ? '26px 26px 6px 26px' : '26px 26px 26px 6px', background: me ? C.aqua : '#fff', color: C.ink, boxShadow: '0 24px 60px rgba(2,8,22,.5)', whiteSpace: 'nowrap'}}>{children}</div>;
const BigStat = ({name, at, med}: {name: string; at: number; med: string}) => {
  const {t} = useClock();
  return <Glass style={{width: 560, padding: '34px 40px'}}>
    <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}><span style={{fontSize: 36, fontWeight: 660}}>{name}</span><Tag kind="Real" size={23} /></div>
    <div style={{fontSize: 150, fontWeight: 740, letterSpacing: '-.055em', lineHeight: 1.05, marginTop: 8}}><Roll v={10} at={at} dur={0.5} /><span style={{color: C.dim, fontSize: 84}}> / 10</span></div>
    <div style={{display: 'flex', gap: 8, marginTop: 10}}>{Array.from({length: 10}, (_, i) => <div key={i} style={{flex: 1, height: 14, borderRadius: 5, background: ease(t, at + i * 0.05, at + i * 0.05 + 0.1) > 0.5 ? C.aqua : 'rgba(143,214,211,.16)'}} />)}</div>
    <div style={{...mono(25, C.light), marginTop: 20}}>{med} typical send (median)</div></Glass>;
};

export const Scene5 = () => {
  const {t, c, len} = useClock();
  const two = c['2'], three = c['3'], four = c['4'], sixA = c['6'], lock = c['5'];
  const go = c['1'] + 0.75, done = go + 1.8, watch = Math.min(1.8, Math.max(0, t - go));
  const stat = Math.min(three - 0.9, Math.max(two - 0.05, done + 0.45)), sent = stat + 0.1;
  const cam = camAt(t, [{at: 0, z: 0.96, ry: 3}, {at: 0.1, z: 1}, {at: stat - 0.1, z: 1, ry: -2}, {at: four - 0.1, z: 1, ry: 5}, {at: four + 0.4, ry: -4}, {at: sixA - 0.1, x: 0, ry: 0, z: 1}, {at: lock - 0.05, z: 1}]);
  const flat = {x: 0, y: 0, z: 1, rx: 0, ry: 0, rz: 0};
  const hub: [number, number] = [270, 70], spokes: {p: [number, number]; n: string; s: string; i: string; hot?: boolean}[] = [
    {p: [-170, -190], n: 'You', s: 'the owner', i: 'user'}, {p: [-170, 330], n: 'Local AI', s: 'on this PC', i: 'shield', hot: true}, {p: [710, -190], n: 'Claude', s: 'stand-in', i: 'chat'}, {p: [710, 330], n: 'Muse', s: 'stand-in', i: 'chat'}];
  const wire = (p: [number, number]) => `M ${p[0] + 960} ${p[1] + 540} Q ${(p[0] + hub[0]) / 2 + 960} ${(p[1] + hub[1]) / 2 + 540 - 30} ${hub[0] + 960} ${hub[1] + 540}`;
  const show = (a: number, b: number) => vis(t, a, b, 0.25, 0.22);
  const ask = ease(t, sixA + 0.55, sixA + 1.2), pass = c['6b'], reply = pass + 0.95;
  return (
    <Shell enter="whipX" leave="dive">
      <Backdrop cam={cam} tint={C.amber} tintK={0.16 * vis(t, lock, len + 1)} />
      {t < sent && <Stage cam={cam}>
        <At x={-330} y={90} ry={9} o={show(-1, sent)}><Win title="Your work" w={720} h={520} active body={{padding: '34px 42px'}}>
          {[0.92, 0.8, 0.96, 0.6, 0.88, 0.72].map((w, i) => <div key={i} style={{height: 20, borderRadius: 9, width: `${w * 100}%`, background: '#dbe4ec', marginBottom: 26}} />)}
          <div style={{position: 'absolute', right: 20, bottom: 18, display: 'flex', gap: 10, alignItems: 'center', background: '#e6f3f2', color: C.teal, fontWeight: 650, fontSize: 22, padding: '8px 16px', borderRadius: 10}}><Dot color={C.teal} pulse={t} />Still in front</div></Win></At>
        <At x={480} y={70} z={-60} ry={-10} o={show(-1, sent)}><Win title="Gemini" w={720} h={520} body={{padding: '40px 42px', background: '#f7f9fc'}}>
          <div style={{fontSize: 38, fontWeight: 560, color: '#8292ab'}}>Hello</div>
          {t > done - 0.35 && <div style={{position: 'absolute', right: 42, top: 130}}><div style={{background: '#dfe8f6', fontSize: 30, fontWeight: 600, padding: '14px 26px', borderRadius: '24px 24px 6px 24px', transform: `scale(${sp(t, done - 0.35, 'hudPop')})`, transformOrigin: '100% 100%'}}>hi</div></div>}
          <div style={{position: 'absolute', left: 42, right: 42, bottom: 40, height: 84, borderRadius: 42, border: '2px solid #cdd8e6', background: '#fff', display: 'flex', alignItems: 'center', padding: '0 14px 0 30px', fontSize: 30, color: C.ink}}>{t > go + 0.55 && t < done - 0.35 ? 'hi' : <span style={{color: '#9aa8bd'}}>Ask Gemini</span>}<div style={{marginLeft: 'auto', width: 58, height: 58, borderRadius: 30, background: t > done - 0.45 && t < done ? C.teal : '#dfe8f6', color: t > done - 0.45 && t < done ? '#fff' : C.teal, display: 'grid', placeItems: 'center'}}><svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M12 19V5M6 11l6-6 6 6" /></svg></div></div></Win></At>
      </Stage>}
      {t > go - 0.1 && t < sent && <Props3D cam={cam}><Arc3D a={[-330, 40, 90]} b={[440, -210, 10]} lift={330} k={ease(t, go + 0.05, go + 0.75, Easing.inOut(Easing.quad))} o={show(go, sent)} /></Props3D>}
      <Pop at={c['1'] + 0.25} to={sent - 0.05} x={96} b={140}><Glass edge={C.aqua} style={{padding: '18px 26px', display: 'flex', gap: 18, alignItems: 'center', fontSize: 32, fontWeight: 640, borderRadius: 24}}><Icon n="mic" size={36} color={C.aqua} />“{typed('send hi to Gemini', ease(t, c['1'] + 0.3, go - 0.05, Easing.linear))}”</Glass></Pop>
      <Pop at={go - 0.15} to={sent - 0.05} r={96} y={100}><Glass edge={t > done ? C.aqua : C.line} style={{padding: '16px 28px', display: 'flex', gap: 20, alignItems: 'center'}}><span style={{...mono(64, C.light, 700), fontVariantNumeric: 'tabular-nums'}}>{watch.toFixed(2)}s</span>{t > done && <div style={{width: 52, height: 52, borderRadius: 30, background: C.aqua, color: C.navy, display: 'grid', placeItems: 'center', transform: `scale(${sp(t, done, 'hudPop')})`}}><Icon n="check" size={32} w={3.4} /></div>}</Glass></Pop>

      {t > stat - 0.15 && t < four + 0.1 && <Stage cam={cam}>
        <At x={mix(-1100, -310, sp(t, stat))} y={70} ry={mix(0, 84, ease(t, four - 0.3, four, Easing.in(Easing.quad)))} o={show(stat, four + 0.02)}><BigStat name="Gemini app" at={stat + 0.25} med="1.8 s" /></At>
        <At x={mix(1100, 310, sp(t, stat + 0.12))} y={70} ry={mix(0, -84, ease(t, four - 0.3, four, Easing.in(Easing.quad)))} o={show(stat, four + 0.02)}><BigStat name="Muse app" at={stat + 0.4} med="1.4 s" /></At></Stage>}
      <Pop at={c['3b']} to={four - 0.25} x={650} b={150}><Pill color={C.aqua} solid size={27}><Icon n="shield" size={28} w={2.3} />Only your exact words leave the PC</Pill></Pop>
      {t > three && t < four && <div style={{position: 'absolute', left: 0, right: 0, bottom: 104, textAlign: 'center', ...mono(20, C.dim), opacity: show(three, four - 0.2)}}>Bosco’s PC, 28 Dec 2026. An earlier Gemini round scored 9 of 10.</div>}

      {t > four - 0.1 && t < sixA + 0.1 && <Stage cam={cam}>
        <At w={1920} h={1080} o={show(four, sixA)}><div style={{position: 'relative', width: 1920, height: 1080}}>{spokes.map((s, i) => <Wire key={i} d={wire(s.p)} at={four + 0.35 + i * 0.12} box={[1920, 1080]} packets={2} speed={0.45} color={s.hot ? C.aqua : '#9DB7E6'} />)}</div></At>
        {spokes.map((s, i) => <At key={s.n} x={s.p[0]} y={s.p[1]} z={20} s={mix(0.7, 1, sp(t, four + 0.2 + i * 0.12, 'hudPop'))} o={show(four + 0.2 + i * 0.12, sixA)}><Node name={s.n} sub={s.s} icon={s.i} hot={s.hot} /></At>)}
        <At x={hub[0]} y={hub[1]} z={70} s={mix(0.7, 1, sp(t, four + 0.05, 'hudPop'))} o={show(four + 0.05, sixA)}><Glass edge={C.aqua} glow="rgba(143,214,211,.35)" style={{padding: '28px 40px', textAlign: 'center', background: 'linear-gradient(160deg,#24477c,#102349)'}}><div style={{fontSize: 40, fontWeight: 700, letterSpacing: '-.025em'}}>Group chat on your PC</div><div style={{...mono(25), marginTop: 6}}>MCP · 127.0.0.1:8771</div></Glass></At></Stage>}
      <Pop at={four + 0.9} to={sixA - 0.05} r={96} y={104}><div style={{...mono(28, C.navy, 700), background: C.amber, padding: '12px 22px', borderRadius: 11}}>Stand-in AIs</div></Pop>

      {t > sixA - 0.1 && <>
        <Stage cam={cam}>
          <At x={-640} y={70} s={mix(0.8, 1, sp(t, sixA, 'hudPop'))} o={vis(t, sixA)}><Node name="Mei Ling’s AI" sub="a friend you added" icon="user" w={350} /></At>
          <At x={640} y={70} s={mix(0.8, 1, sp(t, sixA + 0.1, 'hudPop'))} o={vis(t, sixA + 0.1)}><Node name="Your Deskside" sub="on this PC" icon="shield" hot w={350} /></At>
          <At w={1920} h={1080} z={-20}><div style={{position: 'relative', width: 1920, height: 1080}}><Wire d="M 500 610 L 1420 610" at={sixA + 0.2} box={[1920, 1080]} /></div></At>
          <At x={0} y={70} z={30} s={mix(0.8, 1, sp(t, sixA + 0.25, 'hudPop'))} o={vis(t, sixA + 0.25)}><Glass edge={t > lock ? C.amber : C.aqua} glow={t > lock ? 'rgba(242,169,59,.45)' : 'rgba(14,116,128,.6)'} style={{width: 420, padding: '24px 30px', background: 'linear-gradient(160deg,#24477c,#102349)'}}>
            <div style={{...mono(22, C.aqua, 700)}}>RULES FOR MEI LING</div>
            {([['Free times', 'share', C.aqua, pass], ['Deadlines', 'ask me', C.amber, lock], ['Grades', 'never', C.red, 1e6]] as [string, string, string, number][]).map(([a, b, col, k]) => <div key={a} style={{display: 'flex', justifyContent: 'space-between', fontSize: 29, fontWeight: 620, marginTop: 14, padding: '8px 14px', marginLeft: -14, marginRight: -14, borderRadius: 10, background: t > k && t < k + 1.6 ? 'rgba(255,255,255,.13)' : undefined}}><span>{a}</span><span style={{color: col}}>{b}</span></div>)}</Glass></At>
          <At x={mix(-560, 560, ask)} y={-150} z={90} o={show(sixA + 0.45, reply)}><Bubble>Are you free Friday?</Bubble></At>
          <At x={mix(560, -560, ease(t, reply, reply + 0.65))} y={-150} z={90} o={show(reply, lock + 0.1)}><Bubble me>Free after 4 pm</Bubble></At>
          <At x={mix(620, 285, ease(t, lock - 0.1, lock + 0.35, Easing.out(Easing.quad)))} y={300} z={90} o={vis(t, lock - 0.1)}><div style={{...mono(28, C.ink, 700), background: '#fff', borderRadius: 14, padding: '16px 24px', boxShadow: '0 24px 60px rgba(2,8,22,.5)'}}>“Assignment 2: Mon 23:59”</div></At>
          <At x={20} y={300} z={110} s={mix(1.4, 1, sp(t, lock + 0.32, 'impactLock'))} o={vis(t, lock + 0.3)}><Padlock k={sp(t, lock + 0.4, 'impactLock')} size={120} color={C.amber} /></At>
        </Stage></>}
      <Headline w={1000} lines={[
        {at: 0.2, to: stat - 0.08, h: 'It sends while you work.'}, {at: stat, to: four - 0.12, h: 'Real apps. Real runs.'},
        {at: four, to: sixA - 0.12, h: 'Every AI in one room.', tech: 'Local MCP group chat · optional Tailscale Funnel'},
        {at: sixA, to: lock - 0.08, h: 'Friends’ AIs ask. Your rules answer.', tech: 'Friends A2A · per-friend topic rules in code'}, {at: lock, h: 'Private facts wait for your yes.', tech: 'Signed T2 card, every time', warn: true}]} />
      <Recreated to={stat} text="Animated recreation of the real run" /><Recreated at={four + 0.2} text="Animated recreation" />

      <Sfx n="type" at={c['1'] + 0.3} v={0.22} /><Sfx n="data" at={go} v={0.4} /><Sfx n="ping" at={done} v={0.5} /><Sfx n="thump" at={stat + 0.1} v={0.45} /><Sfx n="thump" at={stat + 0.24} v={0.45} rate={1.1} /><Sfx n="shimmer" at={c['3b']} v={0.3} /><Sfx n="whoosh" at={four - 0.25} v={0.35} /><Sfx n="chime" at={four + 0.2} v={0.3} />
      <Sfx n="pop" at={sixA} v={0.35} /><Sfx n="data" at={sixA + 0.5} v={0.3} /><Sfx n="ping" at={reply} v={0.4} /><Sfx n="lock" at={lock + 0.38} v={0.55} /><Sfx n="amber" at={lock + 0.45} v={0.35} /><Sfx n="whoosh" at={len - 0.4} v={0.4} />
    </Shell>
  );
};
