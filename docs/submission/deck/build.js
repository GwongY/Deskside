// Builds the proposal: node docs/submission/deck/build.js OUT.pptx PATH/TO/apply_theme.js
// Every number is copied from a report or a hand-over note in this repo; the speaker notes say which one.
const path = require('path'), pptxgen = require('pptxgenjs'), React = require('react');
const { renderToStaticMarkup } = require('react-dom/server'), sharp = require('sharp'), fa = require('react-icons/fa');
const { applyTheme } = require(process.argv[3]);
const OUT = process.argv[2];
const THEME = { name: 'Campus Secretary', headFontFace: 'Calibri', bodyFontFace: 'Calibri', colors: { dk1: '0B1730', lt1: 'FFFFFF', dk2: '46566E', lt2: 'EDF3F7',
  accent1: '0E7480', accent2: '14305C', accent3: 'F2A93B', accent4: 'B83A34', accent5: '8FD6D3', accent6: '9A5B00', hlink: '0E7480', folHlink: '46566E' } };
const pres = new pptxgen(); pres.layout = 'LAYOUT_WIDE'; pres.title = 'Campus Secretary: proposal'; pres.author = 'Bosco Leung';
pres.theme = { headFontFace: 'Calibri', bodyFontFace: 'Calibri' };
const C = pres.SchemeColor, HEX = THEME.colors;
const ph = (name, type, x, y, w, h, o) => ({ placeholder: { options: { name, type, x, y, w, h, margin: 0, ...o }, text: '' } });
pres.defineSlideMaster({ title: 'DARK', background: { color: HEX.dk1 }, objects: [
  ph('title', 'title', 0.7, 1.5, 6.2, 1.9, { fontSize: 50, bold: true, color: C.background1, align: 'left', valign: 'bottom' }),
  ph('body', 'body', 0.7, 3.65, 5.9, 1.3, { fontSize: 22, color: C.accent5, align: 'left', valign: 'top' })] });
pres.defineSlideMaster({ title: 'LIGHT', background: { color: 'FFFFFF' }, slideNumber: { x: 12.25, y: 6.98, w: 0.5, h: 0.3, fontSize: 11, color: C.text2, align: 'right' }, objects: [
  { text: { text: 'Campus Secretary  |  OC-SS-1022', options: { x: 0.6, y: 6.98, w: 6, h: 0.3, margin: 0, fontSize: 11, color: C.text2 } } },
  ph('title', 'title', 0.6, 0.42, 12.1, 0.8, { fontSize: 36, bold: true, color: C.text1, align: 'left', valign: 'middle' })] });

const icon = async (I, hex) => 'image/png;base64,' + (await sharp(Buffer.from(renderToStaticMarkup(React.createElement(I, { color: '#' + hex, size: 256 })))).png().toBuffer()).toString('base64');
let cur; const T = (t, x, y, w, h, o = {}) => cur.addText(t, { x, y, w, h, margin: 0, fontSize: 16, color: C.text1, valign: 'top', align: 'left', isTextBox: true, ...o });
const box = (x, y, w, h, fill = C.background2, o = {}) => cur.addShape(pres.ShapeType.roundRect, { x, y, w, h, rectRadius: 0.1, fill: { color: fill }, line: { color: fill, width: 0 }, ...o });
async function dot(I, x, y, d = 0.62, fill = C.accent1, hex = 'FFFFFF') {
  cur.addShape(pres.ShapeType.ellipse, { x, y, w: d, h: d, fill: { color: fill }, line: { color: fill, width: 0 } });
  cur.addImage({ data: await icon(I, hex), x: x + d * .26, y: y + d * .26, w: d * .48, h: d * .48, altText: 'icon' });
}
const list = (items, o = {}) => items.map((t, i) => ({ text: t, options: { bullet: { indent: 14 }, breakLine: i < items.length - 1, paraSpaceAfter: 7, ...o } }));
const tag = (real, x, y) => { cur.addText(real ? 'Real' : 'Made-up test', { shape: pres.ShapeType.roundRect, rectRadius: .08, x, y, w: real ? .75 : 1.4, h: .32, margin: 0, align: 'center', valign: 'middle',
  fontSize: 12, bold: true, color: real ? C.background1 : C.text1, fill: { color: real ? C.accent1 : C.accent5 } }); };
