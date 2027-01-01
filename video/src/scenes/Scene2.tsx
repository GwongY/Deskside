import {Easing} from 'remotion';
import {C, DISPLAY} from '../theme';
import {At, Backdrop, Sfx, Shell, Stage, camAt, ease, mix, mono, sp, useClock, vis} from '../lib/core';
import {Box, Crop, Cursor, Glass, Headline, Icon, Mark, Pill, Pop, Recreated, SH, SW, Screen, SpedUp, Sweep} from '../lib/ui';
import {Clip, rateOf} from '../lib/clip';
import clips from '../clips.json';
import boxes from '../boxes.json';

const STEPS: [string, string][] = [['Instruction', 'EN or 粵語 · auto-threaded'], ['Strict intent schema', 'one validated JSON intent'], ['Read-only tool calls', 'Inbox · Calendar · Notes'], ['Verified answer', 'streamed over AG-UI']];

const INTENT = '{"intent": "read_deadlines", "window_days": 14}';
const TOOLS: ['lock' | 'mail', string, string][] = [['lock', 'Read saved deadlines', 'T0 · read-only · on this PC'], ['mail', 'Attach each source sentence', '7 items, 7 quotes']];

export const Scene2 = () => {
  const {t, c, len} = useClock(), m = clips.clip_chat.marks;
  const four = c['4'], five = c['5'], six = c['6'], seven = c['7'], on = [c['1'], c['2'], c['2b'], c['3']];
  const q = boxes.source.quote as Box, item = boxes.home_en.item as Box, click = four + 1.15, swap = click + 0.12;
  const K = 0.77, PX = 330;                        // size and place of the app plane on the stage
  const at = (b: Box): [number, number] => [PX + (b[0] + b[2] / 2 - SW / 2) * K, (b[1] + b[3] / 2 - SH / 2) * K];
  const [qx, qy] = at(q);
  const answer = Math.max(on[3] - 0.2, on[0] + 3), typedEnd = Math.min(on[1] + 0.3, on[0] + (m.send - m.type) + 0.9);
  const cam = camAt(t, [
    {at: 0, z: 1.5, x: 120, ry: 3}, {at: 0.05, z: 1, x: 0, ry: -3}, {at: on[1], z: 1.04, x: 30}, {at: answer + 0.3, z: 1.14, x: 110, ry: -5, y: -10},
    {at: four - 0.1, z: 1, x: 0, y: 0, ry: -3}, {at: c['4b'] - 0.25, z: 1.5, x: qx - 190, y: qy - 30, ry: 1.5}, {at: five - 0.15, z: 1, x: 0, y: 0, ry: 0}, {at: c['5b'], x: 60, ry: 3}, {at: six - 0.1, x: 0, ry: -2}, {at: seven - 0.15, z: 1, ry: 0},
  ]);
  const swipe = ease(t, seven + 1.15, seven + 2.1, Easing.inOut(Easing.cubic)), edge = mix(-12, 124, swipe);
  const show = (a: number, b: number) => vis(t, a, b, 0.3, 0.25);
  const rate = rateOf('clip_chat', typedEnd, answer, m.send, m.answer);
  const inClip = t > typedEnd && t < answer;
  return (
    <Shell enter="dive" leave="whipX">
      <Backdrop cam={cam} dark={1 - 0.15 * show(0, four)} />
      <Stage cam={cam}>
        {t < four && <At x={520} y={-90} z={-420} ry={-10} o={0.55 * show(-1, four)}><Screen src="graph.png" /></At>}
        {t < four + 0.1 && <At x={PX + 10} y={mix(700, 30, sp(t, 0.15))} s={K} o={1 - ease(t, four - 0.25, four)} ry={-3}>
          <Screen src="chat_empty.png">
            {/* typing in real time, then the wait and the answer, sped up and labelled */}
            {t < typedEnd ? <Clip src="clip_chat" at={on[0]} until={typedEnd} from={m.type - 0.1} to={m.send} /> : t < answer ? <Clip src="clip_chat" at={typedEnd} until={answer} from={m.send} to={m.answer} /> : <Clip src="clip_chat" at={answer} until={answer + 2.5} from={m.answer} />}
            {/* what happened during this wait: the intent and the one read-only tool this question really used */}
            {t > on[1] - 0.1 && t < answer + 0.3 && <div style={{position: 'absolute', left: 300, top: 130, width: 1030, display: 'grid', gap: 22, opacity: 1 - ease(t, answer - 0.1, answer + 0.15), fontFamily: DISPLAY}}>
              <Glass edge={C.aqua} style={{padding: '24px 32px', opacity: ease(t, on[1], on[1] + 0.25), transform: `translateY(${(1 - sp(t, on[1], 'hudPop')) * 40}px)`}}>
                <div style={mono(23, C.aqua)}>validated intent</div>
                <div style={{...mono(33, '#fff', 600), marginTop: 10, whiteSpace: 'pre'}}>{INTENT.slice(0, Math.round(INTENT.length * ease(t, on[1] + 0.25, on[2] - 0.6, Easing.linear)))}<span style={{opacity: t < on[2] - 0.5 ? 1 : 0}}>▍</span></div>
              </Glass>
              {TOOLS.map(([ic, h, s], i) => { const a = on[2] + 0.1 + i * 0.75, ok = sp(t, a + 0.55, 'hudPop'); return (
                <Glass key={h} style={{padding: '20px 32px', display: 'flex', gap: 24, alignItems: 'center', opacity: ease(t, a, a + 0.25), transform: `translateY(${(1 - sp(t, a, 'hudPop')) * 40}px)`}}>
                  <Icon n={ic} size={40} color={C.aqua} /><div style={{flex: 1}}><div style={{fontSize: 32, fontWeight: 650, color: '#fff'}}>{h}</div><div style={{...mono(23, C.dim), marginTop: 3}}>{s}</div></div>
                  <div style={{transform: `scale(${ok})`}}><Icon n="check" size={40} w={3} color={C.aqua} /></div>
                </Glass>); })}
            </div>}
            {inClip && <div style={{position: 'absolute', right: 30, top: 30, transform: 'scale(1.3)', transformOrigin: '100% 0'}}><SpedUp rate={rate} r={0} y={0} /></div>}
          </Screen></At>}

        {t > four - 0.2 && t < five + 0.1 && <At x={PX} y={10} s={K} o={show(four - 0.15, five + 0.05)}>
          <Screen src={t < swap ? 'home_en.png' : 'source.png'}>
            {t < swap && <Mark box={item} at={four + 0.35} color={C.teal} />}
            {t > swap && <><Sweep box={q} at={c['4b']} dur={0.9} /><Mark box={q} at={c['4b'] + 0.9} color={C.teal} pad={5} r={8} /></>}
            <Cursor stops={[{at: four + 0.05, x: 980, y: 640}, {at: click, x: item[0] + item[2] * 0.6, y: item[1] + item[3] * 0.6, click: true}, {at: c['4b'] - 0.05, x: q[0] + 20, y: q[1] + q[3] + 6}, {at: c['4b'] + 0.9, x: q[0] + q[2] + 6, y: q[1] + q[3] + 6}]} size={38} />
          </Screen></At>}

        {t > five - 0.2 && t < six + 0.1 && <>
          <At x={mix(300, -40, ease(t, c['5b'] - 0.1, c['5b'] + 0.4))} y={60} z={mix(0, -160, ease(t, c['5b'], c['5b'] + 0.5))} ry={5} s={mix(0.9, 1, sp(t, five - 0.1))} o={show(five - 0.1, six)}>
            <Crop src="source_why.png" box={[310, 438, 820, 322]} s={1.02} style={{boxShadow: '0 40px 90px rgba(2,8,22,.6)'}}><Mark box={boxes.source_why.why as Box} at={five + 0.15} color={C.teal} pad={5} /></Crop></At>
          <At x={480} y={95} z={60} ry={-7} s={mix(0.86, 1, sp(t, c['5b'] - 0.05, 'hudPop'))} o={show(c['5b'] - 0.05, six)}>
            <Crop src="source_saw.png" box={[310, 108, 820, 640]} s={0.98} style={{boxShadow: '0 40px 90px rgba(2,8,22,.6)'}}><Mark box={boxes.source_saw.saw as Box} at={c['5b'] + 0.1} color={C.teal} pad={5} /></Crop></At>
        </>}

        {/* the card's words are what secretary/corrections.py and lessons.py return for this message; the card itself is drawn */}
        {t > six - 0.2 && t < seven + 0.1 && <At x={300} y={30} ry={-3} s={mix(0.94, 1, sp(t, six - 0.1))} o={show(six - 0.1, seven)}>
          <div style={{position: 'relative', width: 1060, height: 600, borderRadius: 26, background: '#f3f7fc', boxShadow: '0 40px 110px rgba(2,8,22,.6)', padding: 40, display: 'flex', flexDirection: 'column', gap: 24, fontFamily: DISPLAY, fontSize: 28, lineHeight: 1.4, color: '#14213a'}}>
            <div style={{alignSelf: 'flex-end', background: '#d5e5f8', border: '1px solid #a9c6ea', borderRadius: 20, padding: '16px 24px'}}>You should have kept this</div>
            <div style={{background: '#fff', border: '1px solid #dbe5f0', borderRadius: 20, padding: '20px 26px', opacity: ease(t, six + 0.5, six + 0.8)}}>Sorry, I got “Library opening hours in January” wrong. I will read it in full the next time I collect.</div>
            <div style={{background: '#fff', border: `2px solid ${C.teal}`, borderRadius: 20, padding: '24px 28px', opacity: ease(t, six + 1, six + 1.3), transform: `translateY(${(1 - sp(t, six + 1, 'hudPop')) * 40}px)`}}>
              <div style={{fontWeight: 700, fontSize: 32}}>Remember this?</div>
              <div style={{margin: '8px 0 22px'}}>Always keep mail from Library News from now on?<br /><span style={{color: '#54657e'}}>Saved on this PC only. Nothing leaves this device.</span></div>
              <div style={{display: 'flex', gap: 16, fontWeight: 650}}><div style={{background: t > six + 2.6 ? C.teal : '#1f5eea', color: '#fff', borderRadius: 14, padding: '14px 26px'}}>Yes, remember</div><div style={{border: '1px solid #c5d3e4', borderRadius: 14, padding: '14px 26px'}}>Just this once</div></div>
            </div>
            <Cursor stops={[{at: six + 1.3, x: 860, y: 330}, {at: six + 2.55, x: 190, y: 498, click: true}]} size={40} />
          </div></At>}

        {t > seven - 0.2 && <At x={0} y={54} s={0.92} o={vis(t, seven - 0.15)}>
          <div style={{position: 'relative', width: SW, height: SH}}>
            <div style={{position: 'absolute', inset: 0}}><Screen src="home_en.png" /></div>
            <div style={{position: 'absolute', inset: 0, clipPath: `polygon(-20% -10%, ${edge}% -10%, ${edge - 15}% 110%, -20% 110%)`}}><Screen src="home_tc.png" /></div>
            {swipe > 0 && swipe < 1 && <div style={{position: 'absolute', top: -40, height: SH + 80, left: `${edge - 7.5}%`, width: 9, background: '#fff', transform: 'rotate(14.5deg)', borderRadius: 9, boxShadow: `0 0 30px 10px ${C.aqua}`}} />}
          </div></At>}
      </Stage>

      <Headline w={500} lines={[
        {at: 0.35, to: four - 0.15, h: 'Ask in plain words.'},
        {at: four, to: five - 0.15, h: 'Every date shows its sentence.', tech: 'Outlook · WhatsApp · Canvas'},
      ]} />
      {t < four && STEPS.map(([h, s], i) => { const k = sp(t, on[i], 'hudPop'), live = t > on[i] && (i === 3 || t < on[i + 1]), past = t > on[i]; return (
        <div key={h} style={{position: 'absolute', left: 96, top: 320 + i * 128, width: 440, opacity: ease(t, 0.5 + i * 0.07, 0.8 + i * 0.07) * (1 - ease(t, four - 0.3, four - 0.05)), display: 'flex', gap: 20, alignItems: 'center', transform: `translateX(${live ? 12 : 0}px)`}}>
          <div style={{width: 60, height: 60, borderRadius: 16, flex: 'none', display: 'grid', placeItems: 'center', ...mono(27, past ? C.navy : C.aqua, 700), background: past ? C.aqua : 'transparent', border: `2px solid ${past ? C.aqua : C.line}`, transform: `scale(${1 + 0.18 * Math.sin(Math.min(1, k) * Math.PI)})`}}>{past && !live ? <Icon n="check" size={32} w={3} /> : i + 1}</div>
          <div style={{opacity: past ? 1 : 0.5}}><div style={{fontFamily: DISPLAY, fontWeight: 650, fontSize: 31, color: C.light, letterSpacing: '-.015em'}}>{h}</div><div style={{...mono(21, live ? C.aqua : C.dim), marginTop: 3}}>{s}</div></div>
          {i < 3 && <div style={{position: 'absolute', left: 29, top: 66, width: 2, height: 56, background: C.line}}><div style={{width: 2, height: `${ease(t, on[i + 1] - 0.35, on[i + 1]) * 100}%`, background: C.aqua}} /></div>}
        </div>); })}

      <Headline w={1300} y={92} lines={[{at: five, to: six - 0.12, h: 'Ask why. See what the model saw.', tech: 'Reasons come from stored facts, not from the AI'}]} />
      <Pop at={c['5b'] + 1} to={six - 0.1} x={96} b={130}><Pill color={C.amber}><Icon n="warn" size={26} color={C.amber} />2 sources disagree</Pill></Pop>
      <Pop at={c['5b'] + 1.25} to={six - 0.1} x={462} b={130}><Pill color={C.amber}><Icon n="warn" size={26} color={C.amber} />Check this: I am not sure</Pill></Pop>
      <Headline w={560} lines={[{at: six, to: seven - 0.15, h: 'Correct it once. It asks before it learns.', tech: 'Lessons · advice-only SKILL.md'}]} />
      <Pop at={six + 2.9} to={seven - 0.1} x={96} y={560}><Glass style={{padding: '20px 26px', display: 'flex', gap: 16, alignItems: 'center', fontSize: 26, fontWeight: 600}}><Icon n="shield" color={C.aqua} size={32} />Saved on this PC only</Glass></Pop>
      <Recreated at={six} to={seven - 0.1} />
      <Headline w={1728} align="center" y={46} size={54} lines={[{at: seven + 0.05, h: 'English ↔ 繁體中文, one tap'}]} />

      <Sfx n="chime" at={on[0] - 0.05} v={0.3} /><Sfx n="type" at={on[0] + 0.1} v={0.25} /><Sfx n="data" at={on[1]} v={0.35} /><Sfx n="tick" at={on[2]} v={0.4} /><Sfx n="ping" at={answer} v={0.4} />
      <Sfx n="click" at={click} v={0.6} /><Sfx n="scan" at={c['4b']} v={0.3} /><Sfx n="pop" at={five} v={0.35} /><Sfx n="pop" at={c['5b']} v={0.4} rate={1.15} /><Sfx n="amber" at={c['5b'] + 1} v={0.22} />
      <Sfx n="pop" at={six} v={0.35} /><Sfx n="click" at={six + 2.6} v={0.6} /><Sfx n="chime" at={six + 2.9} v={0.3} /><Sfx n="shimmer" at={seven + 1.15} v={0.45} /><Sfx n="whip" at={len - 0.28} v={0.5} />
    </Shell>
  );
};
