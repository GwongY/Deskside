import {createContext, CSSProperties, ReactNode, useContext, useMemo} from 'react';
import {AbsoluteFill, Audio, Easing, Sequence, interpolate, spring, staticFile, useCurrentFrame} from 'remotion';
import {ThreeCanvas} from '@remotion/three';
import * as THREE from 'three';
import {C, FPS, H, MONO, PERSP, Preset, SPRING, W} from '../theme';
import {SceneTiming} from '../timing';

// ---------- time ----------
/** One scene's clock. Cue times are seconds from the scene's first frame, found in the recorded voice. */
type Clock = {c: Record<string, number>; len: number; at: number; index: number};
const Ctx = createContext<Clock>({c: {}, len: 10, at: 0, index: 0});
export const SceneClock = ({timing, lead, len, at, index, children}: {timing: SceneTiming; lead: number; len: number; at: number; index: number; children: ReactNode}) => {
  const value = useMemo(() => ({c: Object.fromEntries(Object.entries(timing.cues).map(([k, v]) => [k, v + lead])), len, at, index}), [timing, lead, len, at, index]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
};
export const useClock = () => { const k = useContext(Ctx), f = useCurrentFrame(); return {...k, t: f / FPS}; };

/** Spring from 0 to 1 that starts at second `at`. */
export const sp = (t: number, at: number, preset: Preset = 'heroSnap') =>
  t < at ? 0 : spring({frame: (t - at) * FPS, fps: FPS, config: SPRING[preset]});
/** Eased 0 to 1 between two moments. */
export const ease = (t: number, a: number, b: number, e = Easing.bezier(0.3, 0, 0.1, 1)) =>
  interpolate(t, [a, Math.max(b, a + 1e-3)], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp', easing: e});
/** Visible between a and b. */
export const vis = (t: number, a: number, b = 1e6, i = 0.25, o = 0.25) => ease(t, a, a + i) * (1 - ease(t, b - o, b, Easing.in(Easing.quad)));
export const mix = (a: number, b: number, k: number) => a + (b - a) * k;
/** Fixed noise: the same number for the same seed in every frame and on every machine. */
export const rnd = (n: number) => { const x = Math.sin(n * 127.1 + 311.7) * 43758.5453; return x - Math.floor(x); };

// ---------- camera ----------
export type Cam = {x: number; y: number; z: number; rx: number; ry: number; rz: number};
export type Key = Partial<Cam> & {at: number; p?: Preset};
const CAM0: Cam = {x: 0, y: 0, z: 1, rx: 0, ry: 0, rz: 0};
/** z is zoom: 1 shows planes at their real size. Each key adds its own spring, so moves that overlap stay smooth. */
export const camAt = (t: number, keys: Key[], drift = 1): Cam => {
  const out = {...CAM0, ...keys[0]} as Cam, last = {...out};
  for (const k of keys.slice(1)) {
    const s = sp(t, k.at, k.p ?? 'cameraGlide');
    for (const a of ['x', 'y', 'z', 'rx', 'ry', 'rz'] as const) if (k[a] !== undefined) { out[a] += (k[a]! - last[a]) * s; last[a] = k[a]!; }
  }
  out.x += Math.sin(t * 0.55) * 5 * drift; out.y += Math.cos(t * 0.43) * 4 * drift; out.ry += Math.sin(t * 0.37) * 0.5 * drift;
  return out;
};
const dolly = (c: Cam) => PERSP * (1 - 1 / c.z);

/** DOM planes in 3D. Children are placed with <At>, (0,0) is the middle of the screen. */
export const Stage = ({cam, children, style}: {cam: Cam; children: ReactNode; style?: CSSProperties}) => (
  <AbsoluteFill style={{perspective: PERSP, perspectiveOrigin: '50% 50%', ...style}}>
    <div style={{position: 'absolute', left: W / 2, top: H / 2, width: 0, height: 0, transformStyle: 'preserve-3d',
      transform: `translateZ(${dolly(cam)}px) rotateX(${cam.rx}deg) rotateY(${cam.ry}deg) rotateZ(${cam.rz}deg) translate3d(${-cam.x}px,${-cam.y}px,0)`}}>{children}</div>
  </AbsoluteFill>
);
export const At = ({x = 0, y = 0, z = 0, rx = 0, ry = 0, rz = 0, s = 1, o = 1, w, h, children, style}:
  {x?: number; y?: number; z?: number; rx?: number; ry?: number; rz?: number; s?: number; o?: number; w?: number; h?: number; children?: ReactNode; style?: CSSProperties}) =>
  o <= 0.001 ? null : (
    <div style={{position: 'absolute', width: w ?? 'max-content', height: h, left: 0, top: 0, opacity: o, transformOrigin: '50% 50%', transformStyle: 'preserve-3d',
      transform: `translate3d(${x}px,${y}px,${z}px) translate(-50%,-50%) rotateX(${rx}deg) rotateY(${ry}deg) rotateZ(${rz}deg) scale(${s})`, ...style}}>{children}</div>
  );

/** Three.js props that sit in the same space as the DOM planes: 1 unit = 1 px, y goes up. */
export const Props3D = ({cam, children, style}: {cam: Cam; children: ReactNode; style?: CSSProperties}) => {
  const r = Math.PI / 180;
  return (
    <AbsoluteFill style={{pointerEvents: 'none', ...style}}>
      <ThreeCanvas width={W} height={H} camera={{fov: 42, near: 5, far: 9000, position: [0, 0, PERSP]}} gl={{alpha: true, antialias: true}} flat>
        <ambientLight intensity={1.4} /><directionalLight position={[500, 900, 1200]} intensity={2.2} />
        <group position={[0, 0, dolly(cam)]}><group rotation={[-cam.rx * r, cam.ry * r, -cam.rz * r]}><group position={[-cam.x, cam.y, 0]}>{children}</group></group></group>
      </ThreeCanvas>
    </AbsoluteFill>
  );
};

// ---------- backdrop ----------
const FRAG = `uniform float t; uniform vec2 pan; uniform float dark; uniform vec3 tint; uniform float tintK; varying vec2 v;
float h(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float n(vec2 p){vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);return mix(mix(h(i),h(i+vec2(1,0)),f.x),mix(h(i+vec2(0,1)),h(i+vec2(1,1)),f.x),f.y);}
float fbm(vec2 p){return n(p)*.55+n(p*2.1+7.)*.3+n(p*4.3+3.)*.15;}
void main(){vec2 p=v-.5;p.x*=1.778;
 vec3 navy=vec3(.043,.090,.188),slate=vec3(.078,.188,.361),teal=vec3(.055,.455,.502);
 float r=length(p-vec2(.12,.16)-pan*.00006);
 vec3 c=mix(slate,navy,smoothstep(.0,1.05,r));
 float b=fbm(vec2(p.x*1.1+t*.018,p.y*2.6-t*.011)+pan*.0002);
 float band=smoothstep(.42,.86,b)*smoothstep(-.62,.34,p.y);
 c+=teal*band*.34;
 c=mix(c,tint,tintK*(.35+.65*smoothstep(1.1,.1,length(p))));
 c*=dark; c+=(h(v*vec2(1920.,1080.)+fract(t))-.5)*.012;
 gl_FragColor=vec4(c,1.);}`;
const Sky = ({time, cam, dark, tint, tintK}: {time: number; cam: Cam; dark: number; tint: string; tintK: number}) => {
  const m = useMemo(() => new THREE.ShaderMaterial({depthWrite: false, fragmentShader: FRAG, vertexShader: 'varying vec2 v;void main(){v=uv;gl_Position=vec4(position.xy,.999,1.);}',
    uniforms: {t: {value: 0}, pan: {value: new THREE.Vector2()}, dark: {value: 1}, tint: {value: new THREE.Color()}, tintK: {value: 0}}}), []);
  const c = tint.match(/\w\w/g)!.map((x) => parseInt(x, 16) / 255);
  m.uniforms.t.value = time; m.uniforms.pan.value.set(cam.x, -cam.y); m.uniforms.dark.value = dark; m.uniforms.tint.value.setRGB(c[0], c[1], c[2]); m.uniforms.tintK.value = tintK;
  return <mesh material={m} frustumCulled={false}><planeGeometry args={[2, 2]} /></mesh>;
};
/** The aurora behind everything, and a 24 px dot grid that moves at a quarter of the camera's speed. */
export const Backdrop = ({cam, dark = 1, tint = C.crimson, tintK = 0}: {cam: Cam; dark?: number; tint?: string; tintK?: number}) => {
  const {t, at} = useClock(), g = 24 * (1 + (cam.z - 1) * 0.25);
  return (
    <AbsoluteFill style={{background: C.navy}}>
      <ThreeCanvas width={W} height={H} flat linear><Sky time={at + t} cam={cam} dark={dark} tint={tint} tintK={tintK} /></ThreeCanvas>
      <AbsoluteFill style={{opacity: 0.17 * dark, backgroundImage: `radial-gradient(circle, ${C.aqua} 1.15px, transparent 1.6px)`, backgroundSize: `${g}px ${g}px`,
        backgroundPosition: `${W / 2 - cam.x * 0.25}px ${H / 2 - cam.y * 0.25}px`, WebkitMaskImage: 'radial-gradient(ellipse 75% 75% at 55% 45%, #000 20%, transparent 100%)'}} />
    </AbsoluteFill>
  );
};

// ---------- scene shell ----------
/** How a scene arrives and leaves. whip = fast pan with motion blur, dive = through the picture, cut = nothing. */
export type Move = 'whipX' | 'dive' | 'cut' | 'rise';
export const Shell = ({enter = 'cut', leave = 'cut', children}: {enter?: Move; leave?: Move; children: ReactNode}) => {
  const {t, len} = useClock(), IN = 0.36, OUT = 0.24;
  const a = 1 - ease(t, 0, IN, Easing.out(Easing.exp)), b = ease(t, len - OUT, len, Easing.in(Easing.cubic));
  let tr = '', blur = 0, o = 1;
  if (enter === 'whipX') { tr += ` translateX(${a * 1700}px)`; blur = Math.max(blur, a * 60); }
  if (enter === 'dive') { tr += ` scale(${1 - a * 0.35})`; o *= 1 - a; }
  if (enter === 'rise') { tr += ` translateY(${a * 260}px)`; o *= 1 - a; }
  if (leave === 'whipX') { tr += ` translateX(${-b * 1700}px)`; blur = Math.max(blur, b * 60); }
  if (leave === 'dive') { tr += ` scale(${1 + b * 1.6})`; o *= 1 - b; }
  if (leave === 'rise') { tr += ` translateY(${-b * 260}px)`; o *= 1 - b; }
  const on = blur > 0.8;
  return (
    <AbsoluteFill style={{transform: tr || undefined, opacity: o, filter: on ? 'url(#whip)' : undefined}}>
      {on && <svg width="0" height="0" style={{position: 'absolute'}}><filter id="whip" x="-10%" width="120%" y="0" height="100%"><feGaussianBlur stdDeviation={`${blur} 0`} /></filter></svg>}
      {children}
    </AbsoluteFill>
  );
};

// ---------- sound ----------
export const Sfx = ({n, at, v = 0.5, rate = 1}: {n: string; at: number; v?: number; rate?: number}) => (
  <Sequence from={Math.max(0, Math.round(at * FPS))} layout="none" name={`sfx ${n}`}><Audio src={staticFile(`sfx/${n}.mp3`)} volume={v} playbackRate={rate} /></Sequence>
);
export const mono = (size = 24, color = C.aqua, weight = 500): CSSProperties => ({fontFamily: MONO, fontSize: size, color, fontWeight: weight, letterSpacing: '-0.01em'});
