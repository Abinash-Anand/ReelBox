// Easing: Framer Motion's pure cubic-bezier helper. Every animation here is a function of
// the frame (Remotion renders frames out of order, in many tabs), never of wall time.
import { cubicBezier } from "framer-motion";
import type { Bezier, CameraMove } from "./props";

const cache = new Map<string, (t: number) => number>();

export const bezier = (curve: Bezier): ((t: number) => number) => {
  const key = curve.join(",");
  let fn = cache.get(key);
  if (!fn) {
    fn = cubicBezier(curve[0], curve[1], curve[2], curve[3]);
    cache.set(key, fn);
  }
  return fn;
};

export const clamp01 = (t: number): number => Math.min(1, Math.max(0, t));

/** Zoom of the camera at `frame` (relative to the piece): punches add up, eased in and out
 * over their ramp; drifts go from scale_from to scale_to over their span and multiply. */
export const zoomAt = (
  moves: CameraMove[],
  frame: number,
  punchEase: Bezier,
  driftEase: Bezier,
): number => {
  const punch = bezier(punchEase);
  const drift = bezier(driftEase);
  let add = 0;
  let mult = 1;
  for (const m of moves) {
    if (m.end <= m.start || frame < m.start || frame >= m.end) {
      continue;
    }
    if (m.kind === "punch") {
      const ramp = Math.max(1, Math.min(m.ramp, (m.end - m.start) / 2));
      const rise = clamp01((frame - m.start) / ramp);
      const fall = clamp01((m.end - frame) / ramp);
      add += (m.scale_to - 1) * punch(Math.min(rise, fall));
    } else {
      const t = drift(clamp01((frame - m.start) / (m.end - m.start)));
      mult *= m.scale_from + (m.scale_to - m.scale_from) * t;
    }
  }
  return (1 + add) * mult;
};

/** Hex #RRGGBB and an opacity as a CSS rgba(). */
export const rgba = (hex: string, alpha: number): string => {
  const h = hex.replace("#", "");
  const n = parseInt(h, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
};
