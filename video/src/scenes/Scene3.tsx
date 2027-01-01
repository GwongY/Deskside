import {ReactNode} from 'react';
import {Easing} from 'remotion';
import {C, DISPLAY} from '../theme';
import {At, Backdrop, Sfx, Shell, Stage, camAt, ease, mix, mono, rnd, sp, useClock, vis} from '../lib/core';
import {Box, Caret, Crop, Cursor, Glass, Headline, Icon, Mark, Pill, Pop, Recreated, SH, SW, Screen, Win, typed} from '../lib/ui';
import boxes from '../boxes.json';

const LINKS: [string, number, number][] = [['Notices', 150, 150], ['Exam timetable', 380, 236], ['Semester 2', 640, 322]];
const Note = ({name, kind, lines, w = 330, hot}: {name: string; kind: string; lines: ReactNode[]; w?: number; hot?: boolean}) => (
  <div style={{width: w, height: w * 1.3, background: '#fdfdfb', color: C.ink, borderRadius: 14, padding: 28, boxSizing: 'border-box', fontFamily: DISPLAY, boxShadow: `0 40px 90px rgba(2,8,22,.55)${hot ? `, 0 0 0 4px ${C.aqua}` : ''}`}}>
    <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}><span style={{...mono(22, '#fff', 700), background: hot ? C.teal : C.slate, padding: '5px 12px', borderRadius: 7}}>{kind}</span><Icon n="file" size={30} color="#7b8aa2" /></div>
    <div style={{fontWeight: 680, fontSize: 25, marginTop: 20, letterSpacing: '-.015em'}}>{name}</div>
    <div style={{fontSize: 21, lineHeight: 1.6, marginTop: 12, color: '#44546d'}}>{lines.map((l, i) => <div key={i}>{l}</div>)}</div></div>
);

