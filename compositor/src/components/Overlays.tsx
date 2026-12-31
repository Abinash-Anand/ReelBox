// Cue overlays (keyword pops, stat-card lower thirds), the title card, b-roll, the progress
// bar and the vignette. Everything stays inside the Instagram safe zone.
import React from "react";
import {
  AbsoluteFill, Img, OffthreadVideo, interpolate, spring, staticFile,
  useCurrentFrame, useVideoConfig,
} from "remotion";
import { rgba } from "../ease";
import type { Broll, Overlay, ReelProps } from "../props";
import { textEdge } from "./Captions";

const OUT = 5; // frames to fade out

const fadeOut = (frame: number, start: number, end: number): number =>
  interpolate(frame, [start, end - OUT, end], [1, 1, 0],
              { extrapolateLeft: "clamp", extrapolateRight: "clamp" });

const KeywordPop: React.FC<{ o: Overlay; p: ReelProps }> = ({ o, p }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const local = frame - o.start;
  const grow = spring({ frame: local, fps, config: { damping: 9, stiffness: 210, mass: 0.6 } });
  const width = p.safe_right - p.safe_left;
  const size = Math.min(p.pop_font_size, width / Math.max(1, 0.6 * o.text.length));
  return (
    <div style={{
      position: "absolute", left: p.safe_left, width, top: p.pop_y - size * 0.6,
      textAlign: "center", fontFamily: p.font_family, fontSize: size, lineHeight: 1.2,
      color: p.accent_color, whiteSpace: "nowrap",
      opacity: Math.min(interpolate(local, [0, 3], [0, 1], { extrapolateRight: "clamp" }),
                        fadeOut(frame, o.start, o.end)),
      transform: `scale(${p.look.pop_from + (1 - p.look.pop_from) * grow})`,
      ...textEdge(p.outline_px, p.outline_color, p.shadow_px),
    }}>
      {o.text}
    </div>
  );
};

const StatCard: React.FC<{ o: Overlay; p: ReelProps }> = ({ o, p }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const local = frame - o.start;
  const slide = spring({ frame: local, fps, config: { damping: 18, stiffness: 160 } });
  const size = Math.min(p.card_font_size,
                        (p.safe_right - p.safe_left) * 0.8 / Math.max(1, 0.6 * o.text.length));
  // A lower third: above the captions, in the bottom third of the safe zone.
  const bottom = p.height - p.safe_bottom + p.captions_reserve;
  return (
    <div style={{
      position: "absolute", left: p.safe_left, bottom,
      display: "flex", alignItems: "stretch",
      opacity: Math.min(slide * 1.4, 1) * fadeOut(frame, o.start, o.end),
      transform: `translateX(${(slide - 1) * p.look.card_slide_px}px)`,
    }}>
      <div style={{ width: 10, background: p.accent_color, borderRadius: "6px 0 0 6px" }} />
      <div style={{
        background: rgba(p.card_box_color, p.card_box_opacity), color: p.caption_color,
        fontFamily: p.font_family, fontSize: size, lineHeight: 1.25,
        padding: `${size * 0.22}px ${size * 0.45}px`, borderRadius: "0 14px 14px 0",
        whiteSpace: "nowrap",
      }}>
        {o.text}
      </div>
    </div>
  );
};

export const Overlays: React.FC<{ p: ReelProps }> = ({ p }) => (
  <AbsoluteFill>
    {p.overlays.map((o, n) => <OverlayAt key={n} o={o} p={p} />)}
  </AbsoluteFill>
);

const OverlayAt: React.FC<{ o: Overlay; p: ReelProps }> = ({ o, p }) => {
  const frame = useCurrentFrame();
  if (frame < o.start || frame >= o.end) {
    return null;
  }
  return o.kind === "keyword_pop" ? <KeywordPop o={o} p={p} /> : <StatCard o={o} p={p} />;
};

export const TitleCard: React.FC<{ p: ReelProps }> = ({ p }) => {
  const frame = useCurrentFrame();
  const t = p.title;
  if (!t || frame >= t.end) {
    return null;
  }
  const opacity = interpolate(frame, [0, Math.max(1, t.fade_in), t.end - Math.max(1, t.fade_out), t.end],
                              [0, 1, 1, 0], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const rise = interpolate(frame, [0, Math.max(1, t.fade_in * 2)], [18, 0],
                           { extrapolateRight: "clamp" });
  return (
    <div style={{
      position: "absolute", left: p.safe_left, width: p.safe_right - p.safe_left, top: t.top,
      textAlign: "center", fontFamily: p.font_family, fontSize: t.font_size, lineHeight: 1.15,
      color: p.caption_color, opacity, transform: `translateY(${rise}px)`,
      ...textEdge(t.outline_px, p.outline_color, 0),
      textShadow: t.blur > 0 ? `0 0 ${t.blur * 3}px rgba(0,0,0,0.8)` : undefined,
    }}>
      {t.lines.map((line, n) => <div key={n}>{line}</div>)}
    </div>
  );
};

export const BrollLayer: React.FC<{ b: Broll; width: number; height: number }> = ({ b, width, height }) => {
  const frame = useCurrentFrame();
  const len = b.end - b.start;
  const fade = Math.min(b.fade, Math.floor(len / 3));
  const opacity = fade > 0
    ? interpolate(frame, [0, fade, len - fade, len], [0, 1, 1, 0],
                  { extrapolateLeft: "clamp", extrapolateRight: "clamp" })
    : 1;
  const style: React.CSSProperties = { width, height, objectFit: "cover", opacity };
  return b.photo
    ? <Img src={staticFile(b.src)} style={style} />
    : <OffthreadVideo src={staticFile(b.src)} muted style={style} />;
};

export const ProgressBar: React.FC<{ p: ReelProps }> = ({ p }) => {
  const frame = useCurrentFrame();
  if (!p.look.progress_bar) {
    return null;
  }
  const width = p.safe_right - p.safe_left;
  const done = interpolate(frame, [0, p.frames - 1], [0, 1], { extrapolateRight: "clamp" });
  const h = p.look.progress_px;
  return (
    <div style={{ position: "absolute", left: p.safe_left, top: p.safe_top, width, height: h,
                  borderRadius: h, background: "rgba(255,255,255,0.22)", overflow: "hidden" }}>
      <div style={{ width: width * done, height: h, borderRadius: h, background: p.accent_color }} />
    </div>
  );
};

export const Vignette: React.FC<{ strength: number }> = ({ strength }) => {
  if (strength <= 0) {
    return null;
  }
  const dark = Math.min(0.85, strength * 1.1);
  return (
    <AbsoluteFill style={{
      background: `radial-gradient(ellipse at center, rgba(0,0,0,0) 50%, rgba(0,0,0,${dark}) 100%)`,
    }} />
  );
};
