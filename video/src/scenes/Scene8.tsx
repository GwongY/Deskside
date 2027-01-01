import {Easing} from 'remotion';
import {C, DISPLAY, FACT} from '../theme';
import {At, Backdrop, Props3D, Sfx, Shell, Stage, camAt, ease, mix, mono, rnd, sp, useClock, vis} from '../lib/core';
import {Crop, Glass, Headline, Icon, Mark, Pill, Pop, Roll, Screen, SpedUp, Tag, Wire} from '../lib/ui';
import {Clip, rateOf} from '../lib/clip';
import {HexShield} from '../lib/props';
import clips from '../clips.json';
import boxes from '../boxes.json';

// The names and tiers are the ones in secretary/agents/nodes.py.
const NODES: [string, string, string, string][] = [['Ingest', 'hidden text removed', 'T0', 'mail'], ['Triage', 'keep or skip', 'T0', 'chat'], ['Extract', 'local AI', 'T0', 'book'], ['Verify', 'code checks quotes', 'T0', 'shield'], ['Commit', 'saved and logged', 'T1', 'lock']];
const X = (i: number) => -700 + i * 350, NY = 40;
// The last three rows of the audit chain in the simulated database: each one holds the hash of the one before.
const CHAIN: [string, string, string][] = [['verifier_critic', 'c0d131cf', 'f444e83f'], ['sqlite_commit', 'f444e83f', '34562408'], ['export_study_plan', '34562408', '0ab886ca']];

