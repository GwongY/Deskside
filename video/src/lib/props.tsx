import {useMemo} from 'react';
import * as THREE from 'three';
import {C} from '../theme';
import {ease, mix, rnd} from './core';

const lines = (g: THREE.BufferGeometry, ang = 1) => new THREE.EdgesGeometry(g, ang);
const col = (c: string) => new THREE.Color(c);

/** Glowing wireframe box (the trust zone). k draws it in. */
export const WireBox = ({w, h, d, k, color = C.aqua, o = 0.9, y = 0, x = 0, z = 0, ry = 0}: {w: number; h: number; d: number; k: number; color?: string; o?: number; x?: number; y?: number; z?: number; ry?: number}) => {
  const bars = useMemo(() => {
    const out: {p: [number, number, number]; s: [number, number, number]}[] = [], t = 3.2;
    for (const a of [-1, 1]) for (const b of [-1, 1]) {
      out.push({p: [0, (a * h) / 2, (b * d) / 2], s: [w, t, t]}, {p: [(a * w) / 2, 0, (b * d) / 2], s: [t, h, t]}, {p: [(a * w) / 2, (b * h) / 2, 0], s: [t, t, d]});
    }
    return out;
  }, [w, h, d]);
  return k <= 0 ? null : <group position={[x, y, z]} rotation={[0, ry, 0]}>{bars.map((b, i) => (
    <group key={i} position={b.p}>
      <mesh scale={[b.s[0] > 9 ? b.s[0] * k : b.s[0], b.s[1] > 9 ? b.s[1] * k : b.s[1], b.s[2] > 9 ? b.s[2] * k : b.s[2]]}><boxGeometry /><meshBasicMaterial color={color} transparent opacity={o} /></mesh>
      <mesh scale={[b.s[0] > 9 ? b.s[0] * k : 16, b.s[1] > 9 ? b.s[1] * k : 16, b.s[2] > 9 ? b.s[2] * k : 16]}><boxGeometry /><meshBasicMaterial color={C.teal} transparent opacity={0.16 * o} blending={THREE.AdditiveBlending} depthWrite={false} /></mesh>
    </group>))}</group>;
};

/** Wireframe cloud made of spheres; shatter 0 to 1 throws its lines apart. */
export const Cloud = ({x = 0, y = 0, z = 0, s = 1, o = 1, shatter = 0, t, color = '#DCE9F5'}: {x?: number; y?: number; z?: number; s?: number; o?: number; shatter?: number; t: number; color?: string}) => {
  const base = useMemo(() => {
    const puffs: [number, number, number, number][] = [[0, 30, 0, 130], [-140, -10, 20, 95], [140, -6, 10, 105], [-60, 70, -20, 90], [75, 75, -10, 85], [-230, -45, 0, 60], [235, -45, 0, 62], [0, -35, 40, 110]];
    const all: number[] = [];
    for (const [px, py, pz, r] of puffs) {
      const a = lines(new THREE.IcosahedronGeometry(r, 2)).attributes.position.array;
      for (let i = 0; i < a.length; i += 6) {
        const m = [(a[i] + a[i + 3]) / 2 + px, (a[i + 1] + a[i + 4]) / 2 + py, (a[i + 2] + a[i + 5]) / 2 + pz];
        if (m[1] < -78 || puffs.some(([qx, qy, qz, q]) => !(qx === px && qy === py) && Math.hypot(m[0] - qx, m[1] - qy, m[2] - qz) < q * 0.97)) continue;
        all.push(a[i] + px, a[i + 1] + py, a[i + 2] + pz, a[i + 3] + px, a[i + 4] + py, a[i + 5] + pz);
      }
    }
    return new Float32Array(all);
  }, []);
  const geo = useMemo(() => { const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(base), 3)); return g; }, [base]);
  const pos = geo.attributes.position.array as Float32Array;
  for (let i = 0; i < base.length; i += 6) {
    const mx = (base[i] + base[i + 3]) / 2, my = (base[i + 1] + base[i + 4]) / 2, n = i / 6, far = shatter * (260 + 620 * rnd(n)), a = Math.atan2(my + 20, mx) + (rnd(n + 9) - 0.5) * 1.1;
    const dx = Math.cos(a) * far, dy = Math.sin(a) * far * 0.8 - shatter * shatter * 260 * rnd(n + 3), dz = (rnd(n + 5) - 0.3) * far, spin = shatter * (rnd(n + 7) - 0.5) * 12, c = Math.cos(spin), q = Math.sin(spin);
    for (const j of [0, 3]) { const lx = base[i + j] - mx, ly = base[i + j + 1] - my; pos[i + j] = mx + lx * c - ly * q + dx; pos[i + j + 1] = my + lx * q + ly * c + dy; pos[i + j + 2] = base[i + j + 2] + dz; }
  }
  geo.attributes.position.needsUpdate = true;
  return o <= 0 ? null : <group position={[x, y, z]} scale={s} rotation={[0, Math.sin(t * 0.5) * 0.2, 0]}><lineSegments geometry={geo} frustumCulled={false}><lineBasicMaterial color={color} transparent opacity={o * (1 - shatter * 0.9)} /></lineSegments></group>;
};

