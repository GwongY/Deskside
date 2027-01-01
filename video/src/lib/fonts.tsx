import {useState, useEffect} from 'react';
import {continueRender, delayRender, staticFile} from 'remotion';
const FACES: [string, string, string][] = [
  ['Schibsted Grotesk Variable', 'schibsted-grotesk-latin-wght-normal.woff2', '400 900'], ['JetBrains Mono', 'jetbrains-mono-latin-500-normal.woff2', '500'],
  ['JetBrains Mono', 'jetbrains-mono-latin-700-normal.woff2', '700'], ['Noto Sans HK', 'NotoSansHK.woff2', '100 900'],
];
let loaded: Promise<unknown> | null = null;
/** Fonts come from public/fonts, so a render needs no internet. */
export const Fonts = () => {
  const [h] = useState(() => delayRender('fonts'));
  useEffect(() => {
    loaded ??= Promise.all(FACES.map(async ([family, file, weight]) => { const f = new FontFace(family, `url(${staticFile(`fonts/${file}`)}) format('woff2')`, {weight}); document.fonts.add(await f.load()); }));
    loaded.then(() => continueRender(h));
  }, [h]);
  return null;
};
