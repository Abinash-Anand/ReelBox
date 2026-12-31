// One piece: its ffmpeg plate under an eased camera, with the transition it enters with
// (over its first `overlap` frames) and the one the next piece enters with (its last frames).
import React from "react";
import { AbsoluteFill, OffthreadVideo, staticFile, useCurrentFrame } from "remotion";
import { bezier, clamp01, zoomAt } from "../ease";
import type { Look, Plate, TransitionKind } from "../props";

const SMOOTH: [number, number, number, number] = [0.65, 0, 0.35, 1];
const WHIP: [number, number, number, number] = [0.7, 0, 0.3, 1];

type Look2 = { opacity: number; transform: string; blur: number; brightness: number };

const NONE: Look2 = { opacity: 1, transform: "", blur: 0, brightness: 1 };

/** How a piece looks entering (t: 0 -> 1 over its overlap). */
const entering = (kind: TransitionKind, t: number, width: number, look: Look): Look2 => {
  const e = bezier(SMOOTH)(t);
  switch (kind) {
    case "crossfade":
      return { ...NONE, opacity: e };
    case "dip":  // rises from black in the second half
      return { ...NONE, opacity: t < 0.5 ? 0 : 1, brightness: clamp01((t - 0.5) * 2) };
    case "zoom":  // scale-fade
      return { ...NONE, opacity: e,
               transform: `scale(${look.scale_fade_from - (look.scale_fade_from - 1) * e})` };
    case "whip": {  // whip-pan: slides in from the right with a horizontal smear
      const w = bezier(WHIP)(t);
      return { ...NONE, transform: `translateX(${(1 - w) * width}px)`,
               blur: look.whip_blur_px * Math.sin(Math.PI * t) };
    }
    case "blur":  // directional blur
      return { ...NONE, opacity: e, transform: `translateX(${(1 - e) * 0.08 * width}px)`,
               blur: look.blur_px * (1 - e) };
    default:
      return NONE;
  }
};

/** How a piece looks while the next one enters (t: 0 -> 1 over the next one's overlap). */
const leaving = (kind: TransitionKind, t: number, width: number, look: Look): Look2 => {
  switch (kind) {
    case "dip":  // goes to black in the first half
      return { ...NONE, brightness: 1 - clamp01(t * 2) };
    case "whip": {
      const w = bezier(WHIP)(t);
      return { ...NONE, transform: `translateX(${-w * width}px)`,
               blur: look.whip_blur_px * Math.sin(Math.PI * t) };
    }
    case "blur":
      return { ...NONE, blur: look.blur_px * bezier(SMOOTH)(t) };
    default:  // crossfade, zoom: the next piece covers this one
      return NONE;
  }
};

export const PlateView: React.FC<{
  plate: Plate;
  next: Plate | null;
  look: Look;
  width: number;
  height: number;
  index: number;
}> = ({ plate, next, look, width, height, index }) => {
  const frame = useCurrentFrame();
  const [x0, y0] = plate.track[Math.min(Math.max(frame, 0), plate.track.length - 1)];
  const zoom = Math.max(1, zoomAt(plate.moves, frame, look.punch_ease, look.drift_ease));
  // The zoomed box keeps its centre across and `anchor_y` of its height still.
  const bw = plate.box_width / zoom;
  const bh = plate.box_height / zoom;
  let x = x0 + (plate.box_width - bw) / 2;
  let y = y0 + plate.anchor_y * (plate.box_height - bh);
  x = Math.min(Math.max(x, 0), Math.max(0, plate.width - bw));
  y = Math.min(Math.max(y, 0), Math.max(0, plate.height - bh));
  const s = width / bw;
  // At zoom 1 the plate maps 1:1 to the frame: whole pixels keep the browser from filtering.
  const exact = Math.abs(s - 1) < 1e-6;
  const tx = exact ? Math.round(x) : x * s;
  const ty = exact ? Math.round(y) : y * s;

  let state = NONE;
  if (plate.overlap > 0 && frame < plate.overlap) {
    state = entering(plate.transition, clamp01(frame / plate.overlap), width, look);
  } else if (next && next.overlap > 0 && frame >= plate.frames - next.overlap) {
    state = leaving(next.transition, clamp01((frame - (plate.frames - next.overlap)) / next.overlap),
                    width, look);
  }
  const filterId = `hblur${index}`;
  const filters = [
    state.blur > 0.5 ? `url(#${filterId})` : "",
    state.brightness < 1 ? `brightness(${state.brightness})` : "",
  ].filter(Boolean).join(" ");

  return (
    <AbsoluteFill style={{ opacity: state.opacity, overflow: "hidden" }}>
      {state.blur > 0.5 ? (
        <svg width="0" height="0" style={{ position: "absolute" }}>
          <filter id={filterId} x="-10%" y="0" width="120%" height="100%">
            {/* horizontal only: a directional (motion) blur */}
            <feGaussianBlur stdDeviation={`${state.blur} 0`} />
          </filter>
        </svg>
      ) : null}
      <AbsoluteFill style={{ transform: state.transform, filter: filters || undefined,
                             width, height }}>
        <OffthreadVideo
          src={staticFile(plate.src)}
          muted
          style={{
            position: "absolute",
            left: 0,
            top: 0,
            width: plate.width,
            height: plate.height,
            maxWidth: "none",
            transformOrigin: "0 0",
            transform: exact ? `translate(${-tx}px, ${-ty}px)`
              : `translate(${-tx}px, ${-ty}px) scale(${s})`,
          }}
        />
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
