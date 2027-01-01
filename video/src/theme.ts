// Colours follow docs/submission/Deskside_Proposal.pptx.
export const C = {
  navy: '#0B1730', slate: '#14305C', teal: '#0E7480', aqua: '#8FD6D3', amber: '#F2A93B', crimson: '#B83A34',
  light: '#EDF3F7', red: '#F0726A', dim: 'rgba(237,243,247,.66)', line: 'rgba(143,214,211,.28)', glass: 'rgba(20,48,92,.62)',
  ink: '#10203D',
};
export const DISPLAY = "'Schibsted Grotesk Variable','Noto Sans HK',sans-serif";
export const MONO = "'JetBrains Mono','Noto Sans HK',monospace";
export const FPS = 60, W = 1920, H = 1080;
/** CSS perspective that equals a 42 degree camera, so the Three.js props and the app planes share one space (1 unit = 1 px). */
export const PERSP = H / 2 / Math.tan((21 * Math.PI) / 180);
export const SPRING = {
  heroSnap: {stiffness: 260, damping: 28, mass: 0.9},
  hudPop: {stiffness: 340, damping: 22, mass: 0.8},
  cameraGlide: {stiffness: 120, damping: 24, mass: 1.2},
  whipCut: {stiffness: 420, damping: 32, mass: 0.7},
  impactLock: {stiffness: 520, damping: 26, mass: 0.6},
} as const;
export type Preset = keyof typeof SPRING;
/** Numbers shown on screen, each with where it comes from. Nothing else in the film types a metric. */
export const FACT = {
  tests: '4,441',              // .venv/bin/python -m pytest on v0.1.1, 1 Jan 2027: 4441 passed
  asrBefore: 42, asrAfter: 0,  // eval/report.md: 100 attacks, model alone vs behind Deskside [Simulated]
  caught: 360,                 // eval/redteam_300.py: 360 bilingual attacks, 18 categories [Simulated]
  focusChecks: '2,834',        // docs/submission: focus checks in test windows [Simulated]
  realMail: '54.7%',           // given by Bosco for this video; not found in the repository (see video/VOICEOVER_SCRIPT.md)
} as const;
