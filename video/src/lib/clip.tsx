import {OffthreadVideo, Sequence, staticFile} from 'remotion';
import {FPS} from '../theme';
import {useClock} from './core';
import info from '../clips.json';

type Clip = Extract<keyof typeof info, string>;
/** A filmed piece of the real app. Plays from `at`, holds its last picture, and is never faster than it says:
 *  when it has to fit before `until`, the rate is worked out here and `rateOf` gives it to the "Sped up" label. */
export const rateOf = (src: Clip, at: number, until: number, from = 0, to?: number) => Math.max(1, ((to ?? info[src].seconds) - from) / Math.max(0.3, until - at));
export const Clip = ({src, at, until, from = 0, to}: {src: Clip; at: number; until: number; from?: number; to?: number}) => {
  const {t} = useClock(), rate = rateOf(src, at, until, from, to), end = to ?? info[src].seconds, len = (end - from) / rate, style = {position: 'absolute', inset: 0, width: '100%', height: '100%'} as const;
  const hold = Math.max(1, Math.round((end - 0.06) * FPS));
  return <>
    {t < at + len && <Sequence from={Math.round(at * FPS)} durationInFrames={Math.max(1, Math.round(len * FPS))} layout="none"><OffthreadVideo muted src={staticFile(`captures/${src}.mp4`)} trimBefore={Math.round(from * FPS)} playbackRate={rate} style={style} /></Sequence>}
    {t >= at + len - 0.02 && <Sequence from={Math.round((at + len) * FPS) - 1} layout="none"><Still src={src} frame={hold} style={style} /></Sequence>}
  </>;
};
import {Freeze} from 'remotion';
const Still = ({src, frame, style}: {src: Clip; frame: number; style: React.CSSProperties}) => <Freeze frame={frame}><OffthreadVideo muted src={staticFile(`captures/${src}.mp4`)} style={style} /></Freeze>;
import type React from 'react';
