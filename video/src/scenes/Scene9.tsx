import {Easing} from 'remotion';
import {C, DISPLAY, FACT} from '../theme';
import {At, Backdrop, Sfx, Shell, Stage, camAt, ease, mix, mono, sp, useClock, vis} from '../lib/core';
import {Glass, Headline, Icon, Pill, Pop, Tag, Veil} from '../lib/ui';

const MODES: [string, string, string[]][] = [['Student', 'cap', ['Deadlines and courses', 'Study plan', 'Lecture notes']], ['Working', 'work', ['Meetings and mail', 'Bills and renewals', 'Study tools, if you want']], ['Parent and family', 'home', ['School notices', 'Appointments', 'Parcels and bills']], ['Retired', 'leaf', ['Clinic visits', 'Scam warnings', 'No school pages']]];
type Row = [string, string, 'Real' | 'Simulated'];
const GOOD: Row[] = [['31 / 31', 'dates in everyday mail', 'Simulated'], ['100 to 105 / 111', 'jobs on practice school sites', 'Simulated'], ['0', 'unsafe computer-use steps', 'Simulated'], ['10 / 10', 'sends, Gemini and Muse each', 'Real']];
const HARD: Row[] = [[FACT.realMail, 'deadline score on real school mail', 'Real'], ['6 / 16', 'goal-only tasks it was never tuned on', 'Simulated']];

const Card = ({title, rows, color, at}: {title: string; rows: Row[]; color: string; at: number}) => {
  const {t} = useClock();
  return <Glass edge={color} glow={`color-mix(in srgb, ${color} 30%, transparent)`} style={{width: 830, height: 610, padding: '38px 46px', display: 'flex', flexDirection: 'column'}}>
    <div style={{fontSize: 38, fontWeight: 700, letterSpacing: '-.025em', color, marginBottom: 14}}>{title}</div>
    {rows.map(([n, l, k], i) => { const s = sp(t, at + 0.15 + i * 0.16); return <div key={l} style={{display: 'flex', alignItems: 'center', gap: 22, padding: '17px 0', borderTop: `1.5px solid ${C.line}`, opacity: s, transform: `translateX(${(1 - s) * 40}px)`}}><div style={{flex: 1}}><div style={{fontSize: 50, fontWeight: 740, letterSpacing: '-.04em', lineHeight: 1.05}}>{n}</div><div style={{fontSize: 26, color: C.dim, marginTop: 3}}>{l}</div></div><Tag kind={k} size={21} /></div>; })}
    {rows.length < 3 && <div style={{borderTop: `1.5px solid ${C.line}`, padding: '24px 0', display: 'flex', gap: 20, alignItems: 'center', opacity: sp(t, at + 0.55)}}><Icon n="user" size={46} color={color} /><div style={{fontSize: 31, fontWeight: 640, lineHeight: 1.25}}>Next: a trial with 5 to 10 people</div></div>}
  </Glass>;
};