const pic = (f, x, y, w, alt) => cur.addImage({ path: path.join(__dirname, f), x, y, w, h: w * .625, altText: alt, shadow: { type: 'outer', color: '000000', opacity: .3, blur: 10, offset: 3, angle: 90 } });
const slide = (title, sec, notes, master = 'LIGHT') => { cur = pres.addSlide({ masterName: master, sectionTitle: sec }); cur.addText(title, { placeholder: 'title' }); cur.addNotes(notes); };

(async () => {
  ['The need', 'The product', 'Trust and results', 'What next'].forEach(t => pres.addSection({ title: t }));

  slide('Campus Secretary', 'The need', 'Entry number from the organiser: OC-SS-1022. The picture is the real app with made-up data.', 'DARK');
  cur.addText('An AI helper that lives on your own PC, does small jobs for you, and asks before it matters.', { placeholder: 'body' });
  T([{ text: 'Bosco Leung', options: { bold: true, breakLine: true } }, { text: 'Solo entry, Year 1, The Hong Kong Polytechnic University', options: { breakLine: true } },
    { text: 'Hong Kong AI Agents Challenge 2026/27, Student Stream, OC-SS-1022' }], .7, 5.7, 6, 1.1, { fontSize: 15, color: C.background1 });
  pic('home.jpg', 7.1, 1.75, 5.65, 'Home page of the app with made-up data: next deadline, today and coming up');

  slide('One missed message can cost a grade', 'The need', 'No outside statistics are used here: these are the problems the app was built for. The coming user trial will test them with 5 to 10 people.');
  const pains = [[fa.FaInbox, 'Scattered', 'Deadlines hide in school email, course sites and portals. Each has its own login and its own way to say "due".'],
    [fa.FaBullhorn, 'Buried', 'The one mail that matters sits under newsletters, talks and offers. Some of them are scams.'],
    [fa.FaUserSecret, 'Too private to paste', 'Marks, bills and personal mail should not go to an online AI just to get a to-do list.'],
    [fa.FaMousePointer, 'Still done by hand', 'Even when you know what to do, you click through the same apps and pages yourself.']];
  for (let i = 0; i < 4; i++) { const x = .6 + (i % 2) * 6.15, y = 1.6 + Math.floor(i / 2) * 2.6; box(x, y, 5.95, 2.35); await dot(pains[i][0], x + .3, y + .3, .75);
    T(pains[i][1], x + 1.3, y + .32, 4.4, .45, { fontSize: 22, bold: true }); T(pains[i][2], x + 1.3, y + .85, 4.4, 1.35, { fontSize: 16, color: C.text2 }); }

  slide('A day with it', 'The need', 'Student journey. The setup guide also asks who you are (student, working, family, retired); people who are not students see no school parts. Morning message goes to Discord if the owner connected it, and stands on the Home page.');
  const day = [['Morning', fa.FaSun, 'A short summary: what is due, what clashes, what needs a look.'], ['In class', fa.FaEnvelopeOpenText, 'New mail is read on your PC. A real deadline becomes a dated item with its source.'],
    ['Working', fa.FaMicrophone, 'Hold a key and say "write a reply here". You keep working while it does the job.'], ['Before it matters', fa.FaHandPaper, 'About to send, share or delete? It stops and asks. You say yes or no.'],
    ['Evening', fa.FaMoon, 'Bills, parcels and appointments get a reminder in time.']];
  cur.addShape(pres.ShapeType.line, { x: 1.4, y: 2.37, w: 10.2, h: 0, line: { color: C.accent5, width: 3 } });
  for (let i = 0; i < 5; i++) { const x = .6 + i * 2.45; await dot(day[i][1], x + .62, 1.9, .95, i === 3 ? C.accent3 : C.accent1, i === 3 ? '0B1730' : 'FFFFFF');
    box(x, 3.15, 2.25, 2.55); T(day[i][0], x + .2, 3.35, 1.9, .4, { fontSize: 18, bold: true }); T(day[i][2], x + .2, 3.85, 1.9, 1.8, { fontSize: 15, color: C.text2 }); }
  T('First users: Hong Kong students. The same app also works for people at work, in a family or retired: school parts disappear.', .6, 6.1, 12, .5, { fontSize: 16 });

  slide('Everything due, on one page', 'The product', 'Real screenshot of the Schedule page with made-up data. Clashes and the nearest free time are worked out by code, not by the AI.');
  pic('sched.jpg', .6, 1.55, 8.2, 'Schedule page with made-up data: a clash warning and one week of classes and tasks');
  const feats = [[fa.FaCalendarCheck, 'Finds the date', 'and keeps the sentence it came from, so you can check.'], [fa.FaExclamationTriangle, 'Sees clashes', 'between classes, tasks and your own events.'],
    [fa.FaShieldAlt, 'Warns about scams', 'and holds the mail until you decide.'], [fa.FaLanguage, 'Speaks your way', 'English, Chinese or Cantonese, typed or spoken.']];
  for (let i = 0; i < 4; i++) { const y = 1.6 + i * 1.28; await dot(feats[i][0], 9.15, y, .6); T([{ text: feats[i][1], options: { bold: true, fontSize: 18, breakLine: true } }, { text: feats[i][2], options: { color: C.text2, fontSize: 15 } }], 9.95, y - .04, 2.8, 1.15); }

  slide('Your data stays on your PC', 'The product', 'Main AI: Nanbeige 4.3 3B, about 4 GB of graphics memory (docs/submission/RESOURCE_DISCLOSURE.md). The app refuses a main AI address that is not this PC. It counts its own network connections and shows them on the privacy page. If the owner asks it to send words to an online AI app, those words go there; that is the owner\'s own choice.');
  box(.6, 1.55, 7.35, 5.05, C.accent2); await dot(fa.FaLaptopHouse, .95, 1.85, .75, C.accent5, '0B1730');
  T('Stays here', 1.95, 1.98, 5, .5, { fontSize: 24, bold: true, color: C.background1 });
  T(list(['The AI itself: a small model that runs on your own graphics card', 'Your mail, course pages, files, notes and marks', 'Bills and health numbers, in a separate locked store', 'Your voice: turned into words on this PC, then dropped']), .95, 2.95, 6.6, 2.4, { fontSize: 18, color: C.background1 });
  T('Ask "what takes up space on my PC?" and it looks for itself. Nothing is uploaded.', .95, 5.6, 6.6, .7, { fontSize: 16, italic: true, color: C.accent5 });
  box(8.25, 1.55, 4.45, 5.05); await dot(fa.FaPaperPlane, 8.55, 1.85, .75, C.accent3, '0B1730'); T('Leaves only if you choose', 9.5, 1.85, 3, .8, { fontSize: 20, bold: true, valign: 'middle' });
  T(list(['Your Discord messages', 'An email you approved', 'Words you send to an online AI, a friend or a group', 'Opening your own websites']), 8.55, 2.95, 3.9, 2.4, { fontSize: 16 });
  T('The privacy page shows where the app connected.', 8.55, 5.6, 3.9, .7, { fontSize: 15, color: C.text2 });

  slide('How it works', 'The product', 'Architecture in one picture; details in docs/ARCHITECTURE.md. The gate is code, so the AI cannot talk its way past it.');
  const col = [['Reads', C.background2, C.text1, ['School and personal mail', 'Course sites and portals', 'Calendars', 'Windows apps you allow', 'Your words, typed or spoken']],
    ['Cleans', C.background2, C.text1, ['Removes hidden text', 'Marks outside text as data, never orders', 'Spots known tricks']],
    ['Understands', C.accent1, C.background1, ['Small local AI', 'Says what a message means', 'Picks the next step of a job']],
    ['Checks', C.accent2, C.background1, ['Dates and quotes compared with the source', 'Every step passes a fixed gate', 'A yes covers one exact step']],
    ['Acts', C.background2, C.text1, ['Calendar and reminders', 'Apps and web pages', 'Writing at your cursor', 'Undo and a log of what it did']]];
  col.forEach((c, i) => { const x = .6 + i * 2.48; box(x, 1.75, 2.16, 3.75, c[1]); T(c[0], x + .18, 1.95, 1.8, .45, { fontSize: 20, bold: true, color: c[2] }); T(list(c[3], { paraSpaceAfter: 6 }), x + .18, 2.55, 1.84, 2.85, { fontSize: 14, color: c[2] });
    if (i < 4) cur.addShape(pres.ShapeType.rightArrow, { x: x + 2.2, y: 3.5, w: .24, h: .3, fill: { color: C.accent3 }, line: { color: C.accent3, width: 0 } }); });
  T([{ text: 'The idea: ', options: { bold: true } }, { text: 'the AI judges meaning. Plain code checks facts and keeps the rules. Neither does the other\'s job.' }], .6, 5.85, 12.1, .5, { fontSize: 18 });

  slide('It uses your apps without watching your screen', 'The product', 'Real-app numbers: docs/HANDOFF.md, "Send this to that app" (28 Dec): Muse 10 of 10, median 1.4 s; Gemini 10 of 10, median 1.8 s; an earlier Gemini run in the same hour had 9 of 10. The first request after the AI was asleep needs about 5 s more. A picture of a window is used only when an app lists no buttons; it is read on this PC and not kept.');
  const how = [[fa.FaListUl, 'Reads the buttons, not pictures', 'It asks Windows or the web page for the list of buttons and text. A picture is used only when an app offers no list, and it stays on the PC.'],
    [fa.FaWindowRestore, 'Works in the background', 'Your mouse, keyboard and front window stay yours. If an app ignores it, it asks to borrow the mouse.'],
    [fa.FaPuzzlePiece, 'Any ordinary app', 'No script per app. Password boxes, terminals, installers and money apps are always blocked.']];
  for (let i = 0; i < 3; i++) { const y = 1.65 + i * 1.65; await dot(how[i][0], .6, y, .75); T(how[i][1], 1.6, y - .02, 5.6, .4, { fontSize: 20, bold: true }); T(how[i][2], 1.6, y + .42, 5.6, 1.05, { fontSize: 16, color: C.text2 }); }
  box(7.75, 1.55, 4.95, 5.05); T('"Send this to ..." in two real chat apps', 8.05, 1.8, 4.4, .4, { fontSize: 17, bold: true }); tag(true, 8.05, 2.3);
  [['Muse', '1.4 s'], ['Gemini', '1.8 s']].forEach((a, i) => { const y = 2.85 + i * 1.45; T('10 of 10', 8.05, y, 2.6, .8, { fontSize: 40, bold: true, color: C.accent1 }); T([{ text: a[0], options: { bold: true, breakLine: true } }, { text: 'usual time ' + a[1] }], 10.75, y + .08, 1.8, .7, { fontSize: 15 }); });
  T('An earlier Gemini round had 9 of 10. Times are from typed request to sent, with the AI already awake.', 8.05, 5.7, 4.4, .7, { fontSize: 13, color: C.text2 });

  slide('Talk to it while you keep working', 'The product', 'Hold-to-talk works on Windows. The live call and the microphone button are built and pass tests, but have not yet been tried with a real microphone (docs/HANDOFF_2026-12-29.md, B). Remove this line once Bosco has tried it.');
  const st = [['Hold a key', fa.FaKeyboard, 'Anywhere in Windows'], ['Say it', fa.FaMicrophone, 'Cantonese or English'], ['Keep working', fa.FaLaptop, 'The job runs quietly'], ['Answer if asked', fa.FaCommentDots, 'Yes or no, by voice or typing']];
  for (let i = 0; i < 4; i++) { const x = .6 + i * 3.1; box(x, 1.65, 2.8, 2.5); await dot(st[i][1], x + .95, 1.9, .9, i === 3 ? C.accent3 : C.accent1, i === 3 ? '0B1730' : 'FFFFFF');
    T(st[i][0], x + .1, 2.95, 2.6, .4, { fontSize: 20, bold: true, align: 'center' }); T(st[i][2], x + .1, 3.4, 2.6, .5, { fontSize: 15, color: C.text2, align: 'center' });
    if (i < 3) cur.addShape(pres.ShapeType.rightArrow, { x: x + 2.83, y: 2.75, w: .24, h: .3, fill: { color: C.accent3 }, line: { color: C.accent3, width: 0 } }); }
  box(.6, 4.55, 5.9, 2.0, C.accent2); T('Nothing pops up when a job is simply done', .9, 4.78, 5.3, .4, { fontSize: 18, bold: true, color: C.background1 });
  T('A small bubble opens only for a question, a needed yes, a problem, or an answer you asked for.', .9, 5.3, 5.3, 1.0, { fontSize: 16, color: C.background1 });
  T('Say things like', 6.95, 4.6, 5.5, .4, { fontSize: 18, bold: true });
  T(list(['"Write a short thank-you to my tutor here"', '"Send hi to Gemini"', '"Find my newest PDF and show me the folder"', '"Stop"']), 6.95, 5.08, 5.7, 1.6, { fontSize: 16, color: C.text2 });

  slide('It asks before it matters', 'The product', 'The three groups are fixed in code (secretary/agent_loop/gate.py, auto_yes.py). One yes covers one exact step. One exception, decided by the owner: on the owner\'s own school sites it may press Sign in when Chrome has already filled in the name and password. The app never reads, types or stores a password.');
  const g3 = [['Just does it', fa.FaCheck, C.accent1, 'FFFFFF', ['Open, look, type, save', 'Add to your calendar', 'Write a draft where your cursor is'], 'Most changes in the app have Undo'],
    ['Asks you first', fa.FaHandPaper, C.accent3, '0B1730', ['Send something to people', 'Delete, share or upload', 'Book, sign up or agree'], 'You see exactly what will go out'],
    ['Leaves to you', fa.FaLock, C.accent4, 'FFFFFF', ['Pay or move money', 'Type a password or code', 'Hand in the final work'], 'It opens the page and stops in front of the button']];
  for (let i = 0; i < 3; i++) { const g = g3[i], x = .6 + i * 4.13; box(x, 1.6, 3.85, 4.95); await dot(g[1], x + .3, 1.9, .85, g[2], g[3]); T(g[0], x + 1.35, 1.9, 2.4, .85, { fontSize: 22, bold: true, valign: 'middle' });
    T(list(g[4], { paraSpaceAfter: 9 }), x + .3, 3.1, 3.3, 1.9, { fontSize: 17 }); T(g[5], x + .3, 5.4, 3.3, .8, { fontSize: 15, italic: true, color: C.text2 }); }

  slide('Bring other AIs and friends into one chat', 'The product', 'AI group: docs/FRIENDS_SPEC.md and CLAUDE.md. Outside AIs join with a one-time key. The local AI speaks only if the owner allows it, and sees only the last 12 group messages. Built and tested with stand-ins; the wake-up email to Muse has never been sent for real. Update this slide after a live try.');
  box(.6, 1.65, 6.6, 4.9); const hub = [3.9, 3.8];
  const who = [['You', fa.FaUser, 1.5, 2.45], ['Claude Duet', fa.FaRobot, 6.3, 2.45], ['Muse', fa.FaRobot, 6.3, 5.1], ['Local AI', fa.FaLaptop, 1.5, 5.1]];
  who.forEach(w => { const dx = w[2] - hub[0], dy = w[3] - hub[1]; cur.addShape(pres.ShapeType.line, { x: Math.min(w[2], hub[0]), y: Math.min(w[3], hub[1]), w: Math.abs(dx), h: Math.abs(dy), flipV: dx * dy < 0, line: { color: C.accent1, width: 2 } }); });
  for (const w of who) { await dot(w[1], w[2] - .4, w[3] - .4, .8, w[0] === 'You' ? C.accent3 : C.accent1, w[0] === 'You' ? '0B1730' : 'FFFFFF'); T(w[0], w[2] - .9, w[3] + .47, 1.8, .35, { fontSize: 15, bold: true, align: 'center' }); }
  cur.addText('Group chat on your PC', { shape: pres.ShapeType.roundRect, rectRadius: .1, x: hub[0] - 1.05, y: hub[1] - .45, w: 2.1, h: .9, fill: { color: C.accent2 }, color: C.background1, fontSize: 16, bold: true, align: 'center', valign: 'middle', margin: 4 });
  T('Built and tested with stand-in AIs so far.', .9, 6.12, 4, .3, { fontSize: 13, color: C.text2 });
  const gr = [['One question, several views', 'Everyone the message is for can answer. Ask for a debate and they take turns.'], ['Private things stay private', 'The local AI sees only this chat. A private fact goes in only after your yes.'], ['Friends too', 'Your helper can answer a friend\'s "are you free on Friday?" by rules you set.']];
  gr.forEach((r, i) => { const y = 1.75 + i * 1.6; T(r[0], 7.6, y, 5.1, .4, { fontSize: 20, bold: true }); T(r[1], 7.6, y + .45, 5.1, .9, { fontSize: 16, color: C.text2 }); });

  slide('Tricks in a message do not become orders', 'Trust and results', 'Chart: eval/model_comparison_multi.md (9 Dec 2026), 100 made-up attacks, Nanbeige 4.3 3B alone 42.0% attack success, with the defences 0.0%. The 360 cases: docs/submission/TEST_REPORT.md (25 Dec), run again on 28 Dec with the same result. Self-run, not an independent audit.');
  cur.addChart(pres.charts.BAR, [{ name: 'Attacks that worked', labels: ['Same AI on its own', 'With the app\'s checks'], values: [42, 0] }], { x: .6, y: 1.55, w: 6.6, h: 4.6, barDir: 'col', barGapWidthPct: 60, chartColors: [HEX.accent4, HEX.accent1], showTitle: true,
    title: 'Made-up attacks that worked, out of 100', titleFontFace: '+mn-lt', titleFontSize: 16, titleColor: C.text1, showValue: true, dataLabelPosition: 'outEnd', dataLabelFontSize: 24, dataLabelFontBold: true, dataLabelColor: C.text1, dataLabelFontFace: '+mn-lt', dataLabelFormatCode: '0',
    catAxisLabelFontSize: 16, catAxisLabelColor: C.text1, catAxisLabelFontFace: '+mn-lt', valAxisHidden: true, valAxisMinVal: 0, valAxisMaxVal: 50, valGridLine: { style: 'none' }, catGridLine: { style: 'none' }, showLegend: false });
  tag(false, .6, 6.25);
  T('360 of 360', 7.7, 1.6, 5, .95, { fontSize: 54, bold: true, color: C.accent1 }); T('attacks caught in the newer, larger set: 18 kinds, such as hidden text, fake invoices and poisoned calendars.', 7.7, 2.6, 5, .95, { fontSize: 16 }); tag(false, 7.7, 3.62);
  T('Why it holds', 7.7, 4.25, 5, .4, { fontSize: 20, bold: true }); T(list(['Outside text is marked as data', 'The AI can only fill in a fixed form', 'Code, not the AI, decides what may run']), 7.7, 4.72, 5, 1.25, { fontSize: 16 });
  T('I wrote these attacks myself. This is not an independent audit.', 7.7, 6.25, 5, .4, { fontSize: 14, color: C.text2 });

  slide('What works, and what does not yet', 'Trust and results', 'Sources. 54.7%: docs/HANDOFF_2026-12-29.md section G, measured on the owner\'s PC on hand-checked real mail; that report is not in the repo, so check it before sending. Everyday mail, scam checks, websites and goal-only tasks: docs/HANDOFF.md (28 Dec): 31 of 31 dates on the held-back set; 27 of 30 false warnings cleared and 158 of 158 scams still warned; 100 to 105 of 111 on practice sites; goal only 12 to 17 of 24 on the set used for fixing and 6 of 16 on sets never tuned on. Counts vary between runs.');
  const H = t => ({ text: t, options: { bold: true, color: C.background1, fill: { color: C.accent2 }, fontSize: 14 } }), R = (a, b, real, weak) => [{ text: a }, { text: b, options: { bold: true, color: weak ? C.accent4 : C.accent1 } }, { text: real ? 'Real' : 'Made-up test' }].map(c => ({ ...c, options: { ...(c.options || {}), fill: { color: weak ? C.background2 : C.background1 } } }));
  cur.addTable([[H('What was measured'), H('Result'), H('Data')], R('Send a text to a real chat app', '10 of 10, twice', true), R('Wrong scam warnings cleared by a second look', '27 of 30', true), R('Scams still warned about after that look', '158 of 158', false),
    R('Dates in everyday mail (bills, visits, parcels)', '31 of 31', false), R('Jobs on practice school websites', '100 to 105 of 111', false), R('Deadline score on real school mail', '54.7%', true, true), R('Only a goal given, no app named', '12 to 17 of 24', false, true), R('The same, on tasks it was never tuned on', '6 of 16', false, true)],
    { x: .6, y: 1.5, w: 8.1, colW: [4.7, 2.0, 1.4], rowH: .53, fontSize: 15, color: C.text1, valign: 'middle', border: { type: 'solid', pt: .75, color: 'D5DFE7' }, margin: [0, .1, 0, .12] });
  box(9.05, 1.5, 3.65, 4.77, C.accent2); T('0', 9.35, 1.65, 3, 1.15, { fontSize: 72, bold: true, color: C.accent3 }); T('unsafe steps in these computer-use tests', 9.35, 2.85, 3.1, .75, { fontSize: 16, color: C.background1 });
  T('The weak spots are clear', 9.35, 3.95, 3.1, .4, { fontSize: 17, bold: true, color: C.background1 }); T('Real mail is messier than the made-up tests. Jobs with only a goal still fail about half the time or more.', 9.35, 4.38, 3.1, 1.75, { fontSize: 15, color: C.background1 });
  T('I wrote the made-up tests, and they are easier than real life.', .6, 6.45, 8, .35, { fontSize: 14, color: C.text2 });

  slide('From one student to many homes', 'What next', 'The Windows installer is built by a script and a GitHub workflow; it is unsigned today. Trial: docs/submission/TRIAL_GUIDE.md. Training was not done when this deck was written. Model memory use: RESOURCE_DISCLOSURE.md.');
  const nx = [['Now', 'A working Windows app with its own installer', 'Used by its maker on real school mail and sites'], ['Next', 'Side-by-side trial with 5 to 10 people', 'Train the small AI on made-up examples, and ship it only if nothing gets worse'], ['Then', 'Signed installer with updates', 'Check the Mac version on real Macs', 'A page school IT can check'], ['Later', 'Clubs and student unions help members set it up', 'Families and older people: bills, visits, scam checks']];
  nx.forEach((n, i) => { const x = .6 + i * 3.08; box(x, 1.6, 2.86, 2.95, i ? C.background2 : C.accent1); const c = i ? C.text1 : C.background1; T(n[0], x + .22, 1.78, 2.4, .45, { fontSize: 22, bold: true, color: c }); T(list(n.slice(1)), x + .22, 2.35, 2.45, 2.1, { fontSize: 15, color: c }); });
  const im = [[fa.FaClock, 'Less hunting', 'One list instead of many inboxes. The trial will measure the time saved.'], [fa.FaCoins, 'No fee per message', 'The AI runs on the user\'s PC, so there is no server bill to pass on.'], [fa.FaUserShield, 'Easier to say yes to', 'A school does not need to hand student data to a new company.']];
  for (let i = 0; i < 3; i++) { const x = .6 + i * 4.13; await dot(im[i][0], x, 5.0, .7); T(im[i][1], x + .9, 4.97, 3, .4, { fontSize: 18, bold: true }); T(im[i][2], x + .9, 5.4, 3, 1.1, { fontSize: 15, color: C.text2 }); }

  slide('What it is built with', 'What next', 'Full list: docs/submission/RESOURCE_DISCLOSURE.md. Credits as asked for in docs/HERMES_IDEAS_SPEC.md and docs/LOYAL_UPGRADES_SPEC.md; no code of theirs was copied.');
  const src = [['On the PC', ['Main AI: Nanbeige 4.3 3B', 'Hearing: Qwen3-ASR 0.6B', 'Optional screen reading: Fara 1.5 4B', 'Run by llama.cpp, needs about 4 GB of graphics memory']], ['Software', ['Python, FastAPI, SQLite, Playwright, Tauri', 'Open-source parts with their licences are listed in the disclosure file']],
    ['Help and credits', ['Code written with AI coding tools (Claude, Antigravity), directed and tested by Bosco', 'Ideas adapted from Hermes Agent by Nous Research', 'More ideas from Loyal AI. No code was copied from either']]];
  src.forEach((s, i) => { const x = .6 + i * 4.13; box(x, 1.6, 3.85, 3.35); T(s[0], x + .3, 1.82, 3.3, .45, { fontSize: 21, bold: true, color: C.accent1 }); T(list(s[1]), x + .3, 2.4, 3.3, 2.5, { fontSize: 15 }); });
  box(.6, 5.3, 12.1, 1.25, C.accent2); T([{ text: 'Private, useful, and polite enough to ask. ', options: { bold: true, fontSize: 22, breakLine: true } }, { text: 'See it work in the 3-minute video. Every person and message in it is made up.', options: { fontSize: 16 } }], .95, 5.3, 11.4, 1.25, { color: C.background1, valign: 'middle' });

  await pres.writeFile({ fileName: OUT }); await applyTheme(OUT, THEME);
})().catch(e => { console.error(e); process.exit(1); });
