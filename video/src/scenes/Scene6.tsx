import {ReactNode} from 'react';
import {Easing} from 'remotion';
import {C, DISPLAY} from '../theme';
import {At, Backdrop, Props3D, Sfx, Shell, Stage, camAt, ease, mix, mono, rnd, sp, useClock, vis} from '../lib/core';
import {Box, Crop, Cursor, Glass, Headline, Icon, Keycap, Mark, Pill, Pop, Recreated, SH, SW, Screen, Tag, Veil} from '../lib/ui';
import {LockRing} from '../lib/props';
import boxes from '../boxes.json';

const Money = ({title, big, sub, icon, mark}: {title: string; big: ReactNode; sub: ReactNode; icon: string; mark?: string}) => (
  <Glass style={{width: 460, padding: '28px 32px'}}><div style={{display: 'flex', gap: 14, alignItems: 'center', fontSize: 26, color: C.dim, fontWeight: 600}}><Icon n={icon} size={30} color={C.aqua} />{title}</div>
    <div style={{fontSize: 50, fontWeight: 700, letterSpacing: '-.03em', marginTop: 14}}>{big}</div><div style={{fontSize: 25, color: mark ?? C.dim, marginTop: 4}}>{sub}</div></Glass>
);
const Paper = ({w = 360, children, title = 'Hall form.pdf', glow}: {w?: number; children?: ReactNode; title?: string; glow?: boolean}) => (
  <div style={{width: w, background: '#fff', color: C.ink, borderRadius: 16, padding: '26px 30px', boxSizing: 'border-box', fontFamily: DISPLAY, boxShadow: `0 40px 90px rgba(2,8,22,.55)${glow ? `, 0 0 60px rgba(143,214,211,.55), 0 0 0 4px ${C.aqua}` : ''}`}}>
    <div style={{display: 'flex', gap: 12, alignItems: 'center', fontSize: 26, fontWeight: 680}}><Icon n="file" size={30} color={C.teal} />{title}</div>{children}</div>
);
const ROWS: [string, string, string][] = [['HKID', 'A123456(3)', 'A12****(3)'], ['Phone', '5550 0123', '****0123']];

