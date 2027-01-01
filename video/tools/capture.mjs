// Takes the app pictures used in the film. The dashboard must be running on the made-up data of tools/seed_demo.py.
// Every picture is refused unless the app itself says "Simulated data". Positions of the things pointed at go to boxes.json.
//   node tools/capture.mjs <group> [<group> ...]
import {createRequire} from 'node:module';
import {existsSync, mkdirSync, readFileSync, writeFileSync} from 'node:fs';
const {chromium} = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? 'playwright');
const URL = process.env.DESKSIDE_URL ?? 'http://127.0.0.1:8765/', OUT = 'public/captures', FILE = 'src/boxes.json', SCALE = 1.8;
mkdirSync(OUT, {recursive: true});
const boxes = existsSync(FILE) ? JSON.parse(readFileSync(FILE, 'utf8')) : {};
const browser = await chromium.launch({args: ['--use-gl=angle', '--use-angle=swiftshader']});
export const page = async ({theme = 'white', lang = 'en', water = true} = {}) => {
  const p = await browser.newPage({viewport: {width: 1440, height: 810}, deviceScaleFactor: SCALE});
  p.on('pageerror', (e) => console.log('page error', e.message));
  await p.addInitScript(([look, l]) => { localStorage.setItem('cs.look', look); localStorage.setItem('cs.lang', l); }, [JSON.stringify({theme, water}), lang]);
  await p.goto(URL); await p.waitForTimeout(2600);
  return p;
};
const shot = async (p, name, marks = {}) => {
  const tag = await p.evaluate(() => [...document.querySelectorAll('aside *, nav *, .app *')].some((e) => e.children.length === 0 && /^(Simulated data|模擬數據|模擬資料|示範數據)$/.test(e.textContent.trim())));
  if (!tag) { const t = await p.evaluate(() => document.querySelector('.app')?.innerText.slice(-400)); throw new Error(`${name}: "Simulated data" is not on screen: ${t}`); }
  boxes[name] = {};
  for (const [k, l] of Object.entries(marks)) { const b = await l.first().boundingBox({timeout: 1500}).catch(() => null); if (b) boxes[name][k] = [b.x, b.y, b.width, b.height].map((v) => Math.round(v * 10) / 10); else console.log(`${name}: no box for ${k}`); }
  await p.screenshot({path: `${OUT}/${name}.png`}); writeFileSync(FILE, JSON.stringify(boxes, null, 1)); console.log('saved', name, JSON.stringify(boxes[name]));
};
const tell = async (p) => console.log('---\n' + (await p.evaluate(() => document.querySelector('#chat-log').innerText)).slice(-1500));
/** Asks the real chat (with the local model) and waits for the answer. */
const ask = async (q, done, timeout = 200000) => {
  const p = await page(); await p.click('#nav-ask'); await p.waitForTimeout(500);
  const wipe = p.getByRole('button', {name: 'Clear chat'}); if (await wipe.count()) { p.on('dialog', (d) => d.accept()); await wipe.first().click(); await p.waitForTimeout(900); const sure = p.getByRole('button', {name: 'Clear', exact: true}); if (await sure.count()) { await sure.last().click(); await p.waitForTimeout(700); } }
  const t = Date.now(); await p.fill('#chat-input', q); await p.keyboard.press('Enter');
  await p.waitForFunction(([src, flags, n]) => { const x = document.querySelector('#chat-log').innerText; return new RegExp(src, flags).test(x.slice(x.lastIndexOf(n) + n.length)); }, [done.source, done.flags, q.slice(-24)], {timeout, polling: 700}).catch(() => console.log('not seen in time', q));
  await p.waitForTimeout(1500); console.log(q.slice(0, 40), Math.round((Date.now() - t) / 1000) + ' s'); return p;
};
const GROUPS = {
  async home() {
    await Promise.all(['en', 'zh-HK'].map(async (lang) => { const p = await page({lang}); await shot(p, lang === 'en' ? 'home_en' : 'home_tc', lang === 'en' ? {tag: p.getByText('Simulated data'), item: p.getByText('COMP1011 Assignment 2', {exact: true}), box: p.locator('#chat-input')} : {}); await p.close(); }));
  },
  async source() {
    const p = await page(); await p.getByText('COMP1011 Assignment 2', {exact: true}).first().click({timeout: 5000}); await p.waitForSelector('.source-card mark', {timeout: 9000}); await p.waitForTimeout(500);
    const card = p.locator('.source-card');
    await shot(p, 'source', {card, quote: card.locator('mark'), title: card.locator('h2'), more: card.locator('summary')});
    await card.locator('summary').click(); await p.waitForTimeout(900); await card.getByText('Why?').first().click(); await p.waitForTimeout(900);
    await shot(p, 'source_why', {card, why: card.getByText('Why?'), saw: card.getByText('What the model saw')});
    await card.getByText('What the model saw').first().click(); await p.waitForTimeout(1200);
    await card.getByText('What the model saw').first().evaluate((e) => e.scrollIntoView({block: 'start'})); await p.waitForTimeout(300);
    await shot(p, 'source_saw', {card, saw: card.getByText('What the model saw')}); await p.close();
  },
  async schedule() {
    const p = await page(); await p.click('#nav [data-view="schedule"]'); await p.waitForTimeout(1200);
    const next = p.getByRole('button', {name: 'Later', exact: true}).first(); if (await next.count()) { await next.click(); await p.waitForTimeout(900); }
    await shot(p, 'calendar', {clash: p.locator('.cal-clash'), tue: p.locator('.cal-week > *').nth(1), move: p.locator('.cal-clash .muted')}); console.log((await p.evaluate(() => document.querySelector('.tab-body').innerText)).slice(0, 900));
    await p.getByRole('button', {name: 'Study plan'}).first().click(); await p.waitForTimeout(1200); await shot(p, 'study_plan'); boxes.study_plan.blocks = await p.evaluate(() => [...document.querySelectorAll('.tl-blk.planned')].map((e) => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map((v) => Math.round(v * 10) / 10); })); writeFileSync(FILE, JSON.stringify(boxes, null, 1)); await p.close();
  },
  async vault() { const p = await page(); await p.click('#nav [data-view="vault"]'); await p.waitForTimeout(1500); await shot(p, 'vault'); console.log((await p.evaluate(() => document.querySelector('#v-vault, main').innerText)).slice(0, 1200)); await p.close(); },
  async graph() { const p = await page({theme: 'dark'}); await p.evaluate(() => { location.hash = '#graph'; }); await p.waitForTimeout(2500); await shot(p, 'graph'); await p.close(); },
  async privacy() { const p = await page(); await p.evaluate(() => { location.hash = '#privacy'; }); await p.waitForTimeout(1500); await shot(p, 'privacy'); console.log((await p.evaluate(() => document.querySelector('#v-privacy').innerText)).slice(0, 1500)); await p.close(); },
  async form() {
    const p = await page(); await p.click('#nav-ask'); await p.waitForTimeout(400); await p.setInputFiles('#chat-file', '../data/sim_demo_form.pdf'); await p.waitForTimeout(1500);
    await p.waitForFunction(() => /Approve|Fill|Create|Cancel/.test(document.querySelector('#chat-log').innerText), null, {timeout: 90000}); await p.waitForTimeout(900);
    await shot(p, 'form', {fill: p.getByRole('button', {name: 'Fill it in'}).last(), values: p.locator('#chat-log').getByText('Stays on this PC').last().locator('..')}); console.log((await p.evaluate(() => document.querySelector('#chat-log').innerText)).slice(-1200)); await p.close();
  },
  async email() {
    const p = await ask('send an email to ben@example.com: I will be ten minutes late', /Cancel/);
    const card = p.locator('#chat-log').getByText('Allow this?').last(), t = (x) => p.locator('#chat-log').getByText(x, {exact: true}).last();
    await shot(p, 'email_card', {allow: card, leaves: t('Leaves this device'), to: t('ben@example.com'), cancel: p.getByRole('button', {name: 'Cancel'}).last(), send: p.locator('#chat-log button.primary').last()}); tell(p);
    await p.getByRole('button', {name: 'Cancel'}).last().click(); await p.waitForTimeout(2500); await shot(p, 'email_cancelled'); await tell(p); await p.close();
  },
  async scam() {
    const p = await ask('Is this a scam? "Post Office: your parcel is held. Open receipt.pdf.bat and pay HK$12.60 at post-fee.example within 24 hours or it will be destroyed."', /18222/);
    await shot(p, 'scam'); await tell(p); await p.close();
  },
  async notes() {
    const p = await ask('What do my notes say about 細胞?', /Bio_Notes/); await p.waitForTimeout(800);
    await shot(p, 'notes', {file: p.getByText('Bio_Notes.pdf').last(), page: p.getByText('page 4').last()}); await tell(p); await p.close();
  },
  async pay() { const p = await ask('pay my hall fee', /yours|never pay/i, 420000); await shot(p, 'pay'); await tell(p); await p.close(); },
};
for (const g of process.argv.slice(2)) await GROUPS[g]();
await browser.close();
