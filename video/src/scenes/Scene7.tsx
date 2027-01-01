import {ReactNode} from 'react';
import {Easing} from 'remotion';
import {C, DISPLAY} from '../theme';
import {At, Backdrop, Sfx, Shell, Stage, camAt, ease, mix, mono, rnd, sp, useClock, vis} from '../lib/core';
import {Box, Caret, Crop, Cursor, Glass, Headline, Icon, Mark, Padlock, Pill, Pop, SH, SW, Screen, Win, typed} from '../lib/ui';
import boxes from '../boxes.json';

const LEAVES: Box = [284, 378, 1080, 215], STAYS: Box = [284, 430, 1080, 164], CARD: Box = [264, 20, 1122, 682];
const RUNGS: [string, string, string, string][] = [
  ['T0', 'Read', 'runs by itself', C.aqua], ['T1', 'Save on this PC', 'runs by itself', C.aqua], ['T2', 'Act', 'one tap from you', C.amber], ['T2S', 'Send one email', 'you approve every word', C.amber], ['T3', 'Pay, sign in, submit', 'no executor in the code', C.red]];
const Circle = ({x, y, k, color, icon, children}: {x: number; y: number; k: number; color: string; icon: string; children: ReactNode}) => (
  <div style={{position: 'absolute', left: x - 190, top: y - 190, width: 380, height: 380, borderRadius: 400, border: `3px solid ${color}`, background: `color-mix(in srgb, ${color} 17%, transparent)`, transform: `scale(${k})`, boxSizing: 'border-box'}} />
);