/** Bits of text pulled out of the cards and spun up into the cloud. */
export const Vortex = ({n = 380, k, from, to, color = C.aqua}: {n?: number; k: number; from: [number, number][]; to: [number, number, number]; color?: string}) => {
  const ref = useMemo(() => new THREE.InstancedMesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({transparent: true, opacity: 0.95, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: false}), n), [n]);
  const o = useMemo(() => new THREE.Object3D(), []);
  for (let i = 0; i < n; i++) {
    const d = rnd(i) * 0.45, q = Math.min(1, Math.max(0, (k - d) / 0.55)), e = q * q * (3 - 2 * q), f = from[i % from.length];
    const sx = f[0] + (rnd(i + 11) - 0.5) * 360, sy = f[1] + (rnd(i + 23) - 0.5) * 110, a = e * (5 + 4 * rnd(i + 31)) + rnd(i + 41) * 6.28, r = Math.sin(e * Math.PI) * (150 + 170 * rnd(i + 51));
    o.position.set(mix(sx, to[0], e) + Math.cos(a) * r, mix(sy, to[1], e * e) + Math.sin(a) * r * 0.35, mix(40, to[2], e) + Math.sin(a) * r * 0.7);
    o.scale.set(q > 0 && q < 1 ? 14 + 40 * rnd(i + 61) * (1 - e * 0.55) : 0, q > 0 && q < 1 ? 7 : 0, 1); o.rotation.set(0, 0, a * 0.25); o.updateMatrix(); ref.setMatrixAt(i, o.matrix);
    ref.setColorAt(i, col(i % 5 === 0 ? C.amber : i % 3 ? color : '#ffffff'));
  }
  ref.instanceMatrix.needsUpdate = true; if (ref.instanceColor) ref.instanceColor.needsUpdate = true;
  return <primitive object={ref} frustumCulled={false} />;
};

/** A flat beam with a white core: sweeps from left to right as k grows. */
export const Laser = ({k, y, z = 0, w = 2600, o = 1, color = '#FF4A3D'}: {k: number; y: number; z?: number; w?: number; o?: number; color?: string}) => {
  const len = Math.max(1, w * k);
  return o <= 0 || k <= 0 ? null : <group position={[-w / 2 + len / 2, y, z]}>
    {([[7, 1, '#ffffff'], [30, 0.75, color], [110, 0.3, color], [300, 0.1, color]] as const).map(([h, a, c], i) => <mesh key={i} position={[0, 0, i]} scale={[len, h, 1]}><planeGeometry /><meshBasicMaterial color={c} transparent opacity={a * o} blending={THREE.AdditiveBlending} depthWrite={false} /></mesh>)}
  </group>;
};

