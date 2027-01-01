// Films the real app while it works: keeps every picture the browser paints, with its time, and joins them into a clip.
//   node tools/film.mjs chat|attack
import {createRequire} from 'node:module';
import {execFileSync} from 'node:child_process';
import {existsSync, mkdirSync, readFileSync, rmSync, writeFileSync} from 'node:fs';
const {chromium} = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? 'playwright');
const URL = process.env.DESKSIDE_URL ?? 'http://127.0.0.1:8765/', DIR = 'out/film', INFO = 'src/clips.json';
const info = existsSync(INFO) ? JSON.parse(readFileSync(INFO, 'utf8')) : {};
const browser = await chromium.launch({args: ['--use-gl=angle', '--use-angle=swiftshader']});
const film = async (name, {theme, w, h, scale, before, act}) => {
  const p = await browser.newPage({viewport: {width: w, height: h}, deviceScaleFactor: scale});
  await p.addInitScript((look) => localStorage.setItem('cs.look', look), JSON.stringify({theme, water: false}));
  await p.goto(URL); await p.evaluate(async ([t]) => { await fetch('/api/look', {method: 'PUT', headers: {'Content-Type': 'application/json', 'X-Secretary-Request': '1'}, body: JSON.stringify({theme: t, water: false})}); }, [theme]);
  await p.reload(); await p.waitForTimeout(1800); await before(p);
  if (!(await p.getByText('Simulated data').count())) throw new Error('"Simulated data" is not on screen');
  const shots = []; let on = true, slow = false; /* slow: fewer pictures, so that the local AI gets the processor */ const t0 = Date.now(); rmSync(`${DIR}/${name}`, {recursive: true, force: true}); mkdirSync(`${DIR}/${name}`, {recursive: true});
  const loop = (async () => { let last = ''; while (on) { const t = (Date.now() - t0) / 1000, b = await p.screenshot({type: 'jpeg', quality: 92}); const s = b.toString('base64'); if (s !== last) { const f = `${DIR}/${name}/${String(shots.length).padStart(4, '0')}.jpg`; writeFileSync(f, b); shots.push([t, f]); last = s; } if (slow) await new Promise((r) => setTimeout(r, 1500)); } })();
  const marks = {}, mark = (k) => { marks[k] = Math.round((Date.now() - t0) / 10) / 100; };
  await act(p, mark, (v) => { slow = v; }); on = false; await loop;
  const end = (Date.now() - t0) / 1000;
  writeFileSync(`${DIR}/${name}.txt`, shots.map(([t, f], i) => `file '${name}/${f.split('/').pop()}'\nduration ${((shots[i + 1]?.[0] ?? end) - t).toFixed(3)}`).join('\n') + `\nfile '${name}/${shots.at(-1)[1].split('/').pop()}'\n`);
  execFileSync('ffmpeg', ['-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', `${DIR}/${name}.txt`, '-vf', 'fps=30,format=yuv420p,scale=trunc(iw/2)*2:trunc(ih/2)*2', '-c:v', 'libx264', '-crf', '14', '-g', '15', '-preset', 'slow', `public/captures/${name}.mp4`]);
  info[name] = {seconds: Math.round(end * 100) / 100, pictures: shots.length, marks}; writeFileSync(INFO, JSON.stringify(info, null, 1)); console.log(name, JSON.stringify(info[name])); await p.close();
};
const JOBS = {
  chat: () => film('clip_chat', {theme: 'white', w: 1440, h: 810, scale: 1.5,
    before: async (p) => { await p.click('#nav-ask'); await p.waitForTimeout(500); const wipe = p.getByRole('button', {name: 'Clear chat'}); if (await wipe.count()) { p.on('dialog', (d) => d.accept()); await wipe.first().click(); await p.waitForTimeout(900); const sure = p.getByRole('button', {name: 'Clear', exact: true}); if (await sure.count()) { await sure.last().click(); await p.waitForTimeout(900); } } await p.click('#chat-input'); await p.waitForTimeout(400); await p.screenshot({path: 'public/captures/chat_empty.png'}); },
    act: async (p, mark, slow) => { await p.waitForTimeout(500); mark('type'); await p.keyboard.type('What is due this week?', {delay: 70}); await p.waitForTimeout(450); mark('send'); await p.keyboard.press('Enter'); await p.waitForTimeout(1500); slow(true);
      await p.waitForFunction(() => /Due in the next/.test(document.querySelector('#chat-log').innerText), null, {timeout: 180000, polling: 250}); slow(false); await p.waitForTimeout(1600); mark('answer'); /* after the first picture that shows it */ await p.waitForTimeout(2600); }}),
  attack: () => film('clip_attack', {theme: 'dark', w: 1760, h: 990, scale: 1.25,
    before: async (p) => { await p.evaluate(() => { location.hash = '#graph'; }); await p.waitForTimeout(2200); await p.screenshot({path: 'public/captures/graph_dark.png'}); },
    act: async (p, mark) => { await p.waitForTimeout(600); mark('press'); await p.locator('#v-graph [data-attack]').click(); await p.waitForFunction(() => !document.querySelector('#caught').hidden, null, {timeout: 60000, polling: 50}).catch(() => undefined); mark('caught'); await p.waitForTimeout(4200); }}),
};
for (const j of process.argv.slice(2)) await JOBS[j]();
await browser.close();