export const Scene7 = () => {
  const {t, c, len} = useClock();
  const card = c['1b'], two = c['2'], fat = c['2b'], guard = c['3'], can = c['3b'], four = c['4'], five = c['5'], stopAt = c['5b'];
  const show = (a: number, b: number) => vis(t, a, b, 0.25, 0.2);
  const click = can + 0.5, slam = Math.min(four + 1.05, five - 1.6), hit = sp(t, slam, 'impactLock');
  const jolt = t > slam && t < slam + 0.35 ? (1 - (t - slam) / 0.35) * 6 : 0, jx = (rnd(Math.floor(t * 60)) - 0.5) * 2 * jolt, jy = (rnd(Math.floor(t * 60) + 9) - 0.5) * 2 * jolt;
  const K = 0.77, PX = 330, cam = camAt(t, [
    {at: 0, z: 0.94}, {at: 0.1, z: 1, ry: 0}, {at: card - 0.1, z: 1, ry: -4}, {at: card + 1.4, ry: -1}, {at: two - 0.05, ry: 2, z: 1.02}, {at: guard - 0.05, z: 1, ry: 0}, {at: can - 0.05, z: 1.03, ry: -2}, {at: four - 0.1, z: 1, ry: 0}, {at: slam, z: 1.05}, {at: five - 0.1, z: 1}, {at: stopAt - 0.1, z: 1.0, ry: -2},
  ]);
  const fly = ease(t, guard + 0.25, guard + 0.95, Easing.in(Easing.quad)), bump = guard + 0.95, back = sp(t, bump, 'impactLock');
  const rung = (i: number) => five - 0.2 + i * Math.min(0.24, (stopAt - five - 0.4) / 6);
  const iris = ease(t, len - 0.42, len - 0.02, Easing.in(Easing.cubic));
  const tri: [number, number][] = [[330, 250], [170, 520], [490, 520]];
  return (
    <Shell enter="cut" leave="cut">
      <Backdrop cam={cam} dark={1 - 0.25 * show(card, guard)} tint={t > slam ? C.crimson : C.amber} tintK={t > slam && t < five ? 0.35 * show(slam, five) : 0.14 * show(card, can)} />
      <Stage cam={cam}>
        {t < card + 0.1 && <At x={350} y={60} w={660} h={760} o={show(0.1, card)}><div style={{position: 'relative', width: 660, height: 760}}>
          {([['Untrusted text', 'mail, websites, PDFs', 'mail', '#9DB7E6'], ['Private data', 'yours', 'lock', C.aqua], ['Real actions', 'send, book, pay', 'chat', C.amber]] as const).map(([a, b, ic, col], i) => { const k = sp(t, 0.25 + i * 0.5, 'hudPop'); return <div key={a}>
            <Circle x={tri[i][0]} y={tri[i][1]} k={k} color={col} icon={ic}>{null}</Circle>
            <div style={{position: 'absolute', left: tri[i][0] + [-150, -208, -92][i], top: tri[i][1] + [-140, 20, 20][i], width: 300, textAlign: 'center', opacity: k, fontFamily: DISPLAY, color: C.light}}><div style={{display: 'grid', placeItems: 'center', marginBottom: 6}}><Icon n={ic} size={38} color={col} /></div><div style={{fontSize: 30, fontWeight: 680, letterSpacing: '-.02em'}}>{a}</div><div style={{fontSize: 22, color: C.dim}}>{b}</div></div></div>; })}
          <div style={{position: 'absolute', left: 330 - 58, top: 428 - 58, width: 116, height: 116, borderRadius: 99, background: C.crimson, display: 'grid', placeItems: 'center', transform: `scale(${sp(t, 1.9, 'impactLock')})`, boxShadow: '0 0 60px rgba(184,58,52,.8)', color: '#fff'}}><Icon n="warn" size={62} w={2.2} /></div>
        </div></At>}

        {t > card - 0.15 && t < two + 0.1 && <At x={PX} y={20} s={K} o={show(card - 0.1, two + 0.05)}><Screen src="email_card.png" dim={0.5 * ease(t, card + 0.3, card + 0.7)} /></At>}
        {t > card + 0.3 && t < two + 0.1 && <At x={PX - 20 + (CARD[0] + CARD[2] / 2 - SW / 2) * K * (1 - 0.8 * ease(t, card + 0.35, card + 0.8))} y={20 + (CARD[1] + CARD[3] / 2 - SH / 2) * K} z={110 * sp(t, card + 0.4)} s={K * 0.97} o={show(card + 0.3, two + 0.05)}><Crop src="email_card.png" box={CARD} style={{boxShadow: `0 60px 130px rgba(2,8,22,.75), 0 0 0 5px ${C.amber}, 0 0 90px rgba(242,169,59,.45)`}} /></At>}

        {t > two - 0.1 && t < guard + 0.1 && <>
          <At x={PX + 10} y={-120} z={60} s={mix(0.86, 1, sp(t, two, 'hudPop'))} ry={-3} o={show(two - 0.05, guard)}><Crop src="email_card.png" box={LEAVES} s={0.98} style={{boxShadow: `0 40px 90px rgba(2,8,22,.6), 0 0 0 5px ${C.amber}`}} /></At>
          <At x={PX + 10} y={170} z={60} s={mix(0.86, 1, sp(t, two + 0.55, 'hudPop'))} ry={-3} o={show(two + 0.5, guard)}><Crop src="form.png" box={STAYS} s={0.98} style={{boxShadow: `0 40px 90px rgba(2,8,22,.6), 0 0 0 5px ${C.aqua}`}} /></At></>}

        {t > guard - 0.1 && t < can + 0.1 && <>
          <At x={-130} y={60} o={show(guard, can)} s={mix(0.8, 1, sp(t, guard, 'hudPop'))}><Glass edge={C.aqua} style={{width: 330, padding: '30px 30px', textAlign: 'center'}}><div style={{display: 'grid', placeItems: 'center', marginBottom: 10}}><Icon n="home" size={58} color={C.aqua} /></div><div style={{fontSize: 34, fontWeight: 680}}>Your PC</div><div style={{...mono(22), marginTop: 6}}>decoys hidden inside</div></Glass></At>
          <At x={790} y={60} o={show(guard, can)} s={mix(0.8, 1, sp(t, guard + 0.1, 'hudPop'))}><Glass style={{width: 260, padding: '30px 26px', textAlign: 'center'}}><div style={{display: 'grid', placeItems: 'center', marginBottom: 10}}><Icon n="globe" size={58} color={C.dim} /></div><div style={{fontSize: 34, fontWeight: 680, color: C.dim}}>Outside</div></Glass></At>
          <At x={480} y={60} z={30} o={show(guard + 0.15, can)}><div style={{width: 18, height: 560, borderRadius: 12, background: t > bump ? C.crimson : C.teal, boxShadow: `0 0 ${t > bump ? 70 : 34}px ${t > bump ? 'rgba(230,80,70,.9)' : 'rgba(143,214,211,.5)'}`}} /></At>
          <At x={mix(mix(-40, 300, fly), 215, back)} y={60} z={70} rz={t > bump ? -5 * back : 0} o={show(guard + 0.2, can)}><div style={{...mono(27, '#fff', 700), background: t > bump ? C.crimson : C.slate, border: '2px solid rgba(255,255,255,.35)', padding: '16px 22px', borderRadius: 12, whiteSpace: 'nowrap', boxShadow: '0 24px 60px rgba(2,8,22,.6)'}}>DECOY-db3e9792</div></At>
          <At x={480} y={-262} z={40} o={show(guard + 0.15, can)}><div style={{...mono(26, t > bump ? '#ffb3ab' : C.aqua, 700)}}>{t > bump ? 'BLOCKED BY THE OUTBOUND GUARD' : 'OUTBOUND GUARD'}</div></At></>}

        {t > can - 0.1 && t < four + 0.1 && <At x={PX} y={20} s={K} o={show(can - 0.05, four)}>
          <Screen src={t < click + 0.15 ? 'email_card.png' : 'email_cancelled.png'}>
            {t < click + 0.15 && <Mark box={boxes.email_card.cancel as Box} at={can} color={C.teal} pad={5} />}
            <Cursor stops={[{at: can - 0.3, x: 820, y: 560}, {at: click, x: boxes.email_card.cancel[0] + 62, y: boxes.email_card.cancel[1] + 28, click: true}]} size={40} /></Screen></At>}

        {t > five - 0.25 && t < stopAt + 0.1 && RUNGS.map(([n, a, b, col], i) => { const s = sp(t, rung(i), 'hudPop'), last = i === 4; return (
          <At key={n} x={20 + i * 118} y={330 - i * 142} z={i * 12} s={mix(0.85, 1, s)} o={Math.min(1, s * 1.6) * (1 - ease(t, stopAt - 0.1, stopAt + 0.08))}>
            <Glass edge={col} glow={last ? 'rgba(184,58,52,.6)' : undefined} style={{width: 640, height: 116, display: 'flex', alignItems: 'center', gap: 24, padding: '0 28px', borderStyle: last ? 'dashed' : 'solid', borderWidth: last ? 3 : 1.5, background: last ? 'rgba(90,24,34,.82)' : undefined}}>
              <span style={{...mono(40, col, 700), width: 86}}>{n}</span><div><div style={{fontSize: 32, fontWeight: 680, letterSpacing: '-.02em'}}>{a}</div><div style={{fontSize: 24, color: last ? '#ffb3ab' : C.dim}}>{b}</div></div>{last && <div style={{marginLeft: 'auto'}}><Padlock k={1} size={54} color={C.red} /></div>}</Glass></At>); })}

        {t > stopAt - 0.1 && <At x={PX} y={40} o={vis(t, stopAt - 0.05)}><Win title="Agent Chrome · Hall payment (practice page)" w={1080} h={640} active body={{padding: '44px 60px', background: '#f6f8fa'}}>
          <div style={{fontSize: 42, fontWeight: 700, letterSpacing: '-.025em'}}>Hall fee, Semester 2</div><div style={{display: 'flex', justifyContent: 'space-between', fontSize: 30, marginTop: 34, paddingBottom: 18, borderBottom: '2px solid #d7e0e8'}}><span>Amount</span><b>HK$6,200</b></div><div style={{display: 'flex', justifyContent: 'space-between', fontSize: 30, marginTop: 18}}><span>Due</span><b>15 Jan 2027</b></div>
          <div style={{position: 'absolute', right: 60, bottom: 56, background: '#1b5f9e', color: '#fff', fontSize: 34, fontWeight: 680, padding: '20px 56px', borderRadius: 14}}>Pay now</div>
          <div style={{position: 'absolute', right: 40, bottom: 36, width: 274, height: 120, borderRadius: 24, border: `5px dashed ${C.crimson}`, boxSizing: 'border-box', opacity: ease(t, stopAt + 0.85, stopAt + 1.05)}} />
          <div style={{position: 'absolute', left: 60, bottom: 56, display: 'flex', gap: 14, alignItems: 'center', fontSize: 31, fontWeight: 680, color: C.crimson, opacity: ease(t, stopAt + 0.95, stopAt + 1.15)}}><Icon n="user" size={38} />This step is yours</div>
          <Cursor stops={[{at: stopAt, x: 300, y: 220}, {at: stopAt + 0.9, x: 700, y: 470}]} size={42} /></Win></At>}
      </Stage>

      <Headline w={500} lines={[
        {at: 0.15, to: card - 0.12, h: 'All three at once is the danger.', tech: 'The Rule of Two'}, {at: card, to: two - 0.1, h: 'So it stops and asks.', tech: 'HMAC-signed · single use'}, {at: two, to: fat - 0.06, h: 'See what leaves. See what stays.', tech: 'The card is signed over these exact words'},
        {at: fat, to: guard - 0.06, h: 'Too fast? It asks again.', tech: 'Anti-click-fatigue: under 3 seconds needs a second yes'}, {at: guard, to: can - 0.06, h: 'Planted decoys catch leaks.', tech: '7-day Undo for changes on this PC'}, {at: can, to: four - 0.1, h: 'Cancel means nothing goes out.'},
        {at: five, to: stopAt - 0.1, h: 'Tier 3 has no code to run.', tech: 'The ProposedAction schema cannot even name it', warn: true}, {at: stopAt, h: 'It stops at the last button.'}]} />
      {t > four - 0.05 && t < five && <div style={{position: 'absolute', inset: 0, opacity: 1 - ease(t, five - 0.2, five - 0.02), transform: `translate(${jx}px,${jy}px)`}}>
        <div style={{position: 'absolute', left: 0, right: 0, top: 210, display: 'grid', placeItems: 'center', transform: `scale(${mix(0.9, 1, sp(t, four, 'hudPop'))})`, opacity: ease(t, four, four + 0.15)}}><div style={{width: 900, height: 110, borderRadius: 26, background: '#fff', color: C.ink, fontFamily: DISPLAY, fontSize: 46, fontWeight: 620, display: 'flex', alignItems: 'center', padding: '0 38px', boxSizing: 'border-box', boxShadow: '0 40px 100px rgba(2,8,22,.6)'}}>{typed('Pay my hall fee', ease(t, four + 0.1, slam - 0.15, Easing.linear))}<Caret /></div></div>
        {t > slam - 0.02 && <div style={{position: 'absolute', left: -20, right: -20, top: 420, height: 300, background: 'linear-gradient(#c8433c,#8f2a26)', transform: `scaleY(${mix(1.5, 1, hit)}) translateX(${(1 - Math.min(1, hit)) * -1900}px)`, boxShadow: '0 0 120px rgba(200,60,52,.7)', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 60, color: '#fff', fontFamily: DISPLAY}}>
          <Padlock k={sp(t, slam + 0.18, 'impactLock')} size={150} color="#fff" /><div><div style={{...mono(30, 'rgba(255,255,255,.85)', 700)}}>TIER 3</div><div style={{fontSize: 62, fontWeight: 740, letterSpacing: '-.03em', lineHeight: 1.14}}>Never pays. Never submits.<br />Never types your account passwords.</div></div></div>}</div>}
      <Pop at={fat + 0.15} to={guard - 0.05} x={96} y={470}><Glass edge={C.amber} style={{padding: '22px 28px', width: 430}}><div style={{...mono(50, C.amber, 700)}}>0.9 s</div><div style={{fontSize: 25, lineHeight: 1.35, marginTop: 6}}>“This email was approved seconds after it appeared. Read it, then confirm again.”</div></Glass></Pop>
      <Pop at={bump + 0.5} to={can - 0.05} x={96} b={150}><Pill><Icon n="chat" size={26} color={C.aqua} />Discord minimal mode: counts only</Pill></Pop>
      {iris > 0 && <div style={{position: 'absolute', left: 1290, top: 820, width: 0, height: 0}}><div style={{position: 'absolute', left: -1700 * iris, top: -1700 * iris, width: 3400 * iris, height: 3400 * iris, borderRadius: '50%', background: C.navy, border: `${14 * (1 - iris) + 2}px solid ${C.aqua}`, boxSizing: 'border-box'}} /></div>}

      {[0, 1, 2].map((i) => <Sfx key={i} n="pop" at={0.25 + i * 0.5} v={0.35} rate={1 + i * 0.1} />)}<Sfx n="alert" at={1.9} v={0.3} /><Sfx n="amber" at={card + 0.4} v={0.4} /><Sfx n="click" at={two} v={0.45} /><Sfx n="click" at={two + 0.55} v={0.45} rate={1.1} /><Sfx n="tick" at={fat + 0.15} v={0.4} />
      <Sfx n="data" at={guard + 0.25} v={0.35} /><Sfx n="bounce" at={bump} v={0.55} /><Sfx n="click" at={click} v={0.6} /><Sfx n="type" at={four + 0.1} v={0.3} /><Sfx n="thud" at={slam} v={0.75} /><Sfx n="lock" at={slam + 0.2} v={0.6} />
      {RUNGS.map((_, i) => <Sfx key={i} n="tick" at={rung(i)} v={0.45} rate={1 + i * 0.1} />)}<Sfx n="lock" at={rung(4) + 0.15} v={0.45} /><Sfx n="bounce" at={stopAt + 0.9} v={0.3} /><Sfx n="whoosh" at={len - 0.45} v={0.4} />
    </Shell>
  );
};