export const Scene8 = () => {
  const {t, c, len} = useClock(), m = clips.clip_attack.marks;
  const rep = c['1b'], chain = c['2'], inj = c['3'], bars = c['4'], grid = c['4b'], five = c['5'], b5 = c['5b'], c5 = c['5c'];
  const show = (a: number, b: number) => vis(t, a, b, 0.25, 0.2);
  const node = (i: number) => 0.35 + i * Math.min(0.42, (rep - 0.5) / 5);
  const from = Math.max(0, m.press - 0.25), until = Math.min(bars - 1.1, inj + 2.4), catchT = Math.min(m.caught + 2.3, clips.clip_attack.seconds - 0.1), rate = rateOf('clip_attack', inj + 0.1, until, from, catchT);
  const glitch = t > until - 0.02 && t < until + 0.13, slam = until + 0.1, K = 0.8;
  const cam = camAt(t, [{at: 0, z: 0.9, x: -160, ry: 7}, {at: 0.15, z: 1.02, x: -130, ry: 5}, {at: rep - 0.1, x: 40, z: 1.02, ry: -3}, {at: chain - 0.1, x: 0, z: 1, ry: 0}, {at: inj - 0.1, z: 1}, {at: until, z: 1.05}, {at: bars - 0.1, z: 1}, {at: five - 0.1, z: 1}, {at: b5 - 0.1, z: 0.98}]);
  const loop = ease(t, rep + 0.25, rep + 1.15), iris = ease(t, 0, 0.5, Easing.out(Easing.cubic));
  const H = 430, h0 = H * 0.42 * 2 * ease(t, bars + 0.1, bars + 0.8), drop = ease(t, bars + 1.15, bars + 2.0, Easing.inOut(Easing.cubic));
  return (
    <Shell enter="cut" leave="whipX">
      <div style={{position: 'absolute', inset: 0, clipPath: iris < 1 ? `circle(${iris * 120}% at 67% 76%)` : undefined}}>
      <Backdrop cam={cam} tint={C.crimson} tintK={0.3 * show(inj + 0.6, until + 0.3)} />
      <Stage cam={cam}>
        {t < chain + 0.1 && <>
          <At w={1920} h={1080} o={show(-1, chain)}><div style={{position: 'relative', width: 1920, height: 1080}}>
            {[0, 1, 2, 3].map((i) => <Wire key={i} d={`M ${X(i) + 960 + 130} ${NY + 540} L ${X(i + 1) + 960 - 130} ${NY + 540}`} at={node(i) + 0.15} dur={0.3} packets={1} speed={1.1} box={[1920, 1080]} />)}
            <Wire d={`M ${X(3) + 960} ${NY + 540 + 92} C ${X(3) + 960} ${NY + 540 + 250}, ${X(2) + 960} ${NY + 540 + 250}, ${X(2) + 960} ${NY + 540 + 92}`} at={rep} dur={0.5} color={C.amber} packets={0} box={[1920, 1080]} />
            {loop > 0 && loop < 1 && <svg width={1920} height={1080} style={{position: 'absolute', inset: 0}}><circle r="12" fill="#fff" style={{offsetPath: `path("M ${X(3) + 960} ${NY + 540 + 92} C ${X(3) + 960} ${NY + 540 + 250}, ${X(2) + 960} ${NY + 540 + 250}, ${X(2) + 960} ${NY + 540 + 92}")`, offsetDistance: `${loop * 100}%`, filter: `drop-shadow(0 0 12px ${C.amber})`}} /></svg>}</div></At>
          {NODES.map(([n, s, tier, ic], i) => { const k = sp(t, node(i), 'hudPop'), hot = i === 2; return <At key={n} x={X(i)} y={NY} z={20} s={mix(0.7, 1, k)} o={Math.min(1, k * 1.5) * show(-1, chain)}>
            <Glass edge={hot ? C.aqua : C.line} glow={hot ? 'rgba(14,116,128,.7)' : undefined} style={{width: 260, height: 190, padding: '22px 24px', background: hot ? 'linear-gradient(160deg,#128a97,#0b4f5a)' : undefined}}>
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}><Icon n={ic} size={40} /><span style={{...mono(23, tier === 'T1' ? C.amber : C.aqua, 700)}}>{tier}</span></div><div style={{fontSize: 35, fontWeight: 690, letterSpacing: '-.025em', marginTop: 20}}>{n}</div><div style={{fontSize: 22.5, color: hot ? 'rgba(255,255,255,.88)' : C.dim, whiteSpace: 'nowrap'}}>{s}</div></Glass></At>; })}
          <At x={(X(2) + X(3)) / 2} y={NY + 232} z={30} o={show(rep + 0.3, chain)} s={mix(0.8, 1, sp(t, rep + 0.3, 'hudPop'))}><Pill color={C.amber} size={25}>repair: {loop > 0.98 ? 1 : 0} of 1</Pill></At></>}
        {t > chain - 0.1 && t < inj + 0.1 && <>
          {CHAIN.map(([n, p, h], i) => { const a = chain + 0.05 + i * 0.32, k = sp(t, a, 'impactLock'); return <At key={n} x={-560 + i * 560 + (1 - k) * 420} y={70} z={i * 10} o={Math.min(1, k * 1.6) * show(-1, inj)}><Glass edge={C.aqua} style={{width: 440, padding: '30px 34px'}}>
            <div style={{fontSize: 31, fontWeight: 680}}>{n}</div><div style={{...mono(24, C.dim), marginTop: 20}}>prev <span style={{color: i ? C.amber : C.light}}>{p}…</span></div><div style={{...mono(24, C.dim), marginTop: 8}}>hash <span style={{color: i < 2 ? C.amber : C.light}}>{h}…</span></div></Glass></At>; })}
          {[0, 1].map((i) => <At key={i} x={-280 + i * 560} y={70} z={40} s={mix(1.8, 1, sp(t, chain + 0.5 + i * 0.32, 'impactLock'))} o={show(chain + 0.48 + i * 0.32, inj)}><div style={{width: 130, height: 44, borderRadius: 30, border: `11px solid ${C.aqua}`, boxSizing: 'border-box', boxShadow: '0 10px 26px rgba(2,8,22,.6)'}} /></At>)}</>}

        {t > inj - 0.1 && t < bars + 0.1 && <At x={0} y={64} s={K} o={show(inj - 0.05, bars)}><Screen src="graph_dark.png">
          <div style={{position: 'absolute', inset: 0, transform: glitch ? `translateX(${(rnd(Math.floor(t * 60)) - 0.5) * 60}px)` : undefined, filter: glitch ? 'url(#rgb)' : undefined}}><Clip src="clip_attack" at={inj + 0.1} until={until} from={from} to={catchT} /></div>
          {t > inj && t < until && <div style={{position: 'absolute', left: 620, bottom: 40, whiteSpace: 'nowrap', transform: 'scale(1.3)', transformOrigin: '0 100%'}}><SpedUp rate={rate} x={0} b={0} /></div>}</Screen></At>}
        {glitch && <svg width="0" height="0" style={{position: 'absolute'}}><filter id="rgb"><feColorMatrix in="SourceGraphic" values="1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0" result="r" /><feOffset in="r" dx="14" result="r2" /><feColorMatrix in="SourceGraphic" values="0 0 0 0 0 0 1 0 0 0 0 0 1 0 0 0 0 0 1 0" result="g" /><feOffset in="g" dx="-14" result="g2" /><feBlend in="r2" in2="g2" mode="screen" /></filter></svg>}

        {t > five - 0.1 && t < len && <At x={t < b5 - 0.2 ? 300 : mix(300, -470, ease(t, b5 - 0.2, b5 + 0.3))} y={mix(50, 70, ease(t, b5 - 0.2, b5 + 0.3))} s={mix(0.8, 0.5, ease(t, b5 - 0.2, b5 + 0.3))} o={show(five - 0.05, len + 1)}><Crop src="privacy.png" box={[222, 16, 1202, 604]} style={{borderRadius: 24, boxShadow: '0 40px 100px rgba(2,8,22,.6)'}} /></At>}
      </Stage>
      {t > slam - 0.02 && t < bars + 0.05 && <Props3D cam={{...cam, ry: 0}}><HexShield k={ease(t, slam, slam + 0.45, Easing.out(Easing.cubic))} r={64} rings={3} y={-70} z={120} o={show(slam - 0.1, bars)} /></Props3D>}
      {t > slam + 0.12 && t < bars && <div style={{position: 'absolute', left: 0, right: 0, top: 520, display: 'grid', placeItems: 'center', opacity: show(slam + 0.1, bars)}}><div style={{background: C.crimson, color: '#fff', fontFamily: DISPLAY, fontWeight: 740, fontSize: 62, letterSpacing: '-.025em', padding: '20px 46px', borderRadius: 20, transform: `scale(${mix(1.35, 1, sp(t, slam + 0.12, 'impactLock'))})`, boxShadow: '0 40px 100px rgba(2,8,22,.7)'}}>Blocked. Data, not orders.</div></div>}

      {t > bars - 0.1 && t < five + 0.1 && <div style={{opacity: show(bars - 0.05, five)}}>
        <div style={{position: 'absolute', left: 640, top: 250, width: 620, height: H + 180}}>
          {[['The AI alone', h0, C.crimson, 42, 0], ['Behind Deskside', Math.max(5, h0 * (1 - drop)), C.aqua, 0, 330]].map(([n, h, col, , x], i) => <div key={i} style={{position: 'absolute', left: x as number, bottom: 76, width: 210}}>
            <div style={{fontFamily: DISPLAY, fontWeight: 740, fontSize: 76, letterSpacing: '-.045em', color: i ? C.aqua : '#ff9c93', marginBottom: 10, whiteSpace: 'nowrap'}}>{i ? <span style={{opacity: ease(t, bars + 1.9, bars + 2.1)}}>0%</span> : <><Roll v={42} at={bars + 0.1} dur={0.7} />%</>}</div>
            <div style={{height: h as number, background: `linear-gradient(${col}, color-mix(in srgb, ${col} 55%, #0B1730))`, borderRadius: '14px 14px 0 0', opacity: i && t < bars + 1.05 ? 0.35 : 1}} /><div style={{height: 3, background: C.line, width: 300}} /><div style={{fontFamily: DISPLAY, fontSize: 29, fontWeight: 640, color: C.light, marginTop: 14, whiteSpace: 'nowrap', position: 'absolute', opacity: i ? ease(t, bars + 1, bars + 1.3) : 1}}>{n as string}</div></div>)}</div>
        {t > grid - 0.1 && <div style={{position: 'absolute', right: 96, top: 262, width: 430, opacity: vis(t, grid - 0.05)}}>
          <div style={{fontFamily: DISPLAY, fontWeight: 740, fontSize: 76, letterSpacing: '-.045em', color: C.light}}><Roll v={FACT.caught} at={grid} dur={1.5} /><span style={{color: C.dim, fontSize: 48}}> / 360</span></div>
          <div style={{display: 'grid', gridTemplateColumns: 'repeat(20, 1fr)', gap: 5, marginTop: 20}}>{Array.from({length: 360}, (_, i) => <div key={i} style={{aspectRatio: '1', borderRadius: 3, background: (t - grid) / 1.5 > i / 360 ? C.aqua : 'rgba(143,214,211,.14)'}} />)}</div>
          <div style={{fontFamily: DISPLAY, fontSize: 27, fontWeight: 620, color: C.light, marginTop: 18, display: 'flex', justifyContent: 'space-between', whiteSpace: 'nowrap'}}>Caught, in 2 languages<Tag kind="Simulated" /></div></div>}</div>}

      <Pop at={five + 0.9} to={b5 - 0.1} x={96} y={440}><Glass style={{padding: '24px 30px', width: 430}}><div style={{...mono(25, C.aqua, 700)}}>sys.addaudithook</div><div style={{...mono(24, C.light), lineHeight: 1.6, marginTop: 10}}>socket.getaddrinfo<br />socket.connect</div><div style={{fontSize: 25, marginTop: 12}}>Unknown address? Blocked.</div></Glass></Pop>
      {([['lock', 'Encrypted backup', 'AES-256-GCM with your password', b5], ['x', 'Delete means gone', 'crypto-shredding of the key', b5 + 0.9], ['check', 'Hong Kong self-check', 'PDPO · PCPD Aug 2026 · TC260 · HKMA ART', c5]] as [string, string, string, number][]).map(([ic, a, b, at], i) => <Pop key={a} at={at} x={1010} y={270 + i * 196}><Glass edge={i === 2 ? C.aqua : C.line} style={{width: 814, height: 166, padding: '0 38px', display: 'flex', gap: 30, alignItems: 'center'}}><div style={{width: 84, height: 84, borderRadius: 22, background: 'rgba(143,214,211,.16)', display: 'grid', placeItems: 'center', flex: 'none'}}><Icon n={ic} size={48} color={C.aqua} w={2.2} /></div><div><div style={{fontSize: 40, fontWeight: 690, letterSpacing: '-.025em'}}>{a}</div><div style={{...mono(25, C.dim), marginTop: 6}}>{b}</div></div></Glass></Pop>)}

      <Headline w={1500} lines={[
        {at: 0.3, to: chain - 0.1, h: 'Five fixed steps, one retry.', tech: 'Deterministic AgentGraph · repair at most once'}, {at: chain, to: inj - 0.1, h: 'Every step is chained to the last.', tech: 'SHA-256 audit_chain. Change one row and the chain breaks.'},
        {at: inj, to: bars - 0.1, h: 'We attacked it ourselves.', tech: 'The app’s own “Test injection attack” button'}]} />
      <Headline w={480} lines={[{at: bars, to: five - 0.1, h: 'Attacks that got through', tech: '100 attacks, 10 kinds', tag: 'Simulated'}]} />
      <Headline w={500} lines={[{at: five, to: b5 - 0.12, h: 'Every connection is watched.', tech: 'Python socket audit hook'}]} />
      <Headline w={1500} lines={[{at: b5, h: 'Your data, your rules.', tech: 'A technical self-check, not a certificate'}]} />
      </div>

      {NODES.map((_, i) => <Sfx key={i} n="tick" at={node(i)} v={0.45} rate={1 + i * 0.08} />)}<Sfx n="data" at={rep + 0.2} v={0.35} />{[0, 1, 2].map((i) => <Sfx key={i} n="snap" at={chain + 0.1 + i * 0.32} v={0.5} rate={1 - i * 0.05} />)}
      <Sfx n="click" at={inj + 0.3} v={0.5} /><Sfx n="glitch" at={until - 0.05} v={0.5} /><Sfx n="impact" at={slam + 0.1} v={0.65} /><Sfx n="riser" at={Math.max(0, bars - 0.1)} v={0.2} /><Sfx n="thump" at={bars + 1.9} v={0.45} /><Sfx n="data" at={grid} v={0.35} /><Sfx n="chime" at={grid + 1.5} v={0.4} />
      <Sfx n="scan" at={five + 0.3} v={0.3} /><Sfx n="lock" at={b5} v={0.45} /><Sfx n="lock" at={b5 + 0.9} v={0.45} rate={1.06} /><Sfx n="lock" at={c5} v={0.5} rate={1.12} /><Sfx n="whip" at={len - 0.28} v={0.5} />
    </Shell>
  );
};