export const Scene9 = () => {
  const {t, c, len} = useClock();
  const at = [c['1a'], c['1b'], c['1c'], c['1d']], strip = c['1e'], two = c['2'], demo = c['2b'], three = c['3'], tag = c['3b'];
  const fold = ease(t, two - 0.25, two + 0.15, Easing.in(Easing.quad)), join = ease(t, three - 0.55, three - 0.02, Easing.in(Easing.cubic));
  const cam = camAt(t, [{at: 0, z: 0.94, y: 60, ry: -3}, {at: 0.1, z: 1, y: 0, ry: -1}, {at: strip, z: 0.98, ry: 1.5}, {at: two, z: 1, ry: 0}, {at: three, z: 1}]);
  const bloom = Math.max(0, 1 - Math.abs(t - three - 0.02) / 0.42), reveal = sp(t, three), dolly = 1 + 0.02 * ease(t, three, len, Easing.linear);
  const credits = tag + 1.9, fade = ease(t, len - 1.1, len - 0.12);
  const strips = ['Tauri v2 desktop app', 'Nanbeige 4.3 3B', '8 GB GPU', '$0 API fees', `${FACT.tests} tests passing`];
  return (
    <Shell enter="whipX" leave="cut">
      <Backdrop cam={cam} dark={mix(1, 0.8, ease(t, three, three + 1))} />
      <Stage cam={cam}>
        {t < two + 0.2 && MODES.map(([n, ic, l], i) => { const s = sp(t, at[i] - 0.06, 'hudPop'); return <At key={n} x={-651 + i * 434} y={mix(120, 40, s)} z={(1 - s) * -300} ry={fold * (i < 2 ? 70 : -70)} s={mix(0.85, 1, s) * (1 - 0.2 * fold)} o={Math.max(0.28 * ease(t, 0.35 + i * 0.1, 0.7 + i * 0.1), Math.min(1, s * 1.6)) * (1 - fold)}>
          <Glass edge={t > at[i] && t < (at[i + 1] ?? strip) ? C.aqua : C.line} glow={t > at[i] && t < (at[i + 1] ?? strip) ? 'rgba(143,214,211,.5)' : undefined} style={{width: 400, height: 430, padding: '36px 36px'}}>
            <div style={{width: 92, height: 92, borderRadius: 26, background: 'linear-gradient(160deg,#128a97,#0b4f5a)', display: 'grid', placeItems: 'center'}}><Icon n={ic} size={52} /></div>
            <div style={{fontSize: 41, fontWeight: 700, letterSpacing: '-.03em', marginTop: 26, whiteSpace: 'nowrap'}}>{n}</div>
            <div style={{marginTop: 14, fontSize: 27, lineHeight: 1.62, color: '#c9d8ee'}}>{l.map((q) => <div key={q} style={{whiteSpace: 'nowrap'}}>{q}</div>)}</div></Glass></At>; })}
        {t > two - 0.1 && t < three + 0.05 && <>
          <At x={mix(-440, 0, join)} y={60} s={mix(0.86, 1, sp(t, two)) * (1 - 0.75 * join)} ry={mix(-30, 0, sp(t, two))} o={vis(t, two - 0.05) * (1 - ease(t, three - 0.12, three))}><Card title="What works today" rows={GOOD} color={C.aqua} at={two} /></At>
          <At x={mix(440, 0, join)} y={60} s={mix(0.86, 1, sp(t, two + 0.12)) * (1 - 0.75 * join)} ry={mix(30, 0, sp(t, two + 0.12))} o={vis(t, two + 0.05) * (1 - ease(t, three - 0.12, three))}><Card title="What is still hard" rows={HARD} color={C.amber} at={two + 0.2} /></At></>}
      </Stage>
      <Headline w={1500} lines={[{at: 0.3, to: two - 0.15, h: 'One app. It fits who you are.', tech: 'Tell it “I am retired now” and the words and pages change'}, {at: two, to: three - 0.4, h: 'We show both sides.'}]} />
      <div style={{position: 'absolute', left: 96, bottom: 142, display: 'flex', gap: 22}}>{strips.map((q, i) => { const k = strip + 0.05 + [0.02, 0.12, 0.24, 0.42, 0.6][i] * (two - strip), s = sp(t, k, 'hudPop'); return <div key={q} style={{opacity: vis(t, k, two - 0.1, 0.12), transform: `translateY(${(1 - s) * 22}px) scale(${mix(0.9, 1, s)})`}}><Pill solid={i === 4} size={27}>{q}</Pill></div>; })}</div>
      <Pop at={demo} to={three - 0.4} r={96} y={92}><Pill solid size={29}><Icon n="globe" size={34} w={2.2} />Live browser demo: gwongy.github.io/Deskside</Pill></Pop>

      {bloom > 0 && <div style={{position: 'absolute', inset: 0, background: `radial-gradient(circle at 50% 47%, rgba(220,255,252,${bloom}), rgba(143,214,211,${bloom * 0.65}) 26%, rgba(143,214,211,0) 62%)`}} />}
      {t > three - 0.02 && <div style={{position: 'absolute', inset: 0, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', transform: `scale(${dolly})`, fontFamily: DISPLAY, color: C.light, paddingBottom: 60, boxSizing: 'border-box'}}>
        <div style={{fontSize: 236, fontWeight: 760, letterSpacing: '-.058em', lineHeight: 1.1, padding: '0 40px', clipPath: `inset(-10% ${(1 - Math.min(1, reveal)) * 50}% -10% ${(1 - Math.min(1, reveal)) * 50}%)`}}>Deskside</div>
        <div style={{height: 5, borderRadius: 4, background: C.aqua, width: 760 * ease(t, three + 0.35, three + 1.0), marginTop: 14}} />
        <div style={{fontSize: 54, fontWeight: 600, letterSpacing: '-.022em', marginTop: 34, opacity: ease(t, tag - 0.05, tag + 0.25), transform: `translateY(${(1 - sp(t, tag - 0.05)) * 18}px)`}}>Private, useful, and polite enough to ask.</div>
        <div style={{marginTop: 78, textAlign: 'center', height: 130}}>
          {[['Bosco Leung · Year 1, PolyU · OC-SS-1022', 32, C.light], ['Hong Kong AI Agent Challenge · 智賦香江 AI 智能體應用大賽', 28, C.dim], ['All personal data shown is simulated.', 28, C.aqua]].map(([s, z, col], i) => { const k = sp(t, credits + i * 0.14); return <div key={i} style={{fontSize: z as number, fontWeight: 600, color: col as string, lineHeight: 1.62, opacity: k, transform: `translateY(${(1 - k) * 16}px)`}}>{s}</div>; })}</div></div>}
      <Veil o={fade} color={C.navy} />

      {at.map((k, i) => <Sfx key={i} n="marimba" at={Math.max(0, k - 0.05)} v={0.5} rate={[1, 1.122, 1.26, 1.498][i]} />)}<Sfx n="shimmer" at={strip} v={0.3} /><Sfx n="whoosh" at={two - 0.25} v={0.35} /><Sfx n="bloom" at={two} v={0.3} /><Sfx n="pop" at={demo} v={0.45} /><Sfx n="riser" at={Math.max(0, three - 1)} v={0.25} /><Sfx n="final" at={three - 0.02} v={0.75} />
    </Shell>
  );
};
