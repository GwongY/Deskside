// Checks src/timing.ts against a voice whose real cue times are known. Needs espeak-ng. Prints the error per cue:
// the true time of a cue is how long the same voice takes for the words before it.
import {execFileSync} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {SCENES, spoken} from '../src/script.ts';
import {align} from '../src/timing.ts';
const say = (text, f, voice, speed) => {
  execFileSync('espeak-ng', ['-v', voice, '-s', String(speed), '-w', f, text]);
  const b = readFileSync(f), rate = b.readUInt32LE(24), pcm = new Float32Array((b.length - 44) >> 1);
  for (let i = 0; i < pcm.length; i++) pcm[i] = b.readInt16LE(44 + i * 2) / 32768;
  return {pcm, rate, duration: pcm.length / rate};
};
const dir = process.argv[2];
for (const [voice, speed] of [['en-us', 165], ['en-gb+f3', 140]]) {
  let all = [], worst = '';
  for (const s of SCENES) {
    const f = `${dir}/${s.id}.wav`, a = say(spoken(s.text), f, voice, speed), t = align(s.text, a.pcm, a.rate, a.duration);
    for (const m of s.text.matchAll(/\{([^}]*)\}/g)) {
      const before = spoken(s.text.slice(0, m.index));
      const after = spoken(s.text.slice(m.index));
      if (!before || !after) continue;
      const p = say(before, `${dir}/p.wav`, voice, speed);
      let end = p.pcm.length; while (end && Math.abs(p.pcm[end - 1]) < 0.004) end--;
      const err = t.cues[m[1]] - end / p.rate;  // includes the pause that follows, so 0 to +0.5 is right
      all.push(err); if (err < -0.25 || err > 0.8) worst += ` ${s.id}:${m[1]}=${err.toFixed(2)}`;
    }
  }
  all.sort((x, y) => x - y);
  console.log(voice, speed, 'cues', all.length, 'median', all[all.length >> 1].toFixed(2), 'min', all[0].toFixed(2), 'max', all.at(-1).toFixed(2), 'outliers:', worst || 'none');
}