/** Ring that spreads out (shockwave) or stands still and turns (lock ring). */
export const Ring = ({r, tube = 4, x = 0, y = 0, z = 0, o = 1, rx = 0, ry = 0, rz = 0, color = C.aqua, arc = Math.PI * 2}: {r: number; tube?: number; x?: number; y?: number; z?: number; o?: number; rx?: number; ry?: number; rz?: number; color?: string; arc?: number}) => o <= 0 || r <= 1 ? null : (
  <group position={[x, y, z]} rotation={[rx, ry, rz]}>
    <mesh><torusGeometry args={[r, tube, 10, 120, arc]} /><meshBasicMaterial color={color} transparent opacity={o} /></mesh>
    <mesh><torusGeometry args={[r, tube * 3.6, 10, 96, arc]} /><meshBasicMaterial color={color} transparent opacity={o * 0.16} blending={THREE.AdditiveBlending} depthWrite={false} /></mesh>
  </group>
);
/** Lock ring with teeth, for the vault. */
export const LockRing = ({r, turn, o = 1, x = 0, y = 0, z = 0, color = C.aqua}: {r: number; turn: number; o?: number; x?: number; y?: number; z?: number; color?: string}) => o <= 0 ? null : (
  <group position={[x, y, z]}>
    <Ring r={r} tube={5} o={o} color={color} /><Ring r={r * 0.86} tube={2.4} o={o * 0.7} color={color} rz={-turn} arc={Math.PI * 1.55} />
    {Array.from({length: 24}, (_, i) => { const a = (i / 24) * Math.PI * 2 + turn; return <mesh key={i} position={[Math.cos(a) * r * 1.07, Math.sin(a) * r * 1.07, 0]} rotation={[0, 0, a]} scale={[i % 6 === 0 ? 46 : 20, 9, 9]}><boxGeometry /><meshStandardMaterial color={i % 6 === 0 ? C.amber : color} transparent opacity={o} metalness={0.3} roughness={0.35} /></mesh>; })}
  </group>
);
const hexShape = (r: number) => { const s = new THREE.Shape(); for (let i = 0; i < 6; i++) { const a = (i / 6) * Math.PI * 2 + Math.PI / 6; i ? s.lineTo(Math.cos(a) * r, Math.sin(a) * r) : s.moveTo(Math.cos(a) * r, Math.sin(a) * r); } s.closePath(); return s; };
/** Glass shield made of hexagons that arrive from the middle outwards. */
export const HexShield = ({k, r = 62, rings = 3, x = 0, y = 0, z = 0, color = C.aqua, o = 1}: {k: number; r?: number; rings?: number; x?: number; y?: number; z?: number; color?: string; o?: number}) => {
  const {tile, edge, cells} = useMemo(() => {
    const shape = hexShape(r * 0.94), out: [number, number, number][] = [];
    for (let q = -rings; q <= rings; q++) for (let s = Math.max(-rings, -q - rings); s <= Math.min(rings, -q + rings); s++) out.push([r * Math.sqrt(3) * (q + s / 2), r * 1.5 * s, Math.max(Math.abs(q), Math.abs(s), Math.abs(q + s))]);
    const tile = new THREE.ExtrudeGeometry(shape, {depth: 12, bevelEnabled: false});
    return {tile, edge: lines(tile), cells: out};
  }, [r, rings]);
  return k <= 0 || o <= 0 ? null : <group position={[x, y, z]}>{cells.map(([cx, cy, d], i) => {
    const q = ease(k, d * 0.14, d * 0.14 + 0.5); return q <= 0 ? null : (
      <group key={i} position={[cx, cy, (1 - q) * 420 - d * d * 9]} scale={q}>
        <mesh geometry={tile}><meshStandardMaterial color={color} transparent opacity={0.2 * o} metalness={0.2} roughness={0.15} depthWrite={false} /></mesh>
        <lineSegments geometry={edge}><lineBasicMaterial color={color} transparent opacity={0.9 * o} /></lineSegments>
      </group>); })}</group>;
};
/** Keyboard key with real thickness. */
export const Key3D = ({x = 0, y = 0, z = 0, press = 0, w = 210, rx = -0.9, ry = 0, tex}: {x?: number; y?: number; z?: number; press?: number; w?: number; rx?: number; ry?: number; tex: string}) => {
  const {cap, base, face} = useMemo(() => {
    const rr = (s: number, r: number) => { const q = new THREE.Shape(), a = s / 2; q.moveTo(-a + r, -a); q.lineTo(a - r, -a); q.quadraticCurveTo(a, -a, a, -a + r); q.lineTo(a, a - r); q.quadraticCurveTo(a, a, a - r, a); q.lineTo(-a + r, a); q.quadraticCurveTo(-a, a, -a, a - r); q.lineTo(-a, -a + r); q.quadraticCurveTo(-a, -a, -a + r, -a); return q; };
    const cv = document.createElement('canvas'); cv.width = cv.height = 256; const g = cv.getContext('2d')!;
    g.fillStyle = C.ink; g.font = `600 ${tex.length > 2 ? 84 : 120}px 'Schibsted Grotesk Variable', sans-serif`; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(tex, 128, 134);
    const map = new THREE.CanvasTexture(cv); map.anisotropy = 8;
    return {cap: new THREE.ExtrudeGeometry(rr(w * 0.86, w * 0.16), {depth: w * 0.2, bevelEnabled: true, bevelSize: w * 0.05, bevelThickness: w * 0.06, bevelSegments: 5, curveSegments: 10}), base: new THREE.ExtrudeGeometry(rr(w * 1.12, w * 0.2), {depth: w * 0.1, bevelEnabled: false}), face: map};
  }, [tex, w]);
  return <group position={[x, y, z]} rotation={[rx, ry, 0]}>
    <mesh geometry={base} position={[0, 0, -w * 0.16]}><meshStandardMaterial color="#0d1d3d" roughness={0.5} /></mesh>
    <group position={[0, 0, (1 - press) * w * 0.16 - w * 0.06]}><mesh geometry={cap}><meshStandardMaterial color="#EAF1F6" roughness={0.42} metalness={0.05} /></mesh>
      <mesh position={[0, 0, w * 0.265]}><planeGeometry args={[w * 0.8, w * 0.8]} /><meshBasicMaterial map={face} transparent /></mesh></group>
  </group>;
};
/** Packets that fly along a raised curve between two points. */
export const Arc3D = ({a, b, lift = 260, k, n = 14, color = C.aqua, o = 1}: {a: [number, number, number]; b: [number, number, number]; lift?: number; k: number; n?: number; color?: string; o?: number}) => {
  const {curve, tube} = useMemo(() => { const c = new THREE.QuadraticBezierCurve3(new THREE.Vector3(...a), new THREE.Vector3((a[0] + b[0]) / 2, (a[1] + b[1]) / 2 + lift, (a[2] + b[2]) / 2 + lift * 0.7), new THREE.Vector3(...b)); return {curve: c, tube: new THREE.TubeGeometry(c, 60, 2.2, 6)}; }, [a.join(), b.join(), lift]);
  return o <= 0 ? null : <group><mesh geometry={tube}><meshBasicMaterial color={color} transparent opacity={0.34 * o} /></mesh>
    {Array.from({length: n}, (_, i) => { const q = k * 1.25 - (i / n) * 0.25; if (q <= 0 || q >= 1) return null; const p = curve.getPoint(q), s = 15 * (1 - i / n) + 3; return <mesh key={i} position={p} scale={s}><sphereGeometry args={[1, 14, 10]} /><meshBasicMaterial color={i < 3 ? '#ffffff' : color} transparent opacity={o * (1 - (i / n) * 0.75)} /></mesh>; })}
  </group>;
};