export const Scene3 = () => {
  const {t, c, len} = useClock();
  const two = c['2'], rec = c['2b'], three = c['3'], four = c['4'], five = c['5'], six = c['6'];
  const clicks = [0, 1, 2].map((i) => mix(1.5, two - 0.5, i / 2));
  const K = 0.77, PX = 330, hit = two + 0.62, back = sp(t, hit, 'impactLock');
  const note = boxes.notes as unknown as {file: Box; page: Box}, cal = boxes.calendar as unknown as {clash: Box; move?: Box; tue: Box}, blocks = (boxes.study_plan as unknown as {blocks: Box[]}).blocks;
  const at = (b: Box): [number, number] => [PX + (b[0] + b[2] / 2 - SW / 2) * K, (b[1] + b[3] / 2 - SH / 2) * K];
  const [cx, cy] = at(cal.clash), [nx, ny] = at(note.file);
  const cam = camAt(t, [
    {at: 0, z: 0.94, ry: -5}, {at: 0.1, z: 1, ry: -2}, {at: two, z: 1.12, x: 70, y: 50, ry: 1}, {at: rec - 0.05, z: 1, x: 0, y: 0, ry: -2}, {at: three - 0.15, z: 1, ry: 4}, {at: three + 0.9, ry: -2, z: 1.03, x: 40},
    {at: four - 0.1, z: 1.06, x: 24, y: 10, ry: 0}, {at: four + 2.4, z: 1.1, x: 50, y: 20, ry: -1}, {at: five - 0.15, z: 1, x: 0, y: 0, ry: 0}, {at: six - 0.1, z: 1.0}, {at: c['6b'], z: 1.06, x: 30, y: 10, ry: -2}, {at: len, z: 1.1, x: 50, ry: 1},
  ]);
  const show = (a: number, b: number) => vis(t, a, b, 0.28, 0.22);
  const shake = t > hit && t < hit + 0.3 ? (rnd(Math.floor(t * 60)) - 0.5) * 12 * (1 - (t - hit) / 0.3) : 0;
  const q = '細胞';
  return (
    <Shell enter="whipX" leave="whipX">
      <Backdrop cam={cam} tint={C.amber} tintK={0.12 * show(four, five)} />
      <Stage cam={cam}>
        {t < three && <At x={PX + 10 + shake} y={20} ry={-2} o={show(-1, three - 0.05)}>
          <Win title="Agent Chrome · port 9333" w={1080} h={690} active>
            <div style={{position: 'absolute', inset: 0, background: '#f6f8fa'}}>
              <div style={{height: 76, background: '#1e3f5f', color: '#fff', display: 'flex', alignItems: 'center', padding: '0 34px', fontSize: 28, fontWeight: 650}}>eStudent <span style={{...mono(19, 'rgba(255,255,255,.75)'), marginLeft: 18}}>practice portal</span></div>
              {LINKS.map(([n, x, y], i) => { const done = t > clicks[i]; return <div key={n} style={{position: 'absolute', left: x - 90, top: y - 26, fontSize: 27, fontWeight: 620, padding: '10px 22px', borderRadius: 10, whiteSpace: 'nowrap', color: done ? '#fff' : '#1b5f9e', background: done ? C.teal : '#fff', border: `2px solid ${done ? C.teal : '#cfdae4'}`, opacity: i === 0 || t > clicks[i - 1] ? 1 : 0.25, transform: `scale(${1 + 0.08 * Math.sin(Math.min(1, sp(t, clicks[i], 'hudPop')) * Math.PI)})`}}>{done ? `${i + 1}  ` : ''}{n}</div>; })}
              <svg width="1080" height="640" style={{position: 'absolute', inset: 0, pointerEvents: 'none'}}>{[0, 1].map((i) => { const a = LINKS[i], b = LINKS[i + 1], k = ease(t, clicks[i] + 0.1, clicks[i + 1]); return <path key={i} d={`M ${a[1] + 110} ${a[2]} C ${a[1] + 190} ${a[2]}, ${b[1] - 160} ${b[2] - 10}, ${b[1] - 96} ${b[2] - 6}`} pathLength={1} strokeDasharray={`${k} 1`} fill="none" stroke={C.teal} strokeWidth="5" strokeLinecap="round" opacity={k > 0 ? 0.8 : 0} />; })}</svg>
              <div style={{position: 'absolute', left: 560, top: 412, width: 460, padding: 24, background: '#fff', borderRadius: 14, border: '2px solid #d7e0e8', boxSizing: 'border-box'}}>
                <div style={{fontSize: 21, color: '#64748b'}}>Change my address</div><div style={{height: 46, border: '2px solid #c8d3de', borderRadius: 8, marginTop: 10}} />
                <div style={{marginTop: 14, background: '#1b5f9e', color: '#fff', fontWeight: 650, fontSize: 23, width: 130, textAlign: 'center', padding: '9px 0', borderRadius: 8}}>Submit</div>
                {t > hit - 0.02 && <div style={{position: 'absolute', inset: -12, borderRadius: 20, border: `5px solid ${C.crimson}`, background: 'rgba(184,58,52,.2)', display: 'grid', placeItems: 'center', opacity: Math.min(1, back * 1.5), transform: `scale(${mix(1.12, 1, back)})`}}><div style={{background: C.crimson, color: '#fff', borderRadius: 14, padding: '12px 24px', display: 'flex', gap: 12, alignItems: 'center', fontWeight: 700, fontSize: 30}}><Icon n="shield" size={36} w={2.3} />Blocked</div></div>}
              </div>
              <Cursor stops={[{at: 0.3, x: 620, y: 560}, ...clicks.map((k, i) => ({at: k, x: LINKS[i][1] + 30, y: LINKS[i][2] + 6, click: true})), {at: hit, x: 690, y: 520}, {at: hit + 0.32, x: 430, y: 566}]} size={40} />
            </div>
          </Win></At>}
        {t > rec - 0.1 && t < three && <At x={-606} y={130} z={20} s={mix(0.85, 1, sp(t, rec, 'hudPop'))} o={show(rec, three - 0.05)}>
          <Glass edge={C.aqua} style={{padding: '28px 32px', width: 500}}><div style={{...mono(23, C.aqua, 700)}}>RECIPE SAVED</div>
            {LINKS.map(([n], i) => { const live = Math.floor((t - rec) * 2.6) % 4 === i; return <div key={n} style={{display: 'flex', gap: 18, alignItems: 'center', marginTop: 16, fontSize: 31, fontWeight: 620, color: live ? C.aqua : C.light}}><span style={{...mono(23, live ? C.navy : C.aqua, 700), width: 40, height: 40, borderRadius: 10, display: 'grid', placeItems: 'center', background: live ? C.aqua : 'rgba(143,214,211,.14)'}}>{i + 1}</span>{n}</div>; })}
            <div style={{...mono(22, C.light), marginTop: 22}}>GET only · same host · no typing</div></Glass></At>}

        {t > three - 0.2 && t < four + 0.1 && <At x={PX} y={20} s={K} o={show(three - 0.12, four + 0.05)} ry={-2}>
          <Screen src="study_plan.png">{blocks.map((b, i) => { const a = three + 1.5 + i * 0.3, s = sp(t, a, 'hudPop'); return <div key={i}>
            {s < 1 && <div style={{position: 'absolute', left: b[0] - 1, top: b[1] - 1, width: b[2] + 2, height: b[3] + 2, background: '#fbfcfe'}} />}
            {s > 0 && <div style={{position: 'absolute', left: b[0], top: b[1] - (1 - s) * 230, opacity: Math.min(1, s * 2), transform: `scale(${mix(1.5, 1, s)})`}}><Crop src="study_plan.png" box={b} style={{borderRadius: 8, boxShadow: `0 ${18 * (1 - s) + 2}px 30px rgba(16,32,61,.3)`}} /></div>}
            <Mark box={b} at={a + 0.25} color={C.teal} pad={4} r={11} /></div>; })}</Screen></At>}
        {t > three && t < three + 1.7 && <At x={mix(-330, 120, ease(t, three + 0.75, three + 1.35))} y={mix(40, -60, ease(t, three + 0.75, three + 1.35)) + (1 - sp(t, three + 0.1, 'hudPop')) * 260} z={180} rz={-5} s={mix(1, 0.3, ease(t, three + 0.9, three + 1.4))} o={show(three + 0.1, three + 1.5)}>
          <Glass style={{padding: '24px 30px', display: 'flex', gap: 18, alignItems: 'center', fontSize: 32, fontWeight: 660}}><Icon n="cal" size={44} color={C.aqua} />timetable.ics</Glass></At>}

        {t > four - 0.2 && t < five + 0.1 && <At x={PX} y={20} s={K} o={show(four - 0.12, five)}>
          <Screen src="calendar.png"><Mark box={cal.clash} at={four + 0.25} color={C.amber} /><Mark box={cal.tue} at={four + 0.9} color={C.amber} fill={0.1} /></Screen></At>}
        {t > four + 0.5 && t < five + 0.1 && <At x={PX - 6} y={cy + 20} z={90} s={mix(0.75, 1, sp(t, four + 0.55, 'hudPop'))} o={show(four + 0.55, five)}><Crop src="calendar.png" box={[cal.clash[0] + 2, cal.clash[1] + 2, 800, cal.clash[3] - 50]} s={1.28} style={{borderRadius: 18, boxShadow: `0 40px 90px rgba(2,8,22,.55), 0 0 0 4px ${C.amber}`}} /></At>}

        {t > five - 0.2 && t < c['6b'] && <>
          {([['COMP1011_week3.md', 'MD', ['# Week 3', 'A loop repeats a block.', 'Big-O counts how', 'work grows.'], -1], ['ENGL1010_essay_plan.txt', 'TXT', ['Essay plan: claim,', 'evidence, link back', 'to the question.'], 0], ['Bio_Notes.pdf', 'PDF', ['第四章：', <b key="b" style={{background: t > six + 0.9 ? '#ffe2a8' : undefined}}>細胞</b>, '細胞是生物的基本單位。', '植物細胞有細胞壁…'], 1]] as [string, string, ReactNode[], number][]).map(([n, k, l, i]) => { const s = sp(t, five + 0.05 + (i + 1) * 0.12, 'hudPop'), pick = ease(t, six + 0.9, six + 1.3); return (
            <At key={n} x={330 + i * 330 * s * (1 - 0.06 * pick)} y={120 + Math.abs(i) * 24 + (1 - s) * 420} z={i === 1 ? 130 * pick : -60 * pick} rz={i * 7 * s * (1 - (i === 1 ? pick : 0))} ry={-i * 9} o={Math.min(1, s * 1.5) * (1 - ease(t, c['6b'] - 0.3, c['6b'] - 0.05)) * (i === 1 ? 1 : 1 - 0.5 * pick)}><Note name={n} kind={k} lines={l} hot={i === 1 && pick > 0.5} /></At>); })}
          <At x={330} y={-225} z={140} o={show(six - 0.35, c['6b'] - 0.05)} s={mix(0.9, 1, sp(t, six - 0.35, 'hudPop'))}>
            <div style={{width: 760, height: 92, borderRadius: 20, background: '#fff', color: C.ink, display: 'flex', alignItems: 'center', gap: 20, padding: '0 30px', boxSizing: 'border-box', fontFamily: DISPLAY, fontSize: 42, fontWeight: 620, boxShadow: `0 30px 80px rgba(2,8,22,.55), 0 0 0 5px rgba(143,214,211,.5)`}}>
              <svg width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="#5d6f8a" strokeWidth="2.4" strokeLinecap="round"><circle cx="10.5" cy="10.5" r="6.5" /><path d="M15.5 15.5L21 21" /></svg>{typed(q, ease(t, six + 0.05, six + 0.7, Easing.linear))}<Caret /></div></At>
        </>}

        {t > c['6b'] - 0.2 && <At x={PX} y={20} s={K} o={vis(t, c['6b'] - 0.1)}>
          <Screen src="notes.png"><Mark box={[note.file[0] - 6, note.file[1] - 4, 300, note.file[3] + 8]} at={c['6b'] + 0.35} color={C.teal} pad={4} /><Mark box={note.page} at={c['6b'] + 0.75} color={C.teal} pad={8} /></Screen></At>}
        {t > c['6b'] + 0.5 && <At x={PX - 20} y={ny + 30} z={60} s={mix(0.75, 1, sp(t, c['6b'] + 0.55, 'hudPop'))} o={vis(t, c['6b'] + 0.55)}><div style={{width: 1000, background: '#fff', color: C.ink, borderRadius: 20, padding: '28px 36px', boxSizing: 'border-box', boxShadow: `0 40px 90px rgba(2,8,22,.55), 0 0 0 4px ${C.teal}`, display: 'flex', alignItems: 'center', gap: 26}}><Crop src="notes.png" box={[note.file[0] - 2, note.file[1] - 2, 116, note.file[3] + 4]} s={2.6} /><div style={{flex: 1}} /><Crop src="notes.png" box={[note.page[0] - 2, note.page[1] - 2, note.page[2] + 4, note.page[3] + 4]} s={2.6} /></div></At>}
      </Stage>

      <Headline w={500} lines={[
        {at: 0.2, to: two - 0.1, h: 'Show it a portal once.', tech: 'Portal Teach Mode'},
        {at: two, to: rec - 0.1, h: 'Forms stay blocked.', warn: true, tech: 'No typing, no submit'},
        {at: rec, to: three - 0.15, h: 'It replays the clicks, read-only.'},
        {at: three, to: four - 0.1, h: 'Code plans your study time.', tech: 'Deterministic scheduler. The LLM never picks a time.'},
        {at: four, to: five - 0.15, h: 'Clash found. Free time suggested.', tech: 'Scheduled tasks only read and remind'},
        {at: five, to: c['6b'] - 0.1, h: 'Search your own notes.', tech: 'Local FTS5 + int8 vectors'},
        {at: c['6b'], h: 'Exact file. Exact page.', tech: '100% on this PC, read-only'},
      ]} />
      <Recreated to={three - 0.1} text="Animated recreation" />

      {clicks.map((k, i) => <Sfx key={i} n="click" at={k} v={0.55} rate={1 + i * 0.06} />)}
      <Sfx n="bounce" at={hit} v={0.5} /><Sfx n="chime" at={rec + 0.1} v={0.35} /><Sfx n="whoosh" at={three - 0.1} v={0.25} />{blocks.map((_, i) => <Sfx key={i} n="snap" at={three + 1.62 + i * 0.3} v={0.45} rate={1 + i * 0.08} />)}
      <Sfx n="amber" at={four + 0.25} v={0.35} /><Sfx n="whoosh" at={five} v={0.3} rate={1.2} /><Sfx n="type" at={six + 0.05} v={0.3} /><Sfx n="ping" at={six + 0.9} v={0.4} /><Sfx n="chime" at={c['6b'] + 0.4} v={0.35} /><Sfx n="whip" at={len - 0.28} v={0.5} />
    </Shell>
  );
};
