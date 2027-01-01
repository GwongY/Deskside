// Writes the clean voiceover text from src/script.ts: voiceover/sceneN.txt (any voice) and voiceover/elevenlabs/sceneN.txt.
import {mkdirSync, readFileSync, writeFileSync} from 'node:fs';
import {SCENES, spoken} from '../src/script.ts';
mkdirSync('voiceover/elevenlabs', {recursive: true});
for (const s of SCENES) {
  writeFileSync(`voiceover/${s.id}.txt`, spoken(s.text) + '\n');
  writeFileSync(`voiceover/elevenlabs/${s.id}.txt`, spoken(s.text, true) + '\n');
}
// The same words, in the document people read.
const DOC = 'VOICEOVER_SCRIPT.md', md = readFileSync(DOC, 'utf8'), [head, rest] = md.split('<!-- script:start -->'), tail = rest.split('<!-- script:end -->')[1];
const body = SCENES.map((s, i) => `### Scene ${i + 1}: ${s.title}\n\nFile: \`public/audio/${s.id}.mp3\`\n\n${spoken(s.text, true).split('\n').map((l) => `> ${l}`).join('\n>\n')}\n`).join('\n');
writeFileSync(DOC, `${head}<!-- script:start -->\n\n${body}\n<!-- script:end -->${tail}`);
