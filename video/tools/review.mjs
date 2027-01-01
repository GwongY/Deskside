// Contact sheets for checking the film without rendering it: node tools/review.mjs <scene 1-9> [seconds between pictures] [from] [to]
import {bundle} from '@remotion/bundler';
import {openBrowser, renderStill, selectComposition} from '@remotion/renderer';
import {execFileSync} from 'node:child_process';
import {existsSync, mkdirSync, rmSync} from 'node:fs';
import path from 'node:path';
const [scene, step = '1.5', a = '0', b = '999'] = process.argv.slice(2), dir = path.resolve('out/review');
const exe = process.env.REMOTION_BROWSER ?? (existsSync('/opt/pw-browsers/chromium_headless_shell') ? '/opt/pw-browsers/chromium_headless_shell' : null), gl = process.env.REMOTION_GL ?? (exe ? 'swangle' : 'angle');
mkdirSync(dir, {recursive: true});
const t0 = Date.now(), serveUrl = await bundle({entryPoint: path.resolve('src/index.ts'), onProgress: () => undefined});
const opt = {serveUrl, browserExecutable: exe, chromiumOptions: {gl}, logLevel: 'error'};
const comp = await selectComposition({...opt, id: 'DesksideDemo', inputProps: {plan: null}});
const row = comp.props.plan[Number(scene) - 1], times = [];
for (let t = Number(a); t < Math.min(Number(b), row.frames / 60); t += Number(step)) times.push(t);
console.log(`scene ${scene}: ${(row.frames / 60).toFixed(1)} s, film ${(comp.durationInFrames / 60).toFixed(1)} s, cues`, Object.fromEntries(Object.entries(row.timing.cues).map(([k, v]) => [k, +(v + row.lead).toFixed(1)])));
const files = times.map((t) => path.join(dir, `s${scene}_${t.toFixed(2).padStart(6, '0')}.jpg`));
const next = times.map((t, i) => [t, files[i]]), work = async () => {
  const br = await openBrowser('chrome', {browserExecutable: exe, chromiumOptions: {gl}});
  for (let q; (q = next.shift());) await renderStill({...opt, puppeteerInstance: br, composition: comp, inputProps: comp.props, frame: Math.min(comp.durationInFrames - 1, row.from + Math.round(q[0] * 60)), output: q[1], imageFormat: 'jpeg', jpegQuality: 88, overwrite: true});
  await br.close({silent: true});
};
await Promise.all([work(), work(), work()]);
execFileSync('python3', ['-c', `
import sys
from PIL import Image, ImageDraw
f=sys.argv[2:]; n=3; w,h=800,450
for p in range(0,len(f),9):
    g=f[p:p+9]; o=Image.new('RGB',(n*w,-(-len(g)//n)*h))
    for i,x in enumerate(g):
        m=Image.open(x).resize((w,h),Image.LANCZOS); ImageDraw.Draw(m).text((8,6),x[-10:-4],fill='yellow'); o.paste(m,(i%n*w,i//n*h))
    o.save(f"{sys.argv[1]}_{p//9}.jpg",quality=86)
`, path.join(dir, `sheet${scene}`), ...files]);
rmSync(serveUrl, {recursive: true, force: true});
console.log('done', Math.round((Date.now() - t0) / 1000) + ' s');
process.exit(0);
