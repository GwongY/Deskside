import {AbsoluteFill, interpolate} from 'remotion';
import {C, FPS} from '../theme';
import {SCENES} from '../script';
import type {Plan} from '../Root';
import {mono} from './core';

/** What stays on screen for the whole film: the disclosure, the chapter, and how far along we are. */
export const Hud = ({plan, frame}: {plan: Plan; frame: number}) => {
  const i = Math.max(0, plan.findIndex((s) => frame < s.from + s.frames)), s = plan[i], said = plan[0].lead + plan[0].timing.cues['6b'];
  const lift = interpolate(frame / FPS, [said - 0.1, said + 0.2, said + 3, said + 3.6], [0, 1, 1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const end = interpolate(frame, [plan[8].from + plan[8].frames - 60, plan[8].from + plan[8].frames - 10], [1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill style={{opacity: end}}>
      <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, height: 120, background: 'linear-gradient(transparent, rgba(7,15,34,.82))'}} />
      <div style={{position: 'absolute', left: 96, bottom: 34, ...mono(21, C.light), transform: `scale(${1 + 0.3 * lift})`, transformOrigin: '0 100%', display: 'flex', alignItems: 'center', gap: 12}}>
        <span style={{width: 11, height: 11, borderRadius: 9, background: C.amber}} />All people and messages shown are simulated</div>
      <div style={{position: 'absolute', right: 96, bottom: 34, display: 'flex', alignItems: 'center', gap: 18, ...mono(20, C.dim)}}>
        <span>{SCENES[i].title}</span>
        <span style={{display: 'flex', gap: 6}}>{plan.map((p, j) => <span key={j} style={{width: 30, height: 5, borderRadius: 9, background: 'rgba(143,214,211,.22)', overflow: 'hidden'}}><span style={{display: 'block', height: '100%', background: C.aqua, width: `${Math.min(1, Math.max(0, (frame - p.from) / p.frames)) * 100}%`}} /></span>)}</span>
      </div>
      {s === undefined && null}
    </AbsoluteFill>
  );
};
