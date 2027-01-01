import {Easing} from 'remotion';
import {C, DISPLAY} from '../theme';
import {At, Backdrop, Props3D, Sfx, Shell, Stage, camAt, ease, mix, mono, sp, useClock, vis} from '../lib/core';
import {Bars, Caret, Cursor, Dot, Glass, Headline, Icon, Keycap, Pill, Pop, Recreated, Win, typed} from '../lib/ui';
import {Key3D, Ring} from '../lib/props';

const ESSAY = 'Hong Kong students juggle five apps before breakfast. This essay argues that a private assistant, one that reads but never sends on its own, gives that time back without asking for trust it has not earned.';
const SAID = 'write a shopping list in Notepad: milk, eggs, rice and green tea';
const LIST = ['Shopping list', '', '- milk', '- eggs', '- rice', '- green tea'].join('\n');

export const Scene4 = () => {
  const {t, c, len} = useClock();
  const two = c['2'], three = c['3'], four = c['4'], five = c['5'], six = c['6'];
  const LX = -448, RX = 448, Y = 34;
  const cam = camAt(t, [
    {at: 0, z: 0.9, ry: 0}, {at: 0.1, z: 0.96}, {at: two, z: 1, y: 20}, {at: three, z: 1.05, x: 40, y: 24, ry: -3}, {at: four + 0.2, z: 1.0, x: 0, ry: 0}, {at: five, z: 0.99, x: 0, ry: 2}, {at: six - 0.1, z: 0.94, x: 0, y: 40, ry: 0},
  ]);
  const hold = vis(t, c['1'] + 1.9, two + 2.7, 0.2, 0.3), talk = t > c['1'] + 2 && t < two + 2.4 ? 0.75 + 0.25 * Math.sin(t * 5) : 0.12;
  const scan = ease(t, three + 0.25, three + 1.5, Easing.inOut(Easing.quad)), boxA = three + 0.7, boxB = three + 1.15;
  const put = ease(t, three + 1.7, four + 2.6, Easing.linear), esc1 = six + 0.55, esc2 = esc1 + 0.26;
  const press = Math.max(...[esc1, esc2].map((k) => Math.max(0, 1 - Math.abs(t - k - 0.05) / 0.11)));
  const stop = sp(t, esc2 + 0.08, 'impactLock'), typing = ease(t, 0.5, five + 0.6, Easing.linear), mask = sp(t, five + 0.7, 'impactLock');
  const front = t < six;
  return (
    <Shell enter="whipX" leave="whipX">
      <Backdrop cam={cam} dark={1 - 0.35 * ease(t, six - 0.1, six + 0.3)} />
      <Stage cam={cam}>
        <At x={LX} y={Y} ry={9} o={1 - 0.72 * ease(t, six - 0.1, six + 0.25)}>
          <Win title="Essay.docx" w={800} h={570} active={front} body={{padding: '34px 46px', fontSize: 30, lineHeight: 1.55, color: '#22324d'}}>{typed(ESSAY, typing)}<Caret />
            <div style={{position: 'absolute', right: 20, bottom: 74, display: 'flex', gap: 10, alignItems: 'center', background: '#e6f3f2', color: C.teal, fontWeight: 650, fontSize: 22, padding: '8px 16px', borderRadius: 10}}><Dot color={C.teal} pulse={t} />You are typing here</div></Win></At>
        {t < five + 0.35 && <At x={RX} y={Y} z={-30} ry={-9} o={1 - ease(t, five + 0.05, five + 0.35)}>
          <Win title="Untitled - Notepad" w={800} h={570} body={{padding: '30px 40px', whiteSpace: 'pre-wrap', fontSize: 32, lineHeight: 1.5, color: C.ink}}>{typed(LIST, put)}{put > 0 && put < 1 && <Caret />}
            {t > three && <div style={{position: 'absolute', inset: 0, overflow: 'hidden'}}>
              {scan > 0 && scan < 1 && <div style={{position: 'absolute', left: 0, right: 0, top: `${scan * 100}%`, height: 5, background: C.teal, boxShadow: `0 0 26px 8px rgba(14,116,128,.55), 0 -90px 90px 0 rgba(14,116,128,.14)`}} />}
              <div style={{position: 'absolute', inset: 12, border: `3px solid ${C.teal}`, borderRadius: 10, opacity: vis(t, boxB, four + 3.4), background: 'rgba(14,116,128,.05)'}}><span style={{...mono(21, '#fff', 700), position: 'absolute', right: -3, bottom: -3, background: C.teal, padding: '6px 14px', borderRadius: '8px 0 6px 0'}}>Edit: Text editor</span></div></div>}</Win>
          {t > boxA && <div style={{position: 'absolute', inset: -12, border: `3px solid ${C.aqua}`, borderRadius: 22, opacity: vis(t, boxA, four + 3.4)}}><span style={{...mono(21, C.navy, 700), position: 'absolute', left: 250, top: 14, background: C.aqua, padding: '5px 13px', borderRadius: 7}}>Window: Notepad</span></div>}
          {t < three && <div style={{position: 'absolute', right: 20, bottom: 74, background: '#eef1f4', color: '#66758b', fontWeight: 620, fontFamily: DISPLAY, fontSize: 22, padding: '8px 16px', borderRadius: 10}}>In the background</div>}
        </At>}
        {t > five - 0.05 && t < six + 0.3 && <At x={RX} y={Y} z={-30} ry={-9} o={vis(t, five + 0.1, six + 0.25)}>
          <Win title="Sign in" w={800} h={570} body={{padding: '52px 90px', fontSize: 26, color: '#44546d'}}>
            <div style={{fontWeight: 620}}>User name</div><div style={{height: 66, border: '2px solid #c8d3de', borderRadius: 10, marginTop: 10, display: 'flex', alignItems: 'center', padding: '0 20px', color: C.ink, fontSize: 28}}>student@example.com</div>
            <div style={{fontWeight: 620, marginTop: 34}}>Password</div><div style={{height: 66, border: '2px solid #c8d3de', borderRadius: 10, marginTop: 10, display: 'flex', alignItems: 'center', padding: '0 20px', fontSize: 34, letterSpacing: 6, position: 'relative'}}>••••••••••
              {t > five + 0.68 && <div style={{position: 'absolute', inset: -5, background: '#000', borderRadius: 10, transform: `scaleX(${mask})`, transformOrigin: '0 50%', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 12, color: '#fff', letterSpacing: 0, fontFamily: DISPLAY, fontSize: 24, fontWeight: 650}}>{mask > 0.9 && <><Icon n="lock" size={26} />blacked out in memory</>}</div>}</div>
            <div style={{marginTop: 38, ...mono(21, '#7b8aa2')}}>what the vision model gets to see</div></Win></At>}
      </Stage>
      {t > six - 0.2 && <Props3D cam={{x: 0, y: 0, z: 1, rx: 0, ry: 0, rz: 0}}>
        {[esc1, esc2].map((k, i) => { const q = ease(t, k + 0.04, k + 0.95, Easing.out(Easing.cubic)); return q > 0 && q < 1 ? <Ring key={i} r={130 + q * 900} tube={9 * (1 - q) + 1} y={-90} rx={-1.02} o={1 - q} /> : null; })}
        <group scale={Math.max(0.001, sp(t, six + 0.1, 'hudPop'))} position={[0, -70, 0]}><Key3D tex="Esc" w={300} rx={-0.86} press={press} z={120} /></group>
      </Props3D>}

      <Headline w={1728} align="center" y={64} size={58} lines={[
        {at: 0.2, to: two - 0.08, h: 'Hold one key. Keep typing.'},
        {at: two, to: three - 0.08, h: 'Speech stays on your PC.', tech: 'Qwen3-ASR 0.6B on the CPU · audio never saved'},
        {at: three, to: four - 0.05, h: 'It reads the controls, not pictures.', tech: 'Windows UI Automation tree'},
        {at: four, to: five - 0.08, h: 'Your cursor stays yours.'},
        {at: five, to: six - 0.08, h: 'Passwords are blacked out first.', tech: 'Terminals and money apps are blocked'},
        {at: six, h: 'Esc twice stops everything.', tech: 'It also pauses when you touch the mouse or keyboard'},
      ]} />
      {hold > 0 && <div style={{position: 'absolute', left: 0, right: 0, bottom: 136, display: 'grid', placeItems: 'center', opacity: hold, transform: `translateY(${(1 - sp(t, c['1'] + 1.9, 'hudPop')) * 90}px)`}}>
        <Glass edge={C.aqua} glow="rgba(14,116,128,.6)" style={{padding: '20px 30px', display: 'flex', gap: 28, alignItems: 'center', borderRadius: 28}}>
          <Keycap label="Right Ctrl" size={76} wide={2} press={t < two + 2.3 ? 1 : 0} /><Bars level={talk} h={74} />
          <div style={{width: 560, fontSize: 29, fontWeight: 600, lineHeight: 1.25}}>{t < two + 0.05 ? <span style={{color: C.dim}}>Listening…</span> : <>“{typed(SAID, ease(t, two - 0.1, two + 1.9, Easing.linear))}”</>}</div></Glass></div>}
      <Pop at={c['4b'] - 0.05} to={five - 0.1} x={640} b={108}><Glass style={{padding: '22px 30px', display: 'flex', alignItems: 'center', gap: 26}}><div style={{fontSize: 74, fontWeight: 740, letterSpacing: '-.04em', color: C.aqua, lineHeight: 1}}>0</div><div><div style={{fontSize: 29, fontWeight: 650}}>focus jumps in 2,834 checks</div><div style={{...mono(21, C.amber, 700), marginTop: 4}}>[Simulated] test windows</div></div></Glass></Pop>
      {t > esc2 && <div style={{position: 'absolute', left: 0, right: 0, bottom: 150, display: 'grid', placeItems: 'center'}}><div style={{background: C.crimson, color: '#fff', fontFamily: DISPLAY, fontWeight: 720, fontSize: 46, padding: '14px 34px', borderRadius: 16, transform: `scale(${mix(1.3, 1, stop)})`, opacity: Math.min(1, stop * 2)}}>Stopped. Keys released.</div></div>}
      <Recreated to={len} text="Animated recreation (Windows only)" />

      <Sfx n="type" at={0.5} v={0.22} /><Sfx n="chime" at={c['1'] + 1.9} v={0.35} /><Sfx n="scan" at={three + 0.25} v={0.4} /><Sfx n="tick" at={boxA} v={0.35} /><Sfx n="tick" at={boxB} v={0.35} rate={1.2} /><Sfx n="type" at={three + 1.7} v={0.3} /><Sfx n="type" at={four + 0.9} v={0.28} />
      <Sfx n="pop" at={c['4b'] - 0.05} v={0.35} /><Sfx n="lock" at={five + 0.7} v={0.5} /><Sfx n="keycap" at={esc1} v={0.7} /><Sfx n="keycap" at={esc2} v={0.8} rate={0.94} /><Sfx n="thump" at={esc2 + 0.06} v={0.4} /><Sfx n="whip" at={len - 0.28} v={0.5} />
    </Shell>
  );
};
