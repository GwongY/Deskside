import {AbsoluteFill, Audio, Composition, Sequence, interpolate, staticFile, useCurrentFrame, CalculateMetadataFunction} from 'remotion';
import {getAudioData} from '@remotion/media-utils';
import {C, FPS, H, W} from './theme';
import {SCENES} from './script';
import {SceneTiming, align} from './timing';
import {SceneClock} from './lib/core';
import {Hud} from './lib/hud';
import {Fonts} from './lib/fonts';
import {SCENE_VIEWS} from './scenes';

/** Seconds of picture before the voice starts and after it ends, per scene. */
const LEAD = [0.55, 0.3, 0.3, 0.3, 0.3, 0.3, 0.35, 0.3, 0.3], TAIL = [0.35, 0.35, 0.35, 0.35, 0.4, 0.45, 0.35, 0.35, 6.2];
export type Plan = {from: number; frames: number; lead: number; timing: SceneTiming}[];
type Props = {plan: Plan | null; only?: number};

/** Reads scene1.mp3 ... scene9.mp3, finds every cue in them and lays the film out. Nothing is timed by hand. */
const calculateMetadata: CalculateMetadataFunction<Props> = async ({props}) => {
  let from = 0;
  const timings = await Promise.all(SCENES.map(async (s) => {
    const a = await getAudioData(staticFile(`audio/${s.id}.mp3`));
    return align(s.text, a.channelWaveforms[0], a.sampleRate, a.durationInSeconds);
  }));
  const plan = timings.map((timing, i) => {
    const frames = Math.round((LEAD[i] + timing.speechEnd + TAIL[i]) * FPS), row = {from, frames, lead: LEAD[i], timing: {...timing, words: []}};
    from += frames; return row;
  });
  return {durationInFrames: from, props: {...props, plan}};
};

const Music = ({plan}: {plan: Plan}) => {
  const total = plan[8].from + plan[8].frames;
  // calm for the explaining scenes, drive for the live demos: both loops are in step, so they can cross-fade anywhere
  const drive = (f: number) => interpolate(f, [plan[1].from - 40, plan[1].from + 60, plan[6].from - 30, plan[6].from + 50, plan[7].from - 30, plan[7].from + 60, plan[8].from, plan[8].from + 120], [0, 1, 1, 0.15, 0.15, 0.9, 0.9, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const silence = plan[0].from + Math.round((plan[0].lead + plan[0].timing.cues['4b']) * FPS), back = plan[0].from + Math.round((plan[0].lead + plan[0].timing.cues['5']) * FPS);
  const level = (f: number) => interpolate(f, [0, 50, silence - 3, silence, back - 20, back + 40, total - 300, total - 20], [0, 1, 1, 0, 0, 1, 1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  return <>
    <Audio src={staticFile('sfx/music_calm.mp3')} loop volume={(f) => 0.15 * level(f)} />
    <Audio src={staticFile('sfx/music_drive.mp3')} loop volume={(f) => 0.11 * level(f) * drive(f)} />
  </>;
};

const Film = ({plan}: Props) => {
  const frame = useCurrentFrame();
  if (!plan) return null;
  return (
    <AbsoluteFill style={{background: C.navy}}>
      <Fonts />
      {plan.map((s, i) => { const View = SCENE_VIEWS[i]; return (
        <Sequence key={i} from={s.from} durationInFrames={s.frames} name={`${i + 1}. ${SCENES[i].title}`} premountFor={0}>
          <SceneClock timing={s.timing} lead={s.lead} len={s.frames / FPS} at={s.from / FPS} index={i}><View /></SceneClock>
          <Sequence from={Math.round(s.lead * FPS)} layout="none"><Audio src={staticFile(`audio/${SCENES[i].id}.mp3`)} /></Sequence>
        </Sequence>); })}
      <Hud plan={plan} frame={frame} />
      <Music plan={plan} />
    </AbsoluteFill>
  );
};
export const Root = () => <Composition id="DesksideDemo" component={Film} width={W} height={H} fps={FPS} durationInFrames={600} defaultProps={{plan: null} as Props} calculateMetadata={calculateMetadata} />;