export const Scene6 = () => {
  const {t, c, len} = useClock();
  const two = c['2'], three = c['3'], four = c['4'], five = c['5'], six = c['6'], sev = c['7'], sevB = c['7b'];
  const flat = {x: 0, y: 0, z: 1, rx: 0, ry: 0, rz: 0}, K = 0.77, PX = 330, fb = boxes.form as unknown as {fill: Box; values: Box};
  const fill = five + 1.15, merge = fill + 0.45, paste = six + 1.1;
  const cam = camAt(t, [{at: 0, z: 0.9, x: 0}, {at: 0.1, z: 1}, {at: two - 0.1, x: 0, z: 1, ry: -3}, {at: two + 1.5, ry: 3}, {at: three - 0.1, ry: 0, z: 1}, {at: four + 1.6, z: 0.99, x: 10}, {at: five - 0.1, z: 1, ry: -2}, {at: six - 0.1, ry: 0, z: 1}, {at: sev, z: 1.02, x: 30, y: 6}, {at: sevB, z: 1, x: 0, y: 0}]);
  const show = (a: number, b: number) => vis(t, a, b, 0.25, 0.22);
  const lockIn = ease(t, 0.1, 1.1), mask = ease(t, two + 2.2, two + 2.7), split = sp(t, four - 0.1, 'impactLock'), dark = ease(t, len - 0.45, len - 0.05);
  const jit = t > sev + 0.3 && t < sev + 0.7 ? (rnd(Math.floor(t * 60)) - 0.5) * 9 : 0;
  return (
    <Shell enter="dive" leave="cut">
      <Backdrop cam={cam} tint={C.crimson} tintK={0.3 * show(sev + 0.2, len)} dark={1 - 0.6 * dark} />
      {t < two && <><Props3D cam={cam}><LockRing r={285 * mix(0.6, 1, sp(t, 0.1))} x={330} y={-50} turn={mix(-1.8, 0.35, ease(t, 0.1, two - 0.4, Easing.bezier(0.3, 0, 0.1, 1)))} o={lockIn * (1 - ease(t, two - 0.3, two))} /></Props3D>
        <Stage cam={cam}><At x={330} y={50} z={20} o={show(0.3, two)}><div style={{display: 'grid', placeItems: 'center', gap: 14}}><Icon n="lock" size={120} color={C.light} w={1.5} /><div style={{...mono(28, C.light, 700)}}>finance.db</div><div style={{...mono(22)}}>SQLCipher · DPAPI key</div></div></At>
          {(['bill', 'work', 'heart'] as const).map((n, i) => { const k = ease(t, 0.6 + i * 1.05, 2.0 + i * 1.05, Easing.in(Easing.cubic)); return <At key={n} x={mix(330 + [-470, 400, 400][i], 330, k)} y={mix([90, -260, 330][i], 50, k)} z={60} s={mix(1, 0.15, k)} o={k >= 1 ? 0 : vis(t, 0.2 + i * 0.5)}><Glass style={{padding: '18px 24px', display: 'flex', gap: 14, fontSize: 28, fontWeight: 640}}><Icon n={n} size={34} color={C.aqua} />{['Bills', 'Bank statements', 'Health log'][i]}</Glass></At>; })}</Stage></>}
      {t > two - 0.1 && t < three + 0.1 && <Stage cam={cam}>
        {([[<Money key="a" title="Due in 7 days" icon="bill" big="HK$438" sub="Harbour Power, Thu 7 Jan" />, 90, -140], [<Money key="b" title="Charged twice?" icon="copy" big="HK$168 × 2" sub="Corner Bookshop, 20 and 21 Dec" mark={C.amber} />, 590, -140],
          [<Money key="c" title="Card" icon="lock" big={<span style={{...mono(mask < 0.5 ? 33 : 48, C.light, 700), display: 'block', height: 60, lineHeight: '60px', whiteSpace: 'nowrap'}}>{mask < 0.5 ? '5555 0000 0000 ' : '**** '}1234</span>} sub="masked before it is stored" />, 90, 150], [<Money key="d" title="Health log" icon="heart" big="6 h 20 min" sub="sleep, kept off Discord" />, 590, 150]] as [ReactNode, number, number][]).map(([el, x, y], i) => { const a = two + 0.05 + i * 0.3, s = sp(t, a, 'hudPop'); return <At key={i} x={x} y={y + 30} z={(1 - s) * -400} s={mix(0.85, 1, s)} ry={-4} o={show(a, three)}>{el}</At>; })}</Stage>}

      {t > three - 0.1 && t < five + 0.15 && <Stage cam={cam}>
        {t < four + 0.25 && <At x={330} y={mix(520, 60, sp(t, three))} z={40} o={show(three, four + 0.1)} s={1 - 0.15 * split}><Paper w={440}>{ROWS.map(([l]) => <div key={l} style={{marginTop: 22}}><div style={{fontSize: 25, fontWeight: 620}}>{l}</div><div style={{height: 52, border: '2px solid #c8d3de', borderRadius: 9, marginTop: 7}} /></div>)}<div style={{height: 20}} /></Paper></At>}
        {t > four - 0.15 && <>
          <At x={330} y={mix(60, -130, split)} o={show(four - 0.05, five + 0.1)}><div style={{width: 1180, height: 210, borderRadius: 24, border: `2px solid ${C.aqua}`, background: 'rgba(14,116,128,.3)', boxSizing: 'border-box'}} /></At>
          <At x={330} y={mix(60, 180, split)} o={show(four - 0.05, five + 0.1)}><div style={{width: 1180, height: 210, borderRadius: 24, border: `2px solid ${C.amber}`, background: 'rgba(242,169,59,.12)', boxSizing: 'border-box'}} /></At>
          {ROWS.map(([l, v], i) => { const k = ease(t, four + 0.35 + i * 0.25, four + 1.5 + i * 0.25); return <div key={l}>
            <At x={mix(-120, 480, k)} y={-172 + i * 84} z={20} o={show(four + 0.1, five)}><div style={{background: '#fff', color: C.ink, fontFamily: DISPLAY, fontSize: 30, fontWeight: 660, padding: '12px 26px', borderRadius: 12}}>{l}</div></At>
            <At x={mix(-60, 470, ease(t, four + 1.7 + i * 0.25, four + 2.9 + i * 0.25))} y={138 + i * 84} z={20} o={show(four + 0.3, five)}><div style={{...mono(28, C.amber, 700), padding: '11px 24px', borderRadius: 12, background: 'rgba(11,23,48,.9)', border: `2px solid ${C.amber}`}}>{v}</div></At></div>; })}
          <At x={740} y={-130} z={40} o={show(four + 0.2, five)}><Glass edge={C.aqua} style={{width: 250, padding: '24px 20px', textAlign: 'center', fontSize: 30, fontWeight: 680}}><div style={{display: 'grid', placeItems: 'center', marginBottom: 8}}><Icon n="chat" size={46} color={C.aqua} /></div>Local AI</Glass></At>
          <At x={740} y={180} z={40} o={show(four + 0.4, five)}><Glass edge={C.amber} style={{width: 250, padding: '24px 20px', textAlign: 'center', fontSize: 30, fontWeight: 680}}><div style={{display: 'grid', placeItems: 'center', marginBottom: 8}}><Icon n="lock" size={46} color={C.amber} /></div>Vault only</Glass></At>
          <At x={330} y={-262} o={show(four + 0.3, five)}><div style={{...mono(25, C.aqua, 700)}}>field labels</div></At><At x={330} y={312} o={show(four + 0.5, five)}><div style={{...mono(25, C.amber, 700)}}>your real values (made-up here)</div></At></>}
      </Stage>}

      {t > five - 0.15 && t < six + 0.1 && <Stage cam={cam}>
        <At x={mix(PX, 60, ease(t, merge, merge + 0.5))} y={20} s={K * mix(1, 0.72, ease(t, merge, merge + 0.5))} o={show(five - 0.05, six)}><Screen src="form.png" dim={0.4 * ease(t, merge, merge + 0.4)}>
          <Mark box={fb.values} at={five + 0.25} to={fill} color={C.amber} /><Mark box={fb.fill} at={fill - 0.45} to={merge} color={C.teal} />
          <Cursor stops={[{at: five + 0.1, x: 900, y: 640}, {at: fill, x: fb.fill[0] + 60, y: fb.fill[1] + 26, click: true}]} size={38} /></Screen></At>
        {t > merge && <At x={606} y={30} z={60} s={mix(0.5, 1, sp(t, merge, 'hudPop'))} o={show(merge, six)}><Paper w={420} title="form_FILLED.pdf" glow>{ROWS.map(([l, v]) => <div key={l} style={{marginTop: 20}}><div style={{fontSize: 23, color: '#5d6f8a'}}>{l}</div><div style={{fontSize: 30, fontWeight: 650, borderBottom: '2px solid #c8d3de', paddingBottom: 6}}>{v}</div></div>)}<div style={{marginTop: 22, fontSize: 23, color: C.teal, fontWeight: 640}}>Original untouched. Not submitted.</div></Paper></At>}
      </Stage>}

      {t > six - 0.1 && <Stage cam={cam}>
        {t < sev + 0.1 && <At x={-150} y={110} z={60} s={mix(0.8, 1, sp(t, six, 'hudPop'))} o={show(six, paste + 1)}><div style={{display: 'flex', gap: 24}}><Keycap label="Ctrl" size={150} wide={1.35} press={vis(t, paste - 0.3, paste + 0.15, 0.08, 0.1)} /><Keycap label="V" size={150} press={vis(t, paste - 0.1, paste + 0.1, 0.07, 0.1)} /></div></At>}
        {t > paste - 0.05 && <At x={330 + jit} y={mix(-500, 40, sp(t, paste)) - 175 * ease(t, sev + 0.05, sev + 0.45)} s={1 - 0.12 * ease(t, sev + 0.05, sev + 0.45)} z={40} rz={mix(-7, -2, sp(t, paste))} o={show(paste, len)}>
          <div style={{width: 520, background: '#e9eef3', borderRadius: 22, padding: 30, boxSizing: 'border-box', position: 'relative', overflow: 'hidden', fontFamily: DISPLAY, color: C.ink, boxShadow: '0 40px 90px rgba(2,8,22,.6)'}}>
            <div style={{fontSize: 23, color: '#5d6f8a', fontWeight: 600}}>Screenshot · unknown number</div>
            <div style={{background: '#fff', borderRadius: '22px 22px 22px 6px', padding: '20px 24px', fontSize: 28, lineHeight: 1.4, marginTop: 14}}>Post Office: your parcel is held. Open the receipt and pay HK$12.60 within 24 hours.</div>
            <div style={{background: '#fff', borderRadius: 16, padding: '18px 22px', marginTop: 14, display: 'flex', gap: 16, alignItems: 'center', fontSize: 29, fontWeight: 660, border: t > sev ? `4px solid ${C.crimson}` : '4px solid #fff'}}><Icon n="file" size={40} color={t > sev ? C.crimson : C.slate} />receipt.pdf<span style={{background: t > sev ? C.crimson : undefined, color: t > sev ? '#fff' : undefined, marginLeft: -14, padding: '0 6px', borderRadius: 6}}>.bat</span></div>
            {(() => { const lap = Math.floor((t - paste - 0.5) / 1.35), k = lap > 2 ? 0 : ease(t, paste + 0.5 + lap * 1.35, paste + 1.7 + lap * 1.35, Easing.inOut(Easing.quad)); return t < sev && k > 0 && k < 1 ? <div style={{position: 'absolute', left: 0, right: 0, top: `${k * 100}%`, height: 5, background: C.teal, boxShadow: '0 0 30px 10px rgba(14,116,128,.6)'}} /> : null; })()}
          </div></At>}
        {t > sev && <At x={330} y={285} z={60} s={mix(1.2, 1, sp(t, sev + 0.25, 'impactLock'))} o={vis(t, sev + 0.2)}><Crop src="scam.png" box={[264, 525, 1121, 175]} s={0.98} style={{boxShadow: `0 40px 90px rgba(2,8,22,.6), 0 0 0 5px ${C.crimson}, 0 0 70px rgba(184,58,52,.55)`}} /></At>}
      </Stage>}
      <Headline w={500} lines={[{at: 0.3, to: two - 0.1, h: 'One locked place for private numbers.', tech: 'Encrypted vault, its own file'}, {at: two, to: three - 0.1, h: 'It watches. It never pays.', tech: 'Read-only finance'},
        {at: three, to: four - 0.1, h: 'Forms, without exposure.'}, {at: four, to: five - 0.12, h: 'The AI sees labels only.', tech: 'Never your HKID, passport or bank details'}, {at: five, to: six - 0.12, h: 'You approve. Code fills a copy.', tech: 'Masked T2 card'},
        {at: six, to: sev - 0.05, h: 'Suspicious? Paste it.', tech: 'Screenshot read in memory, on this PC'}, {at: sev, h: 'Caught: a disguised .bat file.', tech: 'Zero cloud calls'}]} />
      <Pop at={sevB} x={96} b={232}><Glass style={{padding: '20px 26px', display: 'flex', gap: 20, alignItems: 'center'}}><span style={{fontSize: 54, fontWeight: 740, letterSpacing: '-.04em'}}>158/158</span><div><div style={{fontSize: 25, fontWeight: 620, marginBottom: 7}}>scam messages warned</div><Tag kind="Simulated" /></div></Glass></Pop>
      <Pop at={sevB + 1} x={96} b={110}><Glass style={{padding: '20px 26px', display: 'flex', gap: 20, alignItems: 'center'}}><span style={{fontSize: 54, fontWeight: 740, letterSpacing: '-.04em'}}>27/30</span><div><div style={{fontSize: 25, fontWeight: 620, marginBottom: 7}}>false warnings cleared</div><Tag kind="Real" /></div></Glass></Pop>
      <Veil o={dark} color={C.navy} />

      <Sfx n="hum" at={0.1} v={0.3} /><Sfx n="lock" at={two - 0.5} v={0.5} />{[0, 1, 2, 3].map((i) => <Sfx key={i} n="tick" at={two + 0.05 + i * 0.3} v={0.42} rate={1 + i * 0.06} />)}<Sfx n="snap" at={four - 0.05} v={0.5} /><Sfx n="data" at={four + 0.4} v={0.3} />
      <Sfx n="click" at={fill} v={0.6} /><Sfx n="chime" at={merge} v={0.4} /><Sfx n="keycap" at={paste - 0.25} v={0.55} /><Sfx n="keycap" at={paste - 0.05} v={0.6} rate={1.1} /><Sfx n="scan" at={paste + 0.5} v={0.35} /><Sfx n="alert" at={sev + 0.25} v={0.5} /><Sfx n="pop" at={sevB} v={0.35} /><Sfx n="pop" at={sevB + 1} v={0.35} /><Sfx n="bass" at={len - 0.5} v={0.5} />
    </Shell>
  );
};
